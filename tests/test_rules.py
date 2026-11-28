"""IT-45 onward: capacity, matching, cancellation, offers, and sign-up.

Each test creates its own trip and request. Customer 15 owns most shipments.
Customer 16 is the other customer for get_offers. Customer 17 and carriers
21 and 22 are used only for the confirmed-shipment privacy check. Customer
19 and carrier 23 are used only for the profile check after cancellation.
Carriers 18, 19, and 20 are the other verified carriers. Customer 12 and
carrier 11 are suspended and are not used.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from postgrest.exceptions import APIError
from supabase import create_client

from support import SignedIn, seed_email, select_eq, settings, sign_in

CUSTOMER_NUMBER = 15
OTHER_CUSTOMER_NUMBER = 16
CARRIER_NUMBER = 18
SECOND_CARRIER_NUMBER = 19
THIRD_CARRIER_NUMBER = 20

# Dammam → Jeddah. Khobar and Makkah are different cities inside the
# default 100 km radius. Hofuf is outside that radius from Dammam.
TRIP_ORIGIN = "Dammam"
TRIP_DESTINATION = "Jeddah"
INSIDE_PICKUP = "Khobar"
INSIDE_DESTINATION = "Makkah"
OUTSIDE_PICKUP = "Hofuf"

MATCH_RADIUS_KM = Decimal("100")
LATE_HOURS = 12


def _api_text(exc: APIError) -> str:
    parts = [exc.message, exc.code, exc.hint, str(exc.details or "")]
    return " ".join(part for part in parts if part).lower()


def _decimal(value: object) -> Decimal:
    return Decimal(str(value))


def _departure() -> date:
    """Far enough ahead that a pickup four days earlier is still in the future."""
    return date.today() + timedelta(days=14)


def _pickup_at(hours: int = 48) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()


def _as_datetime(value: object) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def _require_active(user: SignedIn, role: str) -> None:
    rows = select_eq(user, "profiles", "id, role, account_status, license_verified_at", id=user.user_id)
    assert len(rows) == 1
    assert rows[0]["role"] == role
    assert rows[0]["account_status"] == "active", f"{user.email} is suspended"
    if role == "carrier":
        assert rows[0]["license_verified_at"], f"{user.email} is not verified"


def _sign_in_active(role: str, number: int) -> SignedIn:
    user = sign_in(seed_email(role, number))
    _require_active(user, role)
    return user


@pytest.fixture(scope="module")
def rules_customer() -> SignedIn:
    return _sign_in_active("customer", CUSTOMER_NUMBER)


@pytest.fixture(scope="module")
def other_customer() -> SignedIn:
    return _sign_in_active("customer", OTHER_CUSTOMER_NUMBER)


@pytest.fixture(scope="module")
def rules_carrier() -> SignedIn:
    return _sign_in_active("carrier", CARRIER_NUMBER)


@pytest.fixture(scope="module")
def second_carrier() -> SignedIn:
    return _sign_in_active("carrier", SECOND_CARRIER_NUMBER)


@pytest.fixture(scope="module")
def third_carrier() -> SignedIn:
    return _sign_in_active("carrier", THIRD_CARRIER_NUMBER)


def _vehicle(carrier: SignedIn) -> dict:
    rows = select_eq(
        carrier,
        "vehicles",
        "id, carrier_id, cargo_length_cm, cargo_width_cm, cargo_height_cm, max_payload_kg",
    )
    assert rows, f"{carrier.email} has no vehicle"
    assert rows[0]["carrier_id"] == carrier.user_id
    return rows[0]


def _create_trip(
    carrier: SignedIn,
    departure: date,
    origin: str,
    destination: str,
    weight: Decimal,
    volume: Decimal,
) -> str:
    vehicle = _vehicle(carrier)
    result = (
        carrier.client.table("trips")
        .insert(
            {
                "carrier_id": carrier.user_id,
                "vehicle_id": vehicle["id"],
                "origin_city": origin,
                "destination_city": destination,
                "departure_date": departure.isoformat(),
                "arrival_date": (departure + timedelta(days=1)).isoformat(),
                "available_weight_kg": str(weight),
                "available_volume_m3": str(volume),
            }
        )
        .execute()
    )
    rows = result.data or []
    assert rows, "trip insert returned no row"
    trip_id = str(rows[0]["id"])
    saved = select_eq(
        carrier,
        "trips",
        "id, origin_radius_km, destination_radius_km",
        id=trip_id,
    )
    assert len(saved) == 1
    assert _decimal(saved[0]["origin_radius_km"]) == MATCH_RADIUS_KM
    assert _decimal(saved[0]["destination_radius_km"]) == MATCH_RADIUS_KM
    return trip_id


def _create_request(
    customer: SignedIn,
    when: date,
    label: str,
    pickup_city: str,
    destination_city: str,
    length: Decimal = Decimal("10"),
    width: Decimal = Decimal("10"),
    height: Decimal = Decimal("10"),
    weight: Decimal = Decimal("1"),
) -> str:
    pickup = f"{label} {uuid4().hex} pickup, {pickup_city}"
    (
        customer.client.table("shipment_requests")
        .insert(
            {
                "customer_id": customer.user_id,
                "pickup_address": pickup,
                "pickup_city": pickup_city,
                "destination_address": f"{label} delivery, {destination_city}",
                "destination_city": destination_city,
                "preferred_pickup_date": when.isoformat(),
            },
            returning="minimal",
        )
        .execute()
    )
    rows = select_eq(customer, "shipment_requests", "id, pickup_address", pickup_address=pickup)
    assert len(rows) == 1
    request_id = str(rows[0]["id"])
    package = (
        customer.client.table("packages")
        .insert(
            {
                "request_id": request_id,
                "description": f"{label} parcel",
                "length_cm": str(length),
                "width_cm": str(width),
                "height_cm": str(height),
                "weight_kg": str(weight),
                "quantity": 1,
            }
        )
        .execute()
    )
    assert package.data, "package insert returned no row"
    return request_id


def _send_offer(
    carrier: SignedIn,
    request_id: str,
    trip_id: str,
    price: int,
    when: str | None = None,
) -> str:
    result = (
        carrier.client.table("offers")
        .insert(
            {
                "request_id": request_id,
                "carrier_id": carrier.user_id,
                "trip_id": trip_id,
                "price_sar": price,
                "proposed_pickup_at": when or _pickup_at(),
            }
        )
        .execute()
    )
    rows = result.data or []
    assert rows, "offer insert returned no row"
    return str(rows[0]["id"])


def _status(customer: SignedIn, request_id: str) -> str:
    rows = select_eq(customer, "shipment_requests", "id, status", id=request_id)
    assert len(rows) == 1
    return str(rows[0]["status"])


def _capacity(carrier: SignedIn, trip_id: str) -> tuple[Decimal, Decimal]:
    rows = select_eq(
        carrier,
        "trips",
        "id, available_weight_kg, available_volume_m3",
        id=trip_id,
    )
    assert len(rows) == 1
    return _decimal(rows[0]["available_weight_kg"]), _decimal(rows[0]["available_volume_m3"])


def _totals(customer: SignedIn, request_id: str) -> tuple[Decimal, Decimal]:
    data = customer.client.rpc("request_totals", {"p_request": request_id}).execute().data
    if isinstance(data, list):
        assert len(data) == 1
        data = data[0]
    assert isinstance(data, dict)
    return _decimal(data["total_weight_kg"]), _decimal(data["total_volume_m3"])


def _rpc_bool(user: SignedIn, function: str, params: dict) -> bool:
    data = user.client.rpc(function, params).execute().data
    if isinstance(data, bool):
        return data
    raise AssertionError(f"{function} returned {data!r}")


def _fits(carrier: SignedIn, request_id: str, trip_id: str) -> bool:
    return _rpc_bool(carrier, "request_fits_trip", {"p_request": request_id, "p_trip": trip_id})


def _package_fits(carrier: SignedIn, length: Decimal, width: Decimal, height: Decimal) -> bool:
    vehicle = _vehicle(carrier)
    return _rpc_bool(
        carrier,
        "package_fits",
        {
            "l": str(length),
            "w": str(width),
            "h": str(height),
            "vl": vehicle["cargo_length_cm"],
            "vw": vehicle["cargo_width_cm"],
            "vh": vehicle["cargo_height_cm"],
        },
    )


def _distance(user: SignedIn, origin: str, destination: str) -> Decimal:
    data = user.client.rpc("city_distance_km", {"a": origin, "b": destination}).execute().data
    assert data is not None, f"city_distance_km({origin}, {destination}) returned null"
    return _decimal(data)


def _compatible_ids(carrier: SignedIn, trip_id: str) -> set[str]:
    data = carrier.client.rpc("compatible_requests", {"p_trip": trip_id}).execute().data or []
    assert isinstance(data, list)
    return {str(row["request_id"]) for row in data}


def _history(customer: SignedIn, request_id: str) -> list[dict]:
    data = (
        customer.client.table("status_history")
        .select("id, status, note")
        .eq("request_id", request_id)
        .order("id")
        .execute()
        .data
        or []
    )
    return list(data)


def _expect_error(user: SignedIn, function: str, params: dict, needle: str) -> None:
    try:
        user.client.rpc(function, params).execute()
    except APIError as exc:
        text = _api_text(exc)
        assert needle in text, text
        return
    raise AssertionError(f"{function} was accepted")


def _reject_offer_insert(carrier: SignedIn, request_id: str, trip_id: str, needle: str) -> None:
    try:
        _send_offer(carrier, request_id, trip_id, 300)
    except APIError as exc:
        text = _api_text(exc)
        assert needle in text, text
    else:
        raise AssertionError("offer insert was accepted")
    leftover = select_eq(
        carrier,
        "offers",
        "id",
        request_id=request_id,
        carrier_id=carrier.user_id,
    )
    assert leftover == []


def _cleanup(customer: SignedIn, carrier: SignedIn, request_ids: list[str], trip_id: str) -> None:
    """Cancel requests that still can be cancelled, then delete the trip when no accepted offer remains."""
    blocked = False
    for request_id in request_ids:
        try:
            rows = select_eq(
                customer,
                "shipment_requests",
                "id, status, accepted_offer_id",
                id=request_id,
            )
            if rows and rows[0]["status"] in {"open", "offered", "confirmed"}:
                customer.client.rpc(
                    "cancel_request",
                    {"p_request": request_id, "p_reason": "integration test cleanup"},
                ).execute()
                rows = select_eq(
                    customer,
                    "shipment_requests",
                    "id, status, accepted_offer_id",
                    id=request_id,
                )
            if rows and rows[0]["accepted_offer_id"]:
                blocked = True
        except APIError:
            blocked = True
    if blocked:
        return
    try:
        carrier.client.table("trips").delete().eq("id", trip_id).execute()
    except APIError:
        return


def _delete_trip(carrier: SignedIn, trip_id: str) -> None:
    try:
        carrier.client.table("trips").delete().eq("id", trip_id).execute()
    except APIError:
        return


def _assert_inside_cities(carrier: SignedIn) -> None:
    pickup_km = _distance(carrier, INSIDE_PICKUP, TRIP_ORIGIN)
    destination_km = _distance(carrier, INSIDE_DESTINATION, TRIP_DESTINATION)
    assert Decimal("0") < pickup_km <= MATCH_RADIUS_KM, pickup_km
    assert Decimal("0") < destination_km <= MATCH_RADIUS_KM, destination_km


def _assert_day_matches(
    customer: SignedIn,
    carrier: SignedIn,
    days_before: int,
    label: str,
) -> None:
    departure = _departure()
    trip_id = _create_trip(
        carrier,
        departure,
        TRIP_ORIGIN,
        TRIP_DESTINATION,
        Decimal("100"),
        Decimal("1"),
    )
    request_id: str | None = None
    try:
        _assert_inside_cities(carrier)
        when = departure - timedelta(days=days_before)
        request_id = _create_request(
            customer,
            when,
            label,
            INSIDE_PICKUP,
            INSIDE_DESTINATION,
        )
        assert _fits(carrier, request_id, trip_id) is True
        assert request_id in _compatible_ids(carrier, trip_id)
        offer_id = _send_offer(carrier, request_id, trip_id, 300)
        offer = select_eq(customer, "offers", "id, status", id=offer_id)
        assert len(offer) == 1
        assert offer[0]["status"] == "pending"
        assert _status(customer, request_id) == "offered"
    finally:
        _cleanup(customer, carrier, [request_id] if request_id else [], trip_id)


def _sign_up(role: str, license_number: str | None) -> tuple[SignedIn, str]:
    """Create one auth user with the anon key. Skip when sign-up cannot start a session."""
    current = settings()
    client = create_client(current.url, current.anon_key)
    email = f"it-signup-{role}-{uuid4().hex}@cargofit.test"
    full_name = f"IT signup {role} {uuid4().hex[:8]}"
    metadata: dict[str, str] = {
        "role": role,
        "full_name": full_name,
        "phone": "0501111222",
    }
    if license_number is not None:
        metadata["license_number"] = license_number
    try:
        result = client.auth.sign_up(
            {
                "email": email,
                "password": current.password,
                "options": {"data": metadata},
            }
        )
    except Exception as exc:
        text = str(exc).lower()
        blocked = (
            "signups not allowed",
            "signup is disabled",
            "sign up is disabled",
            "email rate limit",
            "over_email_send_rate_limit",
            "error sending confirmation",
            "confirmation",
        )
        if any(phrase in text for phrase in blocked):
            pytest.skip(f"Sign-up is blocked by project settings: {exc}")
        raise
    if result.user is None or result.session is None:
        pytest.skip(
            "Sign-up did not return a session. Email confirmation or the project "
            "sign-up settings blocked a signed-in session, so the new user cannot "
            "read their profile with the anon key."
        )
    try:
        signed = sign_in(email)
    except Exception as exc:
        text = str(exc).lower()
        if "confirm" in text or "not confirmed" in text:
            pytest.skip(
                "Sign-up created the user, but email confirmation is required "
                f"before sign-in, so the profile cannot be read with the anon key: {exc}"
            )
        raise
    assert signed.user_id == str(result.user.id)
    return signed, full_name


def test_IT_45_offer_rejected_when_weight_exceeds_remaining(
    rules_customer: SignedIn,
    rules_carrier: SignedIn,
) -> None:
    """IT-45: an offer is rejected when the request weighs more than the trip has left."""
    vehicle = _vehicle(rules_carrier)
    assert _decimal(vehicle["max_payload_kg"]) >= Decimal("10")
    departure = _departure()
    trip_id = _create_trip(
        rules_carrier,
        departure,
        "Riyadh",
        "Jeddah",
        Decimal("5"),
        Decimal("1"),
    )
    request_id: str | None = None
    try:
        length = width = height = Decimal("10")
        request_id = _create_request(
            rules_customer,
            departure,
            "IT-45",
            "Riyadh",
            "Jeddah",
            weight=Decimal("10"),
        )
        weight, volume = _totals(rules_customer, request_id)
        available_weight, available_volume = _capacity(rules_carrier, trip_id)
        assert weight > available_weight
        assert volume <= available_volume
        assert _package_fits(rules_carrier, length, width, height) is True
        assert _fits(rules_carrier, request_id, trip_id) is False
        _reject_offer_insert(rules_carrier, request_id, trip_id, "does not fit the selected trip")
        assert _status(rules_customer, request_id) == "open"
    finally:
        _cleanup(rules_customer, rules_carrier, [request_id] if request_id else [], trip_id)


def test_IT_46_offer_rejected_when_volume_exceeds_remaining(
    rules_customer: SignedIn,
    rules_carrier: SignedIn,
) -> None:
    """IT-46: an offer is rejected when the request's volume exceeds the trip's remaining volume."""
    departure = _departure()
    trip_id = _create_trip(
        rules_carrier,
        departure,
        "Riyadh",
        "Jeddah",
        Decimal("100"),
        Decimal("0.05"),
    )
    request_id: str | None = None
    try:
        length = width = height = Decimal("50")
        request_id = _create_request(
            rules_customer,
            departure,
            "IT-46",
            "Riyadh",
            "Jeddah",
            length=length,
            width=width,
            height=height,
            weight=Decimal("1"),
        )
        weight, volume = _totals(rules_customer, request_id)
        available_weight, available_volume = _capacity(rules_carrier, trip_id)
        assert weight <= available_weight
        assert volume > available_volume
        assert _package_fits(rules_carrier, length, width, height) is True
        assert _fits(rules_carrier, request_id, trip_id) is False
        _reject_offer_insert(rules_carrier, request_id, trip_id, "does not fit the selected trip")
        assert _status(rules_customer, request_id) == "open"
    finally:
        _cleanup(rules_customer, rules_carrier, [request_id] if request_id else [], trip_id)


def test_IT_47_offer_rejected_when_package_side_does_not_fit(
    rules_customer: SignedIn,
    rules_carrier: SignedIn,
) -> None:
    """IT-47: an offer is rejected when one package side is longer than the vehicle."""
    vehicle = _vehicle(rules_carrier)
    longest = max(
        _decimal(vehicle["cargo_length_cm"]),
        _decimal(vehicle["cargo_width_cm"]),
        _decimal(vehicle["cargo_height_cm"]),
    )
    length = longest + Decimal("10")
    departure = _departure()
    trip_id = _create_trip(
        rules_carrier,
        departure,
        "Riyadh",
        "Jeddah",
        Decimal("100"),
        Decimal("1"),
    )
    request_id: str | None = None
    try:
        request_id = _create_request(
            rules_customer,
            departure,
            "IT-47",
            "Riyadh",
            "Jeddah",
            length=length,
            width=Decimal("10"),
            height=Decimal("10"),
            weight=Decimal("1"),
        )
        weight, volume = _totals(rules_customer, request_id)
        available_weight, available_volume = _capacity(rules_carrier, trip_id)
        assert weight <= available_weight
        assert volume <= available_volume
        assert _package_fits(rules_carrier, length, Decimal("10"), Decimal("10")) is False
        assert _fits(rules_carrier, request_id, trip_id) is False
        _reject_offer_insert(rules_carrier, request_id, trip_id, "does not fit the selected trip")
        assert _status(rules_customer, request_id) == "open"
    finally:
        _cleanup(rules_customer, rules_carrier, [request_id] if request_id else [], trip_id)


def test_IT_48_accept_rejected_when_capacity_was_taken(
    rules_customer: SignedIn,
    rules_carrier: SignedIn,
) -> None:
    """IT-48: accept_offer is rejected once an earlier acceptance has taken the remaining weight."""
    departure = _departure()
    trip_id = _create_trip(
        rules_carrier,
        departure,
        "Riyadh",
        "Jeddah",
        Decimal("10"),
        Decimal("1"),
    )
    first_id: str | None = None
    second_id: str | None = None
    try:
        first_id = _create_request(
            rules_customer,
            departure,
            "IT-48a",
            "Riyadh",
            "Jeddah",
            weight=Decimal("6"),
        )
        second_id = _create_request(
            rules_customer,
            departure,
            "IT-48b",
            "Riyadh",
            "Jeddah",
            weight=Decimal("6"),
        )
        assert _fits(rules_carrier, first_id, trip_id) is True
        assert _fits(rules_carrier, second_id, trip_id) is True
        first_offer = _send_offer(rules_carrier, first_id, trip_id, 300)
        second_offer = _send_offer(rules_carrier, second_id, trip_id, 320)
        before = _capacity(rules_carrier, trip_id)
        first_weight, first_volume = _totals(rules_customer, first_id)
        rules_customer.client.rpc("accept_offer", {"p_offer": first_offer}).execute()
        assert _status(rules_customer, first_id) == "confirmed"
        assert _capacity(rules_carrier, trip_id) == (
            before[0] - first_weight,
            before[1] - first_volume,
        )
        assert _fits(rules_carrier, second_id, trip_id) is False
        _expect_error(
            rules_customer,
            "accept_offer",
            {"p_offer": second_offer},
            "no longer has enough capacity",
        )
        assert _status(rules_customer, second_id) == "offered"
        second = select_eq(rules_customer, "offers", "id, status", id=second_offer)
        assert len(second) == 1
        assert second[0]["status"] == "pending"
        assert _capacity(rules_carrier, trip_id) == (
            before[0] - first_weight,
            before[1] - first_volume,
        )
    finally:
        _cleanup(
            rules_customer,
            rules_carrier,
            [request_id for request_id in (first_id, second_id) if request_id],
            trip_id,
        )


def test_IT_49_match_on_departure_day_inside_radius(
    rules_customer: SignedIn,
    rules_carrier: SignedIn,
) -> None:
    """IT-49: Khobar to Makkah, inside 100 km of Dammam to Jeddah, matches on the departure day."""
    _assert_day_matches(rules_customer, rules_carrier, 0, "IT-49")


def test_IT_50_match_one_day_before_departure(
    rules_customer: SignedIn,
    rules_carrier: SignedIn,
) -> None:
    """IT-50: the same inside-radius request matches one day before departure."""
    _assert_day_matches(rules_customer, rules_carrier, 1, "IT-50")


def test_IT_51_match_two_days_before_departure(
    rules_customer: SignedIn,
    rules_carrier: SignedIn,
) -> None:
    """IT-51: the same inside-radius request matches two days before departure."""
    _assert_day_matches(rules_customer, rules_carrier, 2, "IT-51")


def test_IT_52_match_three_days_before_departure(
    rules_customer: SignedIn,
    rules_carrier: SignedIn,
) -> None:
    """IT-52: the same inside-radius request matches three days before departure."""
    _assert_day_matches(rules_customer, rules_carrier, 3, "IT-52")


def test_IT_53_request_farther_than_100_km_is_rejected(
    rules_customer: SignedIn,
    rules_carrier: SignedIn,
) -> None:
    """IT-53: Hofuf is farther than 100 km from Dammam, so the request is not listed and the offer is rejected."""
    departure = _departure()
    trip_id = _create_trip(
        rules_carrier,
        departure,
        TRIP_ORIGIN,
        TRIP_DESTINATION,
        Decimal("100"),
        Decimal("1"),
    )
    request_id: str | None = None
    try:
        pickup_km = _distance(rules_carrier, OUTSIDE_PICKUP, TRIP_ORIGIN)
        destination_km = _distance(rules_carrier, TRIP_DESTINATION, TRIP_DESTINATION)
        assert pickup_km > MATCH_RADIUS_KM, pickup_km
        assert destination_km == Decimal("0")
        request_id = _create_request(
            rules_customer,
            departure,
            "IT-53",
            OUTSIDE_PICKUP,
            TRIP_DESTINATION,
        )
        assert _fits(rules_carrier, request_id, trip_id) is True
        assert request_id not in _compatible_ids(rules_carrier, trip_id)
        _reject_offer_insert(
            rules_carrier,
            request_id,
            trip_id,
            "does not match the route and date",
        )
        assert _status(rules_customer, request_id) == "open"
    finally:
        _cleanup(rules_customer, rules_carrier, [request_id] if request_id else [], trip_id)


def test_IT_54_pickup_four_days_before_departure_is_rejected(
    rules_customer: SignedIn,
    rules_carrier: SignedIn,
) -> None:
    """IT-54: an inside-radius request four days before departure is not listed and the offer is rejected."""
    departure = _departure()
    trip_id = _create_trip(
        rules_carrier,
        departure,
        TRIP_ORIGIN,
        TRIP_DESTINATION,
        Decimal("100"),
        Decimal("1"),
    )
    request_id: str | None = None
    try:
        _assert_inside_cities(rules_carrier)
        request_id = _create_request(
            rules_customer,
            departure - timedelta(days=4),
            "IT-54",
            INSIDE_PICKUP,
            INSIDE_DESTINATION,
        )
        assert _fits(rules_carrier, request_id, trip_id) is True
        assert request_id not in _compatible_ids(rules_carrier, trip_id)
        _reject_offer_insert(
            rules_carrier,
            request_id,
            trip_id,
            "does not match the route and date",
        )
        assert _status(rules_customer, request_id) == "open"
    finally:
        _cleanup(rules_customer, rules_carrier, [request_id] if request_id else [], trip_id)


def test_IT_55_pickup_after_departure_is_rejected(
    rules_customer: SignedIn,
    rules_carrier: SignedIn,
) -> None:
    """IT-55: an inside-radius request dated after departure is not listed and the offer is rejected."""
    departure = _departure()
    trip_id = _create_trip(
        rules_carrier,
        departure,
        TRIP_ORIGIN,
        TRIP_DESTINATION,
        Decimal("100"),
        Decimal("1"),
    )
    request_id: str | None = None
    try:
        _assert_inside_cities(rules_carrier)
        request_id = _create_request(
            rules_customer,
            departure + timedelta(days=1),
            "IT-55",
            INSIDE_PICKUP,
            INSIDE_DESTINATION,
        )
        assert _fits(rules_carrier, request_id, trip_id) is True
        assert request_id not in _compatible_ids(rules_carrier, trip_id)
        _reject_offer_insert(
            rules_carrier,
            request_id,
            trip_id,
            "does not match the route and date",
        )
        assert _status(rules_customer, request_id) == "open"
    finally:
        _cleanup(rules_customer, rules_carrier, [request_id] if request_id else [], trip_id)


def test_IT_56_late_cancellation_within_24_hours(
    rules_customer: SignedIn,
    rules_carrier: SignedIn,
) -> None:
    """IT-56: cancelling a confirmed request less than 24 hours before pickup sets late_cancellation."""
    departure = _departure()
    trip_id = _create_trip(
        rules_carrier,
        departure,
        "Riyadh",
        "Jeddah",
        Decimal("100"),
        Decimal("1"),
    )
    request_id: str | None = None
    try:
        request_id = _create_request(rules_customer, departure, "IT-56", "Riyadh", "Jeddah")
        offer_id = _send_offer(rules_carrier, request_id, trip_id, 300, _pickup_at(LATE_HOURS))
        offer = select_eq(rules_carrier, "offers", "id, proposed_pickup_at", id=offer_id)
        assert len(offer) == 1
        pickup = _as_datetime(offer[0]["proposed_pickup_at"])
        now = datetime.now(timezone.utc)
        assert now < pickup < now + timedelta(hours=24)
        before = _capacity(rules_carrier, trip_id)
        weight, volume = _totals(rules_customer, request_id)
        rules_customer.client.rpc("accept_offer", {"p_offer": offer_id}).execute()
        assert _capacity(rules_carrier, trip_id) == (before[0] - weight, before[1] - volume)
        rules_customer.client.rpc(
            "cancel_request",
            {"p_request": request_id, "p_reason": "IT-56 late cancellation"},
        ).execute()
        row = select_eq(
            rules_customer,
            "shipment_requests",
            "id, status, late_cancellation",
            id=request_id,
        )
        assert len(row) == 1
        assert row[0]["status"] == "cancelled"
        assert row[0]["late_cancellation"] is True
        assert _capacity(rules_carrier, trip_id) == before
    finally:
        _cleanup(rules_customer, rules_carrier, [request_id] if request_id else [], trip_id)


def _profile_contact(user: SignedIn) -> tuple[str, str]:
    rows = select_eq(user, "profiles", "id, full_name, phone", id=user.user_id)
    assert len(rows) == 1
    name = str(rows[0]["full_name"])
    phone = str(rows[0]["phone"])
    assert name.strip() and phone.strip()
    return name, phone


def _get_offers(customer: SignedIn, request_id: str) -> list[dict]:
    data = customer.client.rpc("get_offers", {"p_request": request_id}).execute().data
    assert isinstance(data, list)
    return list(data)


def test_IT_57_get_offers_shows_pending_and_accepted_cheapest_first(
    rules_customer: SignedIn,
    rules_carrier: SignedIn,
    second_carrier: SignedIn,
    third_carrier: SignedIn,
) -> None:
    """IT-57: the owner sees pending and accepted offers with the carrier phone, cheapest first.

    Rejected and withdrawn offers are hidden.
    """
    departure = _departure()
    trips = [
        _create_trip(carrier, departure, "Riyadh", "Jeddah", Decimal("100"), Decimal("1"))
        for carrier in (rules_carrier, second_carrier, third_carrier)
    ]
    request_id: str | None = None
    try:
        request_id = _create_request(rules_customer, departure, "IT-57", "Riyadh", "Jeddah")
        names_and_phones = [
            _profile_contact(carrier)
            for carrier in (rules_carrier, second_carrier, third_carrier)
        ]
        prices = (400, 100, 250)
        offer_ids = [
            _send_offer(carrier, request_id, trip_id, price)
            for carrier, trip_id, price in zip(
                (rules_carrier, second_carrier, third_carrier),
                trips,
                prices,
                strict=True,
            )
        ]
        listed = _get_offers(rules_customer, request_id)
        assert [_decimal(row["price_sar"]) for row in listed] == [
            Decimal("100"),
            Decimal("250"),
            Decimal("400"),
        ]
        by_price = {_decimal(row["price_sar"]): row for row in listed}
        for price, (name, phone), offer_id in zip(prices, names_and_phones, offer_ids, strict=True):
            row = by_price[Decimal(price)]
            assert str(row["offer_id"]) == offer_id
            assert row["status"] == "pending"
            assert row["carrier_name"] == name
            assert row["carrier_phone"] == phone

        third_carrier.client.rpc("withdraw_offer", {"p_offer": offer_ids[2]}).execute()
        after_withdraw = _get_offers(rules_customer, request_id)
        assert [_decimal(row["price_sar"]) for row in after_withdraw] == [
            Decimal("100"),
            Decimal("400"),
        ]
        assert offer_ids[2] not in {str(row["offer_id"]) for row in after_withdraw}

        rules_customer.client.rpc("accept_offer", {"p_offer": offer_ids[1]}).execute()
        after_accept = _get_offers(rules_customer, request_id)
        assert len(after_accept) == 1
        assert str(after_accept[0]["offer_id"]) == offer_ids[1]
        assert after_accept[0]["status"] == "accepted"
        assert after_accept[0]["carrier_phone"] == names_and_phones[1][1]
        assert _decimal(after_accept[0]["price_sar"]) == Decimal("100")
        hidden = {str(row["offer_id"]) for row in after_accept}
        assert offer_ids[0] not in hidden
        assert offer_ids[2] not in hidden
    finally:
        _cleanup(
            rules_customer,
            second_carrier,
            [request_id] if request_id else [],
            trips[1],
        )
        _delete_trip(rules_carrier, trips[0])
        _delete_trip(third_carrier, trips[2])


def test_IT_58_get_offers_rejects_another_customer_and_a_carrier(
    rules_customer: SignedIn,
    other_customer: SignedIn,
    rules_carrier: SignedIn,
) -> None:
    """IT-58: another customer and the offering carrier cannot call get_offers."""
    departure = _departure()
    trip_id = _create_trip(
        rules_carrier,
        departure,
        "Riyadh",
        "Jeddah",
        Decimal("100"),
        Decimal("1"),
    )
    request_id: str | None = None
    try:
        request_id = _create_request(rules_customer, departure, "IT-58", "Riyadh", "Jeddah")
        offer_id = _send_offer(rules_carrier, request_id, trip_id, 300)
        owned = _get_offers(rules_customer, request_id)
        assert len(owned) == 1
        assert str(owned[0]["offer_id"]) == offer_id
        _expect_error(other_customer, "get_offers", {"p_request": request_id}, "request not found")
        _expect_error(rules_carrier, "get_offers", {"p_request": request_id}, "request not found")
        again = _get_offers(rules_customer, request_id)
        assert [str(row["offer_id"]) for row in again] == [offer_id]
    finally:
        _cleanup(rules_customer, rules_carrier, [request_id] if request_id else [], trip_id)


def test_IT_59_sign_up_creates_customer_profile() -> None:
    """IT-59: sign-up as a customer creates a profile with that role and a null licence."""
    signed, full_name = _sign_up("customer", None)
    rows = select_eq(
        signed,
        "profiles",
        "id, role, full_name, license_number, license_verified_at",
        id=signed.user_id,
    )
    assert len(rows) == 1
    assert rows[0]["role"] == "customer"
    assert rows[0]["full_name"] == full_name
    assert rows[0]["license_number"] is None
    assert rows[0]["license_verified_at"] is None


def test_IT_60_sign_up_creates_carrier_profile_with_licence() -> None:
    """IT-60: sign-up as a carrier stores the licence number and leaves verification empty."""
    licence = f"TGA-IT-{uuid4().hex[:8]}"
    signed, full_name = _sign_up("carrier", licence)
    rows = select_eq(
        signed,
        "profiles",
        "id, role, full_name, license_number, license_verified_at",
        id=signed.user_id,
    )
    assert len(rows) == 1
    assert rows[0]["role"] == "carrier"
    assert rows[0]["full_name"] == full_name
    assert rows[0]["license_number"] == licence
    assert rows[0]["license_verified_at"] is None


def test_IT_61_other_carrier_cannot_read_confirmed_shipment() -> None:
    """IT-61: after another carrier is accepted, this carrier cannot read the shipment or the customer.

    Uses customer 17 and carriers 21 and 22, who have no accepted offer between
    them. can_view_profile stays true for any earlier accepted offer, including
    one on a request that was later cancelled.
    """
    customer = _sign_in_active("customer", 17)
    winner = _sign_in_active("carrier", 21)
    other = _sign_in_active("carrier", 22)
    departure = _departure()
    winner_trip = _create_trip(
        winner,
        departure,
        "Riyadh",
        "Jeddah",
        Decimal("100"),
        Decimal("1"),
    )
    other_trip = _create_trip(
        other,
        departure,
        "Riyadh",
        "Jeddah",
        Decimal("100"),
        Decimal("1"),
    )
    request_id: str | None = None
    try:
        request_id = _create_request(customer, departure, "IT-61", "Riyadh", "Jeddah")
        winner_offer = _send_offer(winner, request_id, winner_trip, 300)
        other_offer = _send_offer(other, request_id, other_trip, 450)
        customer.client.rpc("accept_offer", {"p_offer": winner_offer}).execute()
        assert _status(customer, request_id) == "confirmed"
        rejected = select_eq(customer, "offers", "id, status", id=other_offer)
        assert len(rejected) == 1
        assert rejected[0]["status"] == "rejected"

        customer_name, customer_phone = _profile_contact(customer)
        assert select_eq(customer, "packages", "id", request_id=request_id)
        assert _history(customer, request_id)

        assert select_eq(other, "shipment_requests", "id", id=request_id) == []
        assert select_eq(other, "packages", "id", request_id=request_id) == []
        assert select_eq(other, "status_history", "id", request_id=request_id) == []
        assert (
            select_eq(other, "profiles", "id, full_name, phone", id=customer.user_id) == []
        )
        allowed = other.client.rpc(
            "can_view_profile",
            {"p_profile": customer.user_id},
        ).execute()
        assert allowed.data is False

        visible = select_eq(winner, "shipment_requests", "id, status", id=request_id)
        assert len(visible) == 1
        assert visible[0]["status"] == "confirmed"
        winner_profile = select_eq(
            winner,
            "profiles",
            "id, full_name, phone",
            id=customer.user_id,
        )
        assert len(winner_profile) == 1
        assert winner_profile[0]["full_name"] == customer_name
        assert winner_profile[0]["phone"] == customer_phone
    finally:
        _cleanup(customer, winner, [request_id] if request_id else [], winner_trip)
        _delete_trip(other, other_trip)


def test_IT_62_withdraw_last_pending_offer_returns_request_to_open(
    rules_customer: SignedIn,
    rules_carrier: SignedIn,
    second_carrier: SignedIn,
) -> None:
    """IT-62: withdrawing one pending offer leaves the request offered; the last one returns it to open."""
    departure = _departure()
    first_trip = _create_trip(
        rules_carrier,
        departure,
        "Riyadh",
        "Jeddah",
        Decimal("100"),
        Decimal("1"),
    )
    second_trip = _create_trip(
        second_carrier,
        departure,
        "Riyadh",
        "Jeddah",
        Decimal("100"),
        Decimal("1"),
    )
    request_id: str | None = None
    try:
        request_id = _create_request(rules_customer, departure, "IT-62", "Riyadh", "Jeddah")
        first_offer = _send_offer(rules_carrier, request_id, first_trip, 300)
        second_offer = _send_offer(second_carrier, request_id, second_trip, 450)
        assert _status(rules_customer, request_id) == "offered"
        rules_carrier.client.rpc("withdraw_offer", {"p_offer": first_offer}).execute()
        assert _status(rules_customer, request_id) == "offered"
        first = select_eq(rules_customer, "offers", "id, status", id=first_offer)
        second = select_eq(rules_customer, "offers", "id, status", id=second_offer)
        assert first and first[0]["status"] == "withdrawn"
        assert second and second[0]["status"] == "pending"

        second_carrier.client.rpc("withdraw_offer", {"p_offer": second_offer}).execute()
        assert _status(rules_customer, request_id) == "open"
        second = select_eq(rules_customer, "offers", "id, status", id=second_offer)
        assert second and second[0]["status"] == "withdrawn"
        history = _history(rules_customer, request_id)
        assert history[-1]["status"] == "open"
        assert history[-1]["note"] == "All offers withdrawn"
    finally:
        _cleanup(
            rules_customer,
            rules_carrier,
            [request_id] if request_id else [],
            first_trip,
        )
        _delete_trip(second_carrier, second_trip)


def test_IT_63_withdraw_non_pending_offer_is_rejected(
    rules_customer: SignedIn,
    rules_carrier: SignedIn,
) -> None:
    """IT-63: withdrawing an offer that is no longer pending is rejected."""
    departure = _departure()
    trip_id = _create_trip(
        rules_carrier,
        departure,
        "Riyadh",
        "Jeddah",
        Decimal("100"),
        Decimal("1"),
    )
    request_id: str | None = None
    try:
        request_id = _create_request(rules_customer, departure, "IT-63", "Riyadh", "Jeddah")
        offer_id = _send_offer(rules_carrier, request_id, trip_id, 300)
        rules_carrier.client.rpc("withdraw_offer", {"p_offer": offer_id}).execute()
        assert _status(rules_customer, request_id) == "open"
        _expect_error(
            rules_carrier,
            "withdraw_offer",
            {"p_offer": offer_id},
            "only pending offers can be withdrawn",
        )
        offer = select_eq(rules_customer, "offers", "id, status", id=offer_id)
        assert len(offer) == 1
        assert offer[0]["status"] == "withdrawn"
        assert _status(rules_customer, request_id) == "open"
    finally:
        _cleanup(rules_customer, rules_carrier, [request_id] if request_id else [], trip_id)


def test_IT_64_withdraw_another_carriers_offer_is_rejected(
    rules_customer: SignedIn,
    rules_carrier: SignedIn,
    second_carrier: SignedIn,
) -> None:
    """IT-64: a carrier cannot withdraw an offer that belongs to someone else."""
    departure = _departure()
    trip_id = _create_trip(
        rules_carrier,
        departure,
        "Riyadh",
        "Jeddah",
        Decimal("100"),
        Decimal("1"),
    )
    request_id: str | None = None
    try:
        request_id = _create_request(rules_customer, departure, "IT-64", "Riyadh", "Jeddah")
        offer_id = _send_offer(rules_carrier, request_id, trip_id, 300)
        _expect_error(
            second_carrier,
            "withdraw_offer",
            {"p_offer": offer_id},
            "offer not found",
        )
        offer = select_eq(rules_customer, "offers", "id, status", id=offer_id)
        assert len(offer) == 1
        assert offer[0]["status"] == "pending"
        assert _status(rules_customer, request_id) == "offered"
    finally:
        _cleanup(rules_customer, rules_carrier, [request_id] if request_id else [], trip_id)


def test_IT_65_second_pending_offer_from_same_carrier_is_rejected(
    rules_customer: SignedIn,
    rules_carrier: SignedIn,
) -> None:
    """IT-65: a carrier cannot send a second pending offer on the same request."""
    departure = _departure()
    trip_id = _create_trip(
        rules_carrier,
        departure,
        "Riyadh",
        "Jeddah",
        Decimal("100"),
        Decimal("1"),
    )
    request_id: str | None = None
    try:
        request_id = _create_request(rules_customer, departure, "IT-65", "Riyadh", "Jeddah")
        offer_id = _send_offer(rules_carrier, request_id, trip_id, 300)
        try:
            _send_offer(rules_carrier, request_id, trip_id, 350)
        except APIError as exc:
            text = _api_text(exc)
            assert exc.code == "23505" or "one_pending_offer_per_carrier" in text, text
        else:
            raise AssertionError("a second pending offer was accepted")
        offers = select_eq(
            rules_carrier,
            "offers",
            "id, status",
            request_id=request_id,
            carrier_id=rules_carrier.user_id,
        )
        assert len(offers) == 1
        assert str(offers[0]["id"]) == offer_id
        assert offers[0]["status"] == "pending"
        assert _status(rules_customer, request_id) == "offered"
    finally:
        _cleanup(rules_customer, rules_carrier, [request_id] if request_id else [], trip_id)


def test_IT_66_carrier_loses_customer_profile_after_cancel() -> None:
    """IT-66: the accepted carrier can read the customer, and cannot after that request is cancelled.

    The customer can still read the carrier. Uses customer 19 and carrier 23.
    """
    customer = _sign_in_active("customer", 19)
    carrier = _sign_in_active("carrier", 23)
    departure = _departure()
    trip_id = _create_trip(
        carrier,
        departure,
        "Riyadh",
        "Jeddah",
        Decimal("100"),
        Decimal("1"),
    )
    request_id: str | None = None
    try:
        request_id = _create_request(customer, departure, "IT-66", "Riyadh", "Jeddah")
        offer_id = _send_offer(carrier, request_id, trip_id, 300)
        customer.client.rpc("accept_offer", {"p_offer": offer_id}).execute()
        assert _status(customer, request_id) == "confirmed"

        customer_name, customer_phone = _profile_contact(customer)
        carrier_name, carrier_phone = _profile_contact(carrier)
        visible = select_eq(carrier, "profiles", "id, full_name, phone", id=customer.user_id)
        assert len(visible) == 1
        assert visible[0]["full_name"] == customer_name
        assert visible[0]["phone"] == customer_phone
        allowed = carrier.client.rpc(
            "can_view_profile",
            {"p_profile": customer.user_id},
        ).execute()
        assert allowed.data is True

        customer.client.rpc(
            "cancel_request",
            {"p_request": request_id, "p_reason": "IT-66 customer cancelled"},
        ).execute()
        assert _status(customer, request_id) == "cancelled"
        assert (
            select_eq(carrier, "profiles", "id, full_name, phone", id=customer.user_id) == []
        )
        hidden = carrier.client.rpc(
            "can_view_profile",
            {"p_profile": customer.user_id},
        ).execute()
        assert hidden.data is False

        carrier_profile = select_eq(
            customer,
            "profiles",
            "id, full_name, phone",
            id=carrier.user_id,
        )
        assert len(carrier_profile) == 1
        assert carrier_profile[0]["full_name"] == carrier_name
        assert carrier_profile[0]["phone"] == carrier_phone
        still_allowed = customer.client.rpc(
            "can_view_profile",
            {"p_profile": carrier.user_id},
        ).execute()
        assert still_allowed.data is True
    finally:
        _cleanup(customer, carrier, [request_id] if request_id else [], trip_id)
