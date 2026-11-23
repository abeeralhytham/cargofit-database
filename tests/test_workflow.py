"""IT-31 onward: shipment workflow against the seeded dev project.

Each test creates its own request. Customer 13 and carriers 15 and 16 are
active. Customer 12 and carrier 11 are suspended and are not used here.
Carriers 01–10 and 14 stay on the seeded scenarios.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from postgrest.exceptions import APIError

from support import SignedIn, seed_email, select_eq, sign_in

CUSTOMER_NUMBER = 13
CARRIER_NUMBER = 15
SECOND_CARRIER_NUMBER = 16
ORIGIN = "Riyadh"
DESTINATION = "Jeddah"


def _api_text(exc: APIError) -> str:
    parts = [exc.message, exc.code, exc.hint, str(exc.details or "")]
    return " ".join(part for part in parts if part).lower()


def _decimal(value: object) -> Decimal:
    return Decimal(str(value))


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


@pytest.fixture(scope="module")
def workflow_customer() -> SignedIn:
    user = sign_in(seed_email("customer", CUSTOMER_NUMBER))
    _require_active(user, "customer")
    return user


@pytest.fixture(scope="module")
def workflow_carrier() -> SignedIn:
    user = sign_in(seed_email("carrier", CARRIER_NUMBER))
    _require_active(user, "carrier")
    profile = select_eq(user, "profiles", "license_verified_at", id=user.user_id)
    assert profile and profile[0]["license_verified_at"], f"{user.email} is not verified"
    return user


@pytest.fixture(scope="module")
def second_carrier() -> SignedIn:
    user = sign_in(seed_email("carrier", SECOND_CARRIER_NUMBER))
    _require_active(user, "carrier")
    profile = select_eq(user, "profiles", "license_verified_at", id=user.user_id)
    assert profile and profile[0]["license_verified_at"], f"{user.email} is not verified"
    return user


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
    # The insert is allowed, but returning the new row in that same call is
    # rejected: the read policy cannot see the row yet. Read it back afterwards.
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
    data = customer.client.rpc("request_totals", {"p_request": request_id}).execute().data
    if isinstance(data, list):
        assert len(data) == 1
        data = data[0]
    assert isinstance(data, dict)
    return _decimal(data["total_weight_kg"]), _decimal(data["total_volume_m3"])


def _history(customer: SignedIn, request_id: str) -> list[str]:
    data = (
        customer.client.table("status_history")
        .select("id, status")
        .eq("request_id", request_id)
        .order("id")
        .execute()
        .data
        or []
    )
    return [str(row["status"]) for row in data]


def _accept(customer: SignedIn, offer_id: str) -> None:
    customer.client.rpc("accept_offer", {"p_offer": offer_id}).execute()


def _advance(carrier: SignedIn, request_id: str, expected: str) -> str:
    data = (
        carrier.client.rpc(
            "advance_shipment_status",
            {"p_request": request_id, "p_expected": expected},
        )
        .execute()
        .data
    )
    if isinstance(data, dict) and len(data) == 1:
        return str(next(iter(data.values())))
    return str(data)


def _delete_trip(carrier: SignedIn, trip_id: str) -> None:
    """Remove a trip whose offers were never the accepted offer."""
    carrier.client.table("trips").delete().eq("id", trip_id).execute()


def test_IT_31_offer_moves_request_to_offered(
    workflow_customer: SignedIn,
    workflow_carrier: SignedIn,
) -> None:
    """IT-31: a customer creates a request, a verified carrier offers on a matching trip, and the request becomes offered."""
    departure = _departure()
    trip_id = _create_trip(workflow_carrier, departure)
    try:
        request_id = _create_request(workflow_customer, departure, "IT-31")
        assert _status(workflow_customer, request_id) == "open"
        offer_id = _send_offer(workflow_carrier, request_id, trip_id, 300)
        assert _status(workflow_customer, request_id) == "offered"
        offers = select_eq(
            workflow_customer,
            "offers",
            "id, carrier_id, trip_id, status",
            id=offer_id,
        )
        assert len(offers) == 1
        assert offers[0]["carrier_id"] == workflow_carrier.user_id
        assert offers[0]["trip_id"] == trip_id
        assert offers[0]["status"] == "pending"
    finally:
        _delete_trip(workflow_carrier, trip_id)


def test_IT_32_accept_confirms_and_reduces_capacity(
    workflow_customer: SignedIn,
    workflow_carrier: SignedIn,
    second_carrier: SignedIn,
) -> None:
    """IT-32: accepting an offer confirms the request, rejects other pending offers, and reduces the trip capacity."""
    departure = _departure()
    trip_id = _create_trip(workflow_carrier, departure)
    other_trip_id = _create_trip(second_carrier, departure)
    try:
        request_id = _create_request(workflow_customer, departure, "IT-32")
        offer_id = _send_offer(workflow_carrier, request_id, trip_id, 300)
        other_offer_id = _send_offer(second_carrier, request_id, other_trip_id, 450)
        weight, volume = _totals(workflow_customer, request_id)
        assert weight > 0 and volume > 0
        before = _capacity(workflow_carrier, trip_id)
        other_before = _capacity(second_carrier, other_trip_id)
        _accept(workflow_customer, offer_id)
        assert _status(workflow_customer, request_id) == "confirmed"
        accepted = select_eq(workflow_customer, "offers", "id, status", id=offer_id)
        rejected = select_eq(workflow_customer, "offers", "id, status", id=other_offer_id)
        assert accepted and accepted[0]["status"] == "accepted"
        assert rejected and rejected[0]["status"] == "rejected"
        after = _capacity(workflow_carrier, trip_id)
        assert after == (before[0] - weight, before[1] - volume)
        assert _capacity(second_carrier, other_trip_id) == other_before
    finally:
        _delete_trip(second_carrier, other_trip_id)


def test_IT_33_document_and_status_advance_to_delivered(
    workflow_customer: SignedIn,
    workflow_carrier: SignedIn,
) -> None:
    """IT-33: the carrier sets the transport document, advances confirmed to delivered with the expected status, and status history records each step."""
    departure = _departure()
    trip_id = _create_trip(workflow_carrier, departure)
    request_id = _create_request(workflow_customer, departure, "IT-33")
    offer_id = _send_offer(workflow_carrier, request_id, trip_id, 300)
    _accept(workflow_customer, offer_id)
    assert _status(workflow_customer, request_id) == "confirmed"
    workflow_carrier.client.rpc(
        "set_transport_document",
        {"p_request": request_id, "p_number": "ETD-IT-33"},
    ).execute()
    document = select_eq(
        workflow_customer,
        "shipment_requests",
        "id, transport_document_no",
        id=request_id,
    )
    assert document and document[0]["transport_document_no"] == "ETD-IT-33"
    assert _advance(workflow_carrier, request_id, "confirmed") == "picked_up"
    assert _advance(workflow_carrier, request_id, "picked_up") == "in_transit"
    assert _advance(workflow_carrier, request_id, "in_transit") == "delivered"
    assert _status(workflow_customer, request_id) == "delivered"
    assert _history(workflow_customer, request_id) == [
        "open",
        "offered",
        "confirmed",
        "picked_up",
        "in_transit",
        "delivered",
    ]


def test_IT_34_outdated_expected_status_is_rejected(
    workflow_customer: SignedIn,
    workflow_carrier: SignedIn,
) -> None:
    """IT-34: advancing with an outdated expected status is rejected and the status does not change."""
    departure = _departure()
    trip_id = _create_trip(workflow_carrier, departure)
    request_id = _create_request(workflow_customer, departure, "IT-34")
    offer_id = _send_offer(workflow_carrier, request_id, trip_id, 300)
    _accept(workflow_customer, offer_id)
    assert _advance(workflow_carrier, request_id, "confirmed") == "picked_up"
    before = _history(workflow_customer, request_id)
    try:
        workflow_carrier.client.rpc(
            "advance_shipment_status",
            {"p_request": request_id, "p_expected": "confirmed"},
        ).execute()
    except APIError as exc:
        assert "status already updated" in _api_text(exc)
    else:
        raise AssertionError("outdated expected status was accepted")
    assert _status(workflow_customer, request_id) == "picked_up"
    assert _history(workflow_customer, request_id) == before


def test_IT_35_cancel_confirmed_before_pickup_returns_capacity(
    workflow_customer: SignedIn,
    workflow_carrier: SignedIn,
) -> None:
    """IT-35: cancelling a confirmed request more than 24 hours before pickup cancels it, returns capacity, and is not late."""
    departure = _departure()
    trip_id = _create_trip(workflow_carrier, departure)
    request_id = _create_request(workflow_customer, departure, "IT-35")
    offer_id = _send_offer(workflow_carrier, request_id, trip_id, 300)
    weight, volume = _totals(workflow_customer, request_id)
    before = _capacity(workflow_carrier, trip_id)
    _accept(workflow_customer, offer_id)
    assert _capacity(workflow_carrier, trip_id) == (before[0] - weight, before[1] - volume)
    workflow_customer.client.rpc(
        "cancel_request",
        {"p_request": request_id, "p_reason": "IT-35 customer cancelled before pickup"},
    ).execute()
    row = select_eq(
        workflow_customer,
        "shipment_requests",
        "id, status, late_cancellation",
        id=request_id,
    )
    assert len(row) == 1
    assert row[0]["status"] == "cancelled"
    assert row[0]["late_cancellation"] is False
    assert _capacity(workflow_carrier, trip_id) == before


def test_IT_36_cannot_cancel_after_pickup(
    workflow_customer: SignedIn,
    workflow_carrier: SignedIn,
) -> None:
    """IT-36: a request cannot be cancelled after pickup."""
    departure = _departure()
    trip_id = _create_trip(workflow_carrier, departure)
    request_id = _create_request(workflow_customer, departure, "IT-36")
    offer_id = _send_offer(workflow_carrier, request_id, trip_id, 300)
    _accept(workflow_customer, offer_id)
    assert _advance(workflow_carrier, request_id, "confirmed") == "picked_up"
    try:
        workflow_customer.client.rpc(
            "cancel_request",
            {"p_request": request_id, "p_reason": "IT-36 should be rejected"},
        ).execute()
    except APIError as exc:
        assert "already been picked up" in _api_text(exc)
    else:
        raise AssertionError("a picked-up request was cancelled")
    assert _status(workflow_customer, request_id) == "picked_up"


def test_IT_37_reopen_offered_request(
    workflow_customer: SignedIn,
    workflow_carrier: SignedIn,
) -> None:
    """IT-37: reopening an offered request rejects pending offers and returns the status to open."""
    departure = _departure()
    trip_id = _create_trip(workflow_carrier, departure)
    try:
        request_id = _create_request(workflow_customer, departure, "IT-37")
        offer_id = _send_offer(workflow_carrier, request_id, trip_id, 300)
        assert _status(workflow_customer, request_id) == "offered"
        workflow_customer.client.rpc("reopen_request", {"p_request": request_id}).execute()
        assert _status(workflow_customer, request_id) == "open"
        offers = select_eq(workflow_customer, "offers", "id, status", id=offer_id)
        assert len(offers) == 1
        assert offers[0]["status"] == "rejected"
    finally:
        _delete_trip(workflow_carrier, trip_id)


def test_IT_38_insert_select_returns_new_request(workflow_customer: SignedIn) -> None:
    """IT-38: inserting a request with select("id, ref_no") in the same call returns the new id and ref_no."""
    departure = _departure()
    label = "IT-38"
    result = (
        workflow_customer.client.table("shipment_requests")
        .insert(
            {
                "customer_id": workflow_customer.user_id,
                "pickup_address": f"{label} {uuid4().hex} pickup, {ORIGIN}",
                "pickup_city": ORIGIN,
                "destination_address": f"{label} delivery, {DESTINATION}",
                "destination_city": DESTINATION,
                "preferred_pickup_date": departure.isoformat(),
            }
        )
        .select("id, ref_no")
        .execute()
    )
    rows = result.data or []
    assert len(rows) == 1
    request_id = rows[0]["id"]
    ref_no = rows[0]["ref_no"]
    assert isinstance(request_id, str) and request_id.strip()
    assert isinstance(ref_no, int) and ref_no > 0
