"""IT-20 onward: permission rules against the seeded dev project.

Carriers 01–25 are verified. Carriers 26–30 are not. The offered scenario
is carrier 01 on customer 01's demo request. seed.py does not suspend anyone.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

import pytest
from postgrest.exceptions import APIError

from support import SignedIn, seed_email, select_eq, sign_in

VERIFIED_CARRIER_COUNT = 25
CARRIER_COUNT = 30
CUSTOMER_COUNT = 20


@dataclass
class SuspendedAccounts:
    customer: SignedIn | None
    carrier: SignedIn | None
    note: str


def _api_text(exc: APIError) -> str:
    parts = [exc.message, exc.code, exc.hint, str(exc.details or "")]
    return " ".join(part for part in parts if part).lower()


def _future_pickup() -> str:
    return (datetime.now(timezone.utc) + timedelta(days=3)).isoformat()


def _rpc_bool(user: SignedIn, function: str, params: dict) -> bool:
    data = user.client.rpc(function, params).execute().data
    if isinstance(data, bool):
        return data
    raise AssertionError(f"{function} returned {data!r}")


def _active_trip_id(carrier: SignedIn) -> str:
    trips = select_eq(carrier, "trips", "id, carrier_id, status", status="active")
    assert trips, f"{carrier.email} has no active trip"
    assert all(row["carrier_id"] == carrier.user_id for row in trips)
    return str(trips[0]["id"])


def _insert_offer(carrier: SignedIn, request_id: str, trip_id: str) -> tuple[str | None, APIError | None]:
    try:
        result = (
            carrier.client.table("offers")
            .insert(
                {
                    "request_id": request_id,
                    "carrier_id": carrier.user_id,
                    "trip_id": trip_id,
                    "price_sar": 100,
                    "proposed_pickup_at": _future_pickup(),
                }
            )
            .execute()
        )
    except APIError as exc:
        return None, exc
    rows = result.data or []
    if not rows:
        return None, None
    return str(rows[0]["id"]), None


def _withdraw(carrier: SignedIn, offer_id: str) -> None:
    carrier.client.rpc("withdraw_offer", {"p_offer": offer_id}).execute()


def _own_pending_request_ids(carrier: SignedIn) -> set[str]:
    rows = select_eq(carrier, "offers", "request_id, status", status="pending")
    return {str(row["request_id"]) for row in rows}


def _unverified_match() -> tuple[SignedIn, str, str] | None:
    """First unverified carrier whose trip has a matching open or offered request."""
    for number in range(VERIFIED_CARRIER_COUNT + 1, CARRIER_COUNT + 1):
        carrier = sign_in(seed_email("carrier", number))
        profile = select_eq(carrier, "profiles", "id, license_verified_at", id=carrier.user_id)
        assert profile, f"{carrier.email} has no profile"
        if profile[0]["license_verified_at"] is not None:
            continue
        trips = select_eq(carrier, "trips", "id", status="active")
        if not trips:
            continue
        trip_id = str(trips[0]["id"])
        matches = (
            carrier.client.rpc("compatible_requests", {"p_trip": trip_id}).execute().data or []
        )
        fresh = [
            str(row["request_id"])
            for row in matches
            if str(row["request_id"]) not in _own_pending_request_ids(carrier)
        ]
        if fresh:
            return carrier, trip_id, fresh[0]
    return None


def _open_request_that_fits_but_does_not_match(carrier: SignedIn, trip_id: str) -> str | None:
    already = _own_pending_request_ids(carrier)
    rows = (
        carrier.client.table("shipment_requests")
        .select("id, status")
        .eq("status", "open")
        .limit(200)
        .execute()
        .data
        or []
    )
    for row in rows:
        request_id = str(row["id"])
        if request_id in already:
            continue
        params = {"p_request": request_id, "p_trip": trip_id}
        if _rpc_bool(carrier, "request_matches_trip", params):
            continue
        if _rpc_bool(carrier, "request_fits_trip", params):
            return request_id
    return None


def _find_suspended() -> SuspendedAccounts:
    """Sign in as each seeded user and read that user's own account_status."""
    found_customer: SignedIn | None = None
    found_carrier: SignedIn | None = None
    for number in range(1, CUSTOMER_COUNT + 1):
        if found_customer is not None:
            break
        user = sign_in(seed_email("customer", number))
        profile = select_eq(user, "profiles", "id, account_status", id=user.user_id)
        if profile and profile[0]["account_status"] == "suspended":
            found_customer = user
    for number in range(1, CARRIER_COUNT + 1):
        if found_carrier is not None:
            break
        user = sign_in(seed_email("carrier", number))
        profile = select_eq(user, "profiles", "id, account_status", id=user.user_id)
        if profile and profile[0]["account_status"] == "suspended":
            found_carrier = user
    if found_customer is None and found_carrier is None:
        note = (
            "No seeded user is suspended. seed.py never sets account_status "
            "to suspended, and none of the seeded accounts is suspended now."
        )
    else:
        note = ""
    return SuspendedAccounts(found_customer, found_carrier, note)


