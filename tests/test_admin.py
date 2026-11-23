"""IT-39 onward: admin actions against the seeded dev project.

Signs in with the anon key as TEST_ADMIN_EMAIL / TEST_ADMIN_PASSWORD from
.env. Skips when either value is missing. The password is never written
to a file.

Customer 14 creates shipments. Carrier 17 (verified) owns the trips.
Carrier 26 (unverified, has a licence number) is verified and then
restored. Customer 18 is suspended and then restored. Customer 12 and
carrier 11 are suspended and are not used.
"""

from __future__ import annotations

import os
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from postgrest.exceptions import APIError
from supabase import create_client

from support import SignedIn, seed_email, select_eq, settings, sign_in

MISSING_ADMIN = (
    "TEST_ADMIN_EMAIL and TEST_ADMIN_PASSWORD are not set in .env. "
    "These tests sign in as an admin with the anon key only, and they "
    "skip until both values are set."
)

SHIPMENT_CUSTOMER = 14
ACCOUNT_CUSTOMER = 18
SHIPMENT_CARRIER = 17
LICENSE_CARRIER = 26
ORIGIN = "Riyadh"
DESTINATION = "Jeddah"


def _api_text(exc: APIError) -> str:
    parts = [exc.message, exc.code, exc.hint, str(exc.details or "")]
    return " ".join(part for part in parts if part).lower()


def _decimal(value: object) -> Decimal:
    return Decimal(str(value))


def _scalar(data: object) -> object:
    if isinstance(data, dict) and len(data) == 1:
        return next(iter(data.values()))
    if isinstance(data, list) and len(data) == 1:
        return _scalar(data[0])
    return data


def _departure() -> date:
    """Far enough ahead that both the local date and the database date accept it."""
    return date.today() + timedelta(days=14)


def _pickup_at() -> str:
    """More than 24 hours away, so a confirmed cancellation is not late."""
    return (datetime.now(timezone.utc) + timedelta(hours=48)).isoformat()


def _require_active(user: SignedIn, role: str) -> None:
    rows = select_eq(user, "profiles", "id, role, account_status", id=user.user_id)
    assert len(rows) == 1
    assert rows[0]["role"] == role
    assert rows[0]["account_status"] == "active", f"{user.email} is suspended"


def _sign_in_admin() -> SignedIn:
    """Anon-key session for the admin named in the environment.

    The password is read here and passed only to sign-in. It is not stored
    on the session object and it is not written anywhere.
    """
    email = os.environ.get("TEST_ADMIN_EMAIL", "").strip()
    password = os.environ.get("TEST_ADMIN_PASSWORD", "").strip()
    if not email or not password:
        pytest.skip(MISSING_ADMIN)
    current = settings()
    client = create_client(current.url, current.anon_key)
    try:
        result = client.auth.sign_in_with_password({"email": email, "password": password})
    except Exception:
        raise RuntimeError(f"admin sign-in failed for {email}") from None
    account = result.user
    if account is None or not account.id:
        raise RuntimeError(f"admin sign-in failed for {email}")
    signed = SignedIn(client=client, user_id=str(account.id), email=email)
    is_admin = client.rpc("is_admin").execute().data
    if is_admin is not True:
        raise AssertionError(f"{email} signed in but is_admin() returned {is_admin!r}")
    profile = select_eq(signed, "profiles", "id, role, account_status", id=signed.user_id)
    assert len(profile) == 1
    assert profile[0]["role"] == "admin"
    assert profile[0]["account_status"] == "active"
    return signed


@pytest.fixture(scope="module")
def admin() -> SignedIn:
    return _sign_in_admin()


@pytest.fixture(scope="module")
def shipment_customer(admin: SignedIn) -> SignedIn:
    del admin
    user = sign_in(seed_email("customer", SHIPMENT_CUSTOMER))
    _require_active(user, "customer")
    return user