@pytest.fixture(scope="session")
def suspended_accounts() -> SuspendedAccounts:
    return _find_suspended()


def test_IT_20_unverified_carrier_cannot_create_offer() -> None:
    """IT-20: a carrier without a verified licence cannot create an offer."""
    match = _unverified_match()
    if match is None:
        pytest.skip(
            "No unverified carrier (26–30) has a matching open or offered request, "
            "so the licence check could not be reached. No offer was created."
        )
    carrier, trip_id, request_id = match
    offer_id, error = _insert_offer(carrier, request_id, trip_id)
    if offer_id is not None:
        _withdraw(carrier, offer_id)
        raise AssertionError("unverified carrier created an offer; it was withdrawn")
    assert error is not None, "unverified carrier created an offer without an id"
    assert "licence is pending verification" in _api_text(error)
    leftover = select_eq(
        carrier,
        "offers",
        "id, request_id",
        request_id=request_id,
        carrier_id=carrier.user_id,
    )
    assert leftover == []


def test_IT_21_carrier_cannot_offer_on_unmatched_request() -> None:
    """IT-21: a carrier cannot send an offer on a request that does not match the selected trip."""
    carrier = sign_in(seed_email("carrier", 12))
    profile = select_eq(carrier, "profiles", "id, license_verified_at", id=carrier.user_id)
    assert profile and profile[0]["license_verified_at"] is not None
    trip_id = _active_trip_id(carrier)
    request_id = _open_request_that_fits_but_does_not_match(carrier, trip_id)
    if request_id is None:
        pytest.skip(
            "No open request fits carrier12's trip while failing the route and date match. "
            "No offer was created."
        )
    before = select_eq(carrier, "shipment_requests", "id, status", id=request_id)
    assert before and before[0]["status"] == "open"
    offer_id, error = _insert_offer(carrier, request_id, trip_id)
    if offer_id is not None:
        _withdraw(carrier, offer_id)
        raise AssertionError("carrier created an offer on a non-matching request; it was withdrawn")
    assert error is not None
    assert "does not match the route and date" in _api_text(error)
    after = select_eq(carrier, "shipment_requests", "id, status", id=request_id)
    assert after and after[0]["status"] == "open"
    leftover = select_eq(
        carrier,
        "offers",
        "id",
        request_id=request_id,
        carrier_id=carrier.user_id,
    )
    assert leftover == []