@pytest.fixture(scope="module")
def shipment_carrier(admin: SignedIn) -> SignedIn:
    del admin
    user = sign_in(seed_email("carrier", SHIPMENT_CARRIER))
    _require_active(user, "carrier")
    profile = select_eq(user, "profiles", "license_verified_at", id=user.user_id)
    assert profile and profile[0]["license_verified_at"], f"{user.email} is not verified"
    return user


@pytest.fixture(scope="module")
def account_customer(admin: SignedIn) -> SignedIn:
    del admin
    user = sign_in(seed_email("customer", ACCOUNT_CUSTOMER))
    _require_active(user, "customer")
    return user


@pytest.fixture(scope="module")
def license_carrier(admin: SignedIn) -> SignedIn:
    del admin
    user = sign_in(seed_email("carrier", LICENSE_CARRIER))
    _require_active(user, "carrier")
    return user


def _expect_error(user: SignedIn, function: str, params: dict, needle: str) -> None:
    try:
        user.client.rpc(function, params).execute()
    except APIError as exc:
        text = _api_text(exc)
        assert needle in text, text
        return
    raise AssertionError(f"{function} was accepted")


def _license(viewer: SignedIn, user_id: str) -> dict:
    rows = select_eq(
        viewer,
        "profiles",
        "id, role, license_number, license_verified_at, license_verified_by",
        id=user_id,
    )
    assert len(rows) == 1
    return rows[0]


def _set_license(admin: SignedIn, user_id: str, verified: bool) -> None:
    admin.client.rpc(
        "set_license_verification",
        {"p_user": user_id, "p_verified": verified},
    ).execute()


def _account_status(viewer: SignedIn, user_id: str) -> str:
    rows = select_eq(viewer, "profiles", "id, account_status", id=user_id)
    assert len(rows) == 1
    return str(rows[0]["account_status"])


def _set_account_status(admin: SignedIn, user_id: str, status: str) -> None:
    admin.client.rpc(
        "set_account_status",
        {"p_user": user_id, "p_status": status},
    ).execute()


def _create_trip(carrier: SignedIn, departure: date) -> str:
    vehicles = select_eq(carrier, "vehicles", "id, carrier_id")
    assert vehicles, f"{carrier.email} has no vehicle"
    assert vehicles[0]["carrier_id"] == carrier.user_id
    result = (
        carrier.client.table("trips")
        .insert(
            {
                "carrier_id": carrier.user_id,
                "vehicle_id": vehicles[0]["id"],
                "origin_city": ORIGIN,
                "destination_city": DESTINATION,
                "departure_date": departure.isoformat(),
                "arrival_date": (departure + timedelta(days=1)).isoformat(),
                "available_weight_kg": 100,
                "available_volume_m3": 1,
            }
        )
        .execute()
    )
    rows = result.data or []
    assert rows, "trip insert returned no row"
    return str(rows[0]["id"])


def _create_request(customer: SignedIn, departure: date, label: str) -> str:
    pickup = f"{label} {uuid4().hex} pickup, {ORIGIN}"
    (
        customer.client.table("shipment_requests")
        .insert(
            {
                "customer_id": customer.user_id,
                "pickup_address": pickup,
                "pickup_city": ORIGIN,
                "destination_address": f"{label} delivery, {DESTINATION}",
                "destination_city": DESTINATION,
                "preferred_pickup_date": departure.isoformat(),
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
                "length_cm": 10,
                "width_cm": 10,
                "height_cm": 10,
                "weight_kg": 1,
                "quantity": 1,
            }
        )
        .execute()
    )
    assert package.data, "package insert returned no row"
    return request_id