def test_IT_22_suspended_customer_cannot_create_request(
    suspended_accounts: SuspendedAccounts,
) -> None:
    """IT-22: a suspended customer cannot create a shipment request."""
    customer = suspended_accounts.customer
    if customer is None:
        pytest.skip(suspended_accounts.note)
    pickup = (date.today() + timedelta(days=2)).isoformat()
    created_id: str | None = None
    try:
        result = (
            customer.client.table("shipment_requests")
            .insert(
                {
                    "customer_id": customer.user_id,
                    "pickup_address": "IT-22 Pickup Road, Riyadh",
                    "pickup_city": "Riyadh",
                    "destination_address": "IT-22 Delivery Road, Jeddah",
                    "destination_city": "Jeddah",
                    "preferred_pickup_date": pickup,
                }
            )
            .execute()
        )
        rows = result.data or []
        if rows:
            created_id = str(rows[0]["id"])
    except APIError as exc:
        assert "row-level security" in _api_text(exc) or "permission denied" in _api_text(exc)
        return
    if created_id is not None:
        customer.client.rpc(
            "cancel_request",
            {"p_request": created_id, "p_reason": "IT-22 cleanup"},
        ).execute()
    raise AssertionError("suspended customer created a shipment request")


def test_IT_23_suspended_carrier_cannot_create_trip(
    suspended_accounts: SuspendedAccounts,
) -> None:
    """IT-23: a suspended carrier cannot create a trip."""
    carrier = suspended_accounts.carrier
    if carrier is None:
        pytest.skip(suspended_accounts.note or "No seeded carrier is suspended.")
    vehicles = select_eq(carrier, "vehicles", "id, carrier_id")
    assert vehicles, f"{carrier.email} has no vehicle to attach a trip to"
    departure = date.today() + timedelta(days=7)
    created_id: str | None = None
    try:
        result = (
            carrier.client.table("trips")
            .insert(
                {
                    "carrier_id": carrier.user_id,
                    "vehicle_id": vehicles[0]["id"],
                    "origin_city": "Riyadh",
                    "destination_city": "Jeddah",
                    "departure_date": departure.isoformat(),
                    "arrival_date": (departure + timedelta(days=1)).isoformat(),
                    "available_weight_kg": 1,
                    "available_volume_m3": 0.001,
                }
            )
            .execute()
        )
        rows = result.data or []
        if rows:
            created_id = str(rows[0]["id"])
    except APIError as exc:
        assert "row-level security" in _api_text(exc) or "permission denied" in _api_text(exc)
        return
    if created_id is not None:
        carrier.client.table("trips").delete().eq("id", created_id).execute()
    raise AssertionError("suspended carrier created a trip")


def test_IT_24_suspended_carrier_cannot_create_offer(
    suspended_accounts: SuspendedAccounts,
    customer_one: SignedIn,
) -> None:
    """IT-24: a suspended carrier cannot create an offer."""
    carrier = suspended_accounts.carrier
    if carrier is None:
        pytest.skip(suspended_accounts.note or "No seeded carrier is suspended.")
    trips = select_eq(carrier, "trips", "id, carrier_id", status="active")
    assert trips, f"{carrier.email} has no active trip"
    assert all(row["carrier_id"] == carrier.user_id for row in trips)
    trip_id = str(trips[0]["id"])
    try:
        carrier.client.rpc("compatible_requests", {"p_trip": trip_id}).execute()
    except APIError as exc:
        assert "trip not found" in _api_text(exc)
    else:
        raise AssertionError("suspended carrier browsed compatible requests for their own trip")

    open_requests = select_eq(customer_one, "shipment_requests", "id, status", status="open")
    assert open_requests, f"{customer_one.email} has no open request"
    request_id = str(open_requests[0]["id"])
    offer_id, error = _insert_offer(carrier, request_id, trip_id)
    if offer_id is not None:
        _withdraw(carrier, offer_id)
        raise AssertionError("suspended carrier created an offer; it was withdrawn")
    assert error is not None, "suspended carrier insert into offers was not rejected"
    leftover = select_eq(
        carrier,
        "offers",
        "id",
        request_id=request_id,
        carrier_id=carrier.user_id,
    )
    assert leftover == []
    still_open = select_eq(customer_one, "shipment_requests", "id, status", id=request_id)
    assert still_open and still_open[0]["status"] == "open"