def _send_offer(carrier: SignedIn, request_id: str, trip_id: str, price: int) -> str:
    result = (
        carrier.client.table("offers")
        .insert(
            {
                "request_id": request_id,
                "carrier_id": carrier.user_id,
                "trip_id": trip_id,
                "price_sar": price,
                "proposed_pickup_at": _pickup_at(),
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
    data = _scalar(customer.client.rpc("request_totals", {"p_request": request_id}).execute().data)
    assert isinstance(data, dict)
    return _decimal(data["total_weight_kg"]), _decimal(data["total_volume_m3"])


def _history(customer: SignedIn, request_id: str) -> list[dict]:
    data = (
        customer.client.table("status_history")
        .select("id, status, note, changed_by")
        .eq("request_id", request_id)
        .order("id")
        .execute()
        .data
        or []
    )
    return list(data)


def _accept(customer: SignedIn, offer_id: str) -> None:
    customer.client.rpc("accept_offer", {"p_offer": offer_id}).execute()


def _advance(carrier: SignedIn, request_id: str, expected: str) -> str:
    data = carrier.client.rpc(
        "advance_shipment_status",
        {"p_request": request_id, "p_expected": expected},
    ).execute().data
    return str(_scalar(data))


def _delete_trip(carrier: SignedIn, trip_id: str) -> None:
    carrier.client.table("trips").delete().eq("id", trip_id).execute()


def _cleanup(customer: SignedIn, carrier: SignedIn, request_id: str, trip_id: str) -> None:
    """Cancel a request that can still be cancelled, then delete the trip when no accepted offer remains."""
    try:
        rows = select_eq(
            customer,
            "shipment_requests",
            "id, status, accepted_offer_id",
            id=request_id,
        )
        if rows and rows[0]["status"] in ("open", "offered", "confirmed"):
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
        accepted = rows[0]["accepted_offer_id"] if rows else None
    except APIError:
        return
    if accepted:
        return
    try:
        _delete_trip(carrier, trip_id)
    except APIError:
        return


def _confirmed_shipment(
    customer: SignedIn,
    carrier: SignedIn,
    label: str,
) -> tuple[str, str, str, tuple[Decimal, Decimal]]:
    """Create a confirmed shipment. Returns request id, trip id, offer id, and capacity before accept."""
    departure = _departure()
    trip_id = _create_trip(carrier, departure)
    request_id = _create_request(customer, departure, label)
    offer_id = _send_offer(carrier, request_id, trip_id, 300)
    before = _capacity(carrier, trip_id)
    weight, volume = _totals(customer, request_id)
    assert weight > 0 and volume > 0
    _accept(customer, offer_id)
    assert _status(customer, request_id) == "confirmed"
    assert _capacity(carrier, trip_id) == (before[0] - weight, before[1] - volume)
    return request_id, trip_id, offer_id, before


def test_IT_39_license_verification_verify_and_unverify(
    admin: SignedIn,
    shipment_customer: SignedIn,
    license_carrier: SignedIn,
) -> None:
    """IT-39: set_license_verification verifies and unverifies a carrier, and a non-admin cannot call it."""
    carrier_id = license_carrier.user_id
    before = _license(admin, carrier_id)
    assert before["role"] == "carrier"
    assert before["license_number"], f"{license_carrier.email} has no licence number"
    was_verified = before["license_verified_at"] is not None
    try:
        _expect_error(
            shipment_customer,
            "set_license_verification",
            {"p_user": carrier_id, "p_verified": True},
            "not allowed",
        )
        unchanged = _license(admin, carrier_id)
        assert unchanged["license_verified_at"] == before["license_verified_at"]
        assert unchanged["license_verified_by"] == before["license_verified_by"]

        _set_license(admin, carrier_id, True)
        verified = _license(admin, carrier_id)
        assert verified["license_verified_at"] is not None
        assert str(verified["license_verified_by"]) == admin.user_id

        _set_license(admin, carrier_id, False)
        cleared = _license(admin, carrier_id)
        assert cleared["license_verified_at"] is None
        assert cleared["license_verified_by"] is None
    finally:
        current = _license(admin, carrier_id)
        if (current["license_verified_at"] is not None) != was_verified:
            _set_license(admin, carrier_id, was_verified)


def test_IT_40_remove_carrier_on_confirmed_returns_capacity(
    admin: SignedIn,
    shipment_customer: SignedIn,
    shipment_carrier: SignedIn,
) -> None:
    """IT-40: admin_remove_carrier works only on a confirmed shipment, returns it to open, and gives the capacity back."""
    departure = _departure()
    trip_id = _create_trip(shipment_carrier, departure)
    request_id = _create_request(shipment_customer, departure, "IT-40")
    try:
        offer_id = _send_offer(shipment_carrier, request_id, trip_id, 300)
        assert _status(shipment_customer, request_id) == "offered"
        before = _capacity(shipment_carrier, trip_id)
        _expect_error(
            admin,
            "admin_remove_carrier",
            {"p_request": request_id, "p_reason": "IT-40 too early"},
            "only a confirmed shipment",
        )
        assert _status(shipment_customer, request_id) == "offered"
        assert _capacity(shipment_carrier, trip_id) == before

        weight, volume = _totals(shipment_customer, request_id)
        assert weight > 0 and volume > 0
        _accept(shipment_customer, offer_id)
        assert _status(shipment_customer, request_id) == "confirmed"
        assert _capacity(shipment_carrier, trip_id) == (before[0] - weight, before[1] - volume)

        reason = "IT-40 carrier removed before pickup"
        admin.client.rpc(
            "admin_remove_carrier",
            {"p_request": request_id, "p_reason": reason},
        ).execute()
        request = select_eq(
            shipment_customer,
            "shipment_requests",
            "id, status, accepted_offer_id",
            id=request_id,
        )
        assert len(request) == 1
        assert request[0]["status"] == "open"
        assert request[0]["accepted_offer_id"] is None
        offer = select_eq(shipment_customer, "offers", "id, status", id=offer_id)
        assert len(offer) == 1
        assert offer[0]["status"] == "rejected"
        assert _capacity(shipment_carrier, trip_id) == before
        history = _history(shipment_customer, request_id)
        assert history[-1]["status"] == "open"
        assert history[-1]["note"] == f"Carrier removed: {reason}"
        assert str(history[-1]["changed_by"]) == admin.user_id
    finally:
        _cleanup(shipment_customer, shipment_carrier, request_id, trip_id)


def test_IT_41_remove_carrier_rejected_after_pickup(
    admin: SignedIn,
    shipment_customer: SignedIn,
    shipment_carrier: SignedIn,
) -> None:
    """IT-41: admin_remove_carrier is rejected after pickup."""
    request_id, trip_id, offer_id, before = _confirmed_shipment(
        shipment_customer,
        shipment_carrier,
        "IT-41",
    )
    try:
        assert _advance(shipment_carrier, request_id, "confirmed") == "picked_up"
        reduced = _capacity(shipment_carrier, trip_id)
        assert reduced != before
        history = _history(shipment_customer, request_id)
        _expect_error(
            admin,
            "admin_remove_carrier",
            {"p_request": request_id, "p_reason": "IT-41 after pickup"},
            "only a confirmed shipment",
        )
        assert _status(shipment_customer, request_id) == "picked_up"
        assert _capacity(shipment_carrier, trip_id) == reduced
        offer = select_eq(shipment_customer, "offers", "id, status", id=offer_id)
        assert len(offer) == 1
        assert offer[0]["status"] == "accepted"
        assert _history(shipment_customer, request_id) == history
    finally:
        _cleanup(shipment_customer, shipment_carrier, request_id, trip_id)


def test_IT_42_admin_advance_requires_note_and_current_status(
    admin: SignedIn,
    shipment_customer: SignedIn,
    shipment_carrier: SignedIn,
) -> None:
    """IT-42: admin_advance_status requires a note, moves one step, stores the note, and rejects an outdated expected status."""
    request_id, trip_id, _offer_id, _before = _confirmed_shipment(
        shipment_customer,
        shipment_carrier,
        "IT-42",
    )
    try:
        history = _history(shipment_customer, request_id)
        _expect_error(
            admin,
            "admin_advance_status",
            {"p_request": request_id, "p_expected": "confirmed", "p_note": "   "},
            "a note is required",
        )
        assert _status(shipment_customer, request_id) == "confirmed"
        assert _history(shipment_customer, request_id) == history

        note = "IT-42 admin moved this shipment"
        data = admin.client.rpc(
            "admin_advance_status",
            {"p_request": request_id, "p_expected": "confirmed", "p_note": note},
        ).execute().data
        assert str(_scalar(data)) == "picked_up"
        assert _status(shipment_customer, request_id) == "picked_up"
        advanced = _history(shipment_customer, request_id)
        assert [row["status"] for row in advanced] == [
            "open",
            "offered",
            "confirmed",
            "picked_up",
        ]
        assert advanced[-1]["note"] == f"Updated by admin: {note}"
        assert str(advanced[-1]["changed_by"]) == admin.user_id

        _expect_error(
            admin,
            "admin_advance_status",
            {
                "p_request": request_id,
                "p_expected": "confirmed",
                "p_note": "IT-42 outdated expected status",
            },
            "status already updated",
        )
        assert _status(shipment_customer, request_id) == "picked_up"
        assert _history(shipment_customer, request_id) == advanced
    finally:
        _cleanup(shipment_customer, shipment_carrier, request_id, trip_id)


def test_IT_43_set_account_status_suspend_and_reactivate(
    admin: SignedIn,
    shipment_customer: SignedIn,
    account_customer: SignedIn,
) -> None:
    """IT-43: set_account_status suspends and reactivates a user, and a non-admin cannot call it."""
    user_id = account_customer.user_id
    original = _account_status(account_customer, user_id)
    assert original == "active", f"{account_customer.email} is not active"
    try:
        _expect_error(
            shipment_customer,
            "set_account_status",
            {"p_user": user_id, "p_status": "suspended"},
            "not allowed",
        )
        assert _account_status(account_customer, user_id) == original

        _set_account_status(admin, user_id, "suspended")
        assert _account_status(admin, user_id) == "suspended"

        _set_account_status(admin, user_id, "active")
        assert _account_status(account_customer, user_id) == "active"
    finally:
        if _account_status(admin, user_id) != original:
            _set_account_status(admin, user_id, original)


def test_IT_44_non_admin_cannot_call_admin_functions(
    admin: SignedIn,
    shipment_customer: SignedIn,
    account_customer: SignedIn,
    license_carrier: SignedIn,
) -> None:
    """IT-44: a non-admin cannot call any admin function."""
    assert shipment_customer.client.rpc("is_admin").execute().data is False
    license_before = _license(admin, license_carrier.user_id)
    was_verified = license_before["license_verified_at"] is not None
    status_before = _account_status(account_customer, account_customer.user_id)
    try:
        _expect_error(
            shipment_customer,
            "set_license_verification",
            {"p_user": license_carrier.user_id, "p_verified": True},
            "not allowed",
        )
        _expect_error(
            shipment_customer,
            "set_account_status",
            {"p_user": account_customer.user_id, "p_status": "suspended"},
            "not allowed",
        )
        _expect_error(
            shipment_customer,
            "admin_remove_carrier",
            {"p_request": str(uuid4()), "p_reason": "IT-44"},
            "not allowed",
        )
        _expect_error(
            shipment_customer,
            "admin_advance_status",
            {
                "p_request": str(uuid4()),
                "p_expected": "confirmed",
                "p_note": "IT-44",
            },
            "not allowed",
        )
        count = _scalar(
            shipment_customer.client.rpc(
                "active_shipment_count",
                {"p_user": shipment_customer.user_id},
            )
            .execute()
            .data
        )
        assert int(count) == 0
        assert _license(admin, license_carrier.user_id)["license_verified_at"] == (
            license_before["license_verified_at"]
        )
        assert _account_status(account_customer, account_customer.user_id) == status_before
    finally:
        if (_license(admin, license_carrier.user_id)["license_verified_at"] is not None) != was_verified:
            _set_license(admin, license_carrier.user_id, was_verified)
        if _account_status(admin, account_customer.user_id) != status_before:
            _set_account_status(admin, account_customer.user_id, status_before)