def test_IT_25_client_cannot_update_request_status(customer_other: SignedIn) -> None:
    """IT-25: a customer cannot write shipment request status directly."""
    rows = select_eq(customer_other, "shipment_requests", "id, status", status="open")
    assert rows, "customer20 should have an open request"
    request_id = str(rows[0]["id"])
    try:
        customer_other.client.table("shipment_requests").update({"status": "open"}).eq(
            "id", request_id
        ).execute()
    except APIError as exc:
        again = select_eq(customer_other, "shipment_requests", "id, status", id=request_id)
        assert again and again[0]["status"] == "open"
        assert "permission denied" in _api_text(exc) or exc.code == "42501"
        return
    raise AssertionError("direct update of shipment_requests.status was allowed")


def test_IT_26_client_cannot_update_offer_status(carrier_other: SignedIn) -> None:
    """IT-26: a carrier cannot write offer status directly."""
    rows = select_eq(carrier_other, "offers", "id, status", status="pending")
    assert rows, "carrier02 should have the pending offer from the offered scenario"
    offer_id = str(rows[0]["id"])
    try:
        carrier_other.client.table("offers").update({"status": "pending"}).eq("id", offer_id).execute()
    except APIError as exc:
        again = select_eq(carrier_other, "offers", "id, status", id=offer_id)
        assert again and again[0]["status"] == "pending"
        assert "permission denied" in _api_text(exc) or exc.code == "42501"
        return
    raise AssertionError("direct update of offers.status was allowed")


def _assert_profile_update_rejected(user: SignedIn, column: str, new_value: str) -> None:
    columns = "id, role, account_status, license_verified_at"
    before = select_eq(user, "profiles", columns, id=user.user_id)
    assert len(before) == 1
    original = before[0][column]
    wrote = False
    try:
        user.client.table("profiles").update({column: new_value}).eq("id", user.user_id).execute()
        wrote = True
    except APIError as exc:
        after = select_eq(user, "profiles", columns, id=user.user_id)
        assert len(after) == 1
        assert after[0][column] == original
        text = _api_text(exc)
        assert (
            "permission denied" in text
            or exc.code == "42501"
            or "only an administrator" in text
        )
        return
    if wrote:
        try:
            user.client.table("profiles").update({column: original}).eq("id", user.user_id).execute()
        except APIError as exc:
            raise AssertionError(
                f"direct update of profiles.{column} was allowed and could not be restored"
            ) from exc
    raise AssertionError(f"direct update of profiles.{column} was allowed")


def test_IT_27_client_cannot_update_role(customer_other: SignedIn) -> None:
    """IT-27: a client cannot write role directly."""
    _assert_profile_update_rejected(customer_other, "role", "carrier")


def test_IT_28_client_cannot_update_account_status(customer_other: SignedIn) -> None:
    """IT-28: a client cannot write account_status directly."""
    _assert_profile_update_rejected(customer_other, "account_status", "suspended")


def test_IT_29_client_cannot_update_license_verified_at(carrier_one: SignedIn) -> None:
    """IT-29: a client cannot write license_verified_at directly."""
    _assert_profile_update_rejected(carrier_one, "license_verified_at", "1999-01-01T00:00:00+00:00")


def test_IT_30_customer_cannot_accept_another_customers_offer(
    customer_one: SignedIn,
    customer_other: SignedIn,
) -> None:
    """IT-30: a customer cannot accept an offer on another customer's request."""
    offers = select_eq(customer_one, "offers", "id, request_id, status", status="pending")
    assert offers, "customer01 should have the pending offer from the offered scenario"
    offer_id = str(offers[0]["id"])
    request_id = str(offers[0]["request_id"])
    before = select_eq(customer_one, "shipment_requests", "id, status", id=request_id)
    assert before and before[0]["status"] == "offered"
    try:
        customer_other.client.rpc("accept_offer", {"p_offer": offer_id}).execute()
    except APIError as exc:
        assert "not allowed" in _api_text(exc)
    else:
        raise AssertionError("customer20 accepted an offer on customer01's request")
    offer_after = select_eq(customer_one, "offers", "id, status", id=offer_id)
    request_after = select_eq(customer_one, "shipment_requests", "id, status", id=request_id)
    assert offer_after and offer_after[0]["status"] == "pending"
    assert request_after and request_after[0]["status"] == "offered"
