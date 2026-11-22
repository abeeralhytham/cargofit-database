"""IT: row level security against the seeded dev project.

Customers 01 and 20, and carriers 01–03, come from seed/seed.py.
Carriers 01–25 are verified. The offered scenario is carrier 01, and the
confirmed scenario is carrier 03.
"""

from __future__ import annotations

from postgrest.exceptions import APIError
from supabase import Client

from support import SignedIn, select_eq, select_in

OPEN_STATUSES = {"open", "offered"}
ACCEPTED_SHIPMENT_STATUSES = {"confirmed", "picked_up", "in_transit", "delivered"}


def _ids(rows: list[dict], column: str = "id") -> list[str]:
    return [str(row[column]) for row in rows]


def _matching_request_ids(carrier: SignedIn) -> list[str]:
    """Open and offered requests compatible_requests returns for this carrier's trip."""
    trips = select_eq(carrier, "trips", "id, carrier_id, status", status="active")
    assert trips, f"{carrier.email} has no active trip"
    assert all(row["carrier_id"] == carrier.user_id for row in trips)
    result = carrier.client.rpc(
        "compatible_requests",
        {"p_trip": trips[0]["id"]},
    ).execute()
    return _ids(list(result.data or []), "request_id")


def test_IT_01_customer_reads_own_requests(customer_one: SignedIn) -> None:
    """IT-01: a customer can read their own shipment requests."""
    rows = select_eq(customer_one, "shipment_requests", "id, customer_id, status")
    assert rows, "customer01 should have seeded shipment requests"
    assert all(row["customer_id"] == customer_one.user_id for row in rows)


def test_IT_02_customer_cannot_read_another_customers_requests(
    customer_one: SignedIn,
    customer_other: SignedIn,
) -> None:
    """IT-02: a customer cannot read another customer's shipment requests."""
    other_ids = _ids(select_eq(customer_other, "shipment_requests", "id, customer_id"))
    assert other_ids, "customer20 should have seeded shipment requests"
    leaked = select_in(customer_one, "shipment_requests", "id, customer_id", "id", other_ids)
    assert leaked == []


def test_IT_03_customer_reads_own_packages(customer_one: SignedIn) -> None:
    """IT-03: a customer can read packages on their own requests."""
    request_ids = _ids(select_eq(customer_one, "shipment_requests", "id"))
    assert request_ids
    packages = select_in(customer_one, "packages", "id, request_id", "request_id", request_ids)
    assert packages, "customer01's requests should have packages"
    assert set(_ids(packages, "request_id")) <= set(request_ids)


def test_IT_04_customer_cannot_read_another_customers_packages(
    customer_one: SignedIn,
    customer_other: SignedIn,
) -> None:
    """IT-04: a customer cannot read another customer's packages."""
    other_request_ids = _ids(select_eq(customer_other, "shipment_requests", "id"))
    assert other_request_ids
    own_packages = select_in(
        customer_other, "packages", "id, request_id", "request_id", other_request_ids
    )
    assert own_packages, "customer20's requests should have packages"
    leaked = select_in(
        customer_one, "packages", "id, request_id", "request_id", other_request_ids
    )
    assert leaked == []


def test_IT_05_customer_reads_own_status_history(customer_one: SignedIn) -> None:
    """IT-05: a customer can read status history for their own requests."""
    request_ids = _ids(select_eq(customer_one, "shipment_requests", "id"))
    assert request_ids
    history = select_in(
        customer_one, "status_history", "id, request_id, status", "request_id", request_ids
    )
    assert history, "customer01's requests should have status history"
    assert set(_ids(history, "request_id")) <= set(request_ids)


def test_IT_06_customer_cannot_read_another_customers_status_history(
    customer_one: SignedIn,
    customer_other: SignedIn,
) -> None:
    """IT-06: a customer cannot read another customer's status history."""
    other_request_ids = _ids(select_eq(customer_other, "shipment_requests", "id"))
    assert other_request_ids
    own_history = select_in(
        customer_other,
        "status_history",
        "id, request_id",
        "request_id",
        other_request_ids,
    )
    assert own_history, "customer20's requests should have status history"
    leaked = select_in(
        customer_one,
        "status_history",
        "id, request_id",
        "request_id",
        other_request_ids,
    )
    assert leaked == []


def test_IT_07_carrier_reads_own_trips(carrier_one: SignedIn) -> None:
    """IT-07: a carrier can read their own trips."""
    rows = select_eq(carrier_one, "trips", "id, carrier_id, status")
    assert rows, "carrier01 should have a seeded trip"
    assert all(row["carrier_id"] == carrier_one.user_id for row in rows)


def test_IT_08_carrier_cannot_read_another_carriers_trips(
    carrier_one: SignedIn,
    carrier_other: SignedIn,
) -> None:
    """IT-08: a carrier cannot read another carrier's trips."""
    other_ids = _ids(select_eq(carrier_other, "trips", "id, carrier_id"))
    assert other_ids, "carrier02 should have a seeded trip"
    leaked = select_in(carrier_one, "trips", "id, carrier_id", "id", other_ids)
    assert leaked == []


def test_IT_09_carrier_reads_own_vehicles(carrier_one: SignedIn) -> None:
    """IT-09: a carrier can read their own vehicles."""
    rows = select_eq(carrier_one, "vehicles", "id, carrier_id, plate_number")
    assert rows, "carrier01 should have a seeded vehicle"
    assert all(row["carrier_id"] == carrier_one.user_id for row in rows)


def test_IT_10_carrier_cannot_read_another_carriers_vehicles(
    carrier_one: SignedIn,
    carrier_other: SignedIn,
) -> None:
    """IT-10: a carrier cannot read another carrier's vehicles."""
    other_ids = _ids(select_eq(carrier_other, "vehicles", "id, carrier_id"))
    assert other_ids, "carrier02 should have a seeded vehicle"
    leaked = select_in(carrier_one, "vehicles", "id, carrier_id", "id", other_ids)
    assert leaked == []


def test_IT_11_carrier_reads_own_offers(carrier_one: SignedIn) -> None:
    """IT-11: a carrier can read their own offers."""
    rows = select_eq(carrier_one, "offers", "id, carrier_id, status")
    assert rows, "carrier01 should have the seeded offered-scenario offer"
    assert all(row["carrier_id"] == carrier_one.user_id for row in rows)


def test_IT_12_carrier_cannot_read_another_carriers_offers(
    carrier_one: SignedIn,
    carrier_other: SignedIn,
) -> None:
    """IT-12: a carrier cannot read another carrier's offers."""
    other_ids = _ids(select_eq(carrier_other, "offers", "id, carrier_id"))
    assert other_ids, "carrier02 should have the seeded offered-scenario offer"
    leaked = select_in(carrier_one, "offers", "id, carrier_id", "id", other_ids)
    assert leaked == []


def test_IT_13_carrier_reads_matching_open_requests(carrier_one: SignedIn) -> None:
    """IT-13: a carrier can read open and offered requests that match their trip."""
    request_ids = _matching_request_ids(carrier_one)
    assert request_ids, "carrier01's trip should match at least one open or offered request"
    visible = select_in(
        carrier_one,
        "shipment_requests",
        "id, status, customer_id",
        "id",
        request_ids,
    )
    assert set(_ids(visible)) == set(request_ids)
    assert all(row["status"] in OPEN_STATUSES for row in visible)


def test_IT_14_carrier_cannot_read_customer_contact_before_accept(
    carrier_one: SignedIn,
) -> None:
    """IT-14: a carrier cannot read the customer's name or phone on a matching open or offered request."""
    request_ids = _matching_request_ids(carrier_one)
    assert request_ids
    rows = select_in(
        carrier_one,
        "shipment_requests",
        "id, customer_id, status",
        "id",
        request_ids[:1],
    )
    assert len(rows) == 1
    assert rows[0]["status"] in OPEN_STATUSES
    customer_id = str(rows[0]["customer_id"])
    assert customer_id != carrier_one.user_id
    allowed = carrier_one.client.rpc("can_view_profile", {"p_profile": customer_id}).execute()
    assert allowed.data is False
    profile = select_eq(
        carrier_one,
        "profiles",
        "id, full_name, phone",
        id=customer_id,
    )
    assert profile == []


def test_IT_15_carrier_can_read_customer_contact_after_accept(
    carrier_accepted: SignedIn,
) -> None:
    """IT-15: a carrier can read the customer's name and phone once their offer is accepted."""
    offers = select_eq(
        carrier_accepted,
        "offers",
        "id, request_id, carrier_id, status",
        status="accepted",
    )
    assert offers, "carrier03 should have the accepted offer from the confirmed scenario"
    assert all(row["carrier_id"] == carrier_accepted.user_id for row in offers)
    request = select_eq(
        carrier_accepted,
        "shipment_requests",
        "id, customer_id, status",
        id=str(offers[0]["request_id"]),
    )
    assert len(request) == 1
    assert request[0]["status"] in ACCEPTED_SHIPMENT_STATUSES
    customer_id = str(request[0]["customer_id"])
    assert customer_id != carrier_accepted.user_id
    allowed = carrier_accepted.client.rpc(
        "can_view_profile",
        {"p_profile": customer_id},
    ).execute()
    assert allowed.data is True
    profile = select_eq(
        carrier_accepted,
        "profiles",
        "id, full_name, phone",
        id=customer_id,
    )
    assert len(profile) == 1
    assert str(profile[0]["full_name"]).strip()
    assert str(profile[0]["phone"]).strip()


def _assert_signed_out_cannot_read(anon_client: Client, table: str) -> None:
    try:
        result = anon_client.table(table).select("id").limit(1).execute()
    except APIError as exc:
        message = (exc.message or "").lower()
        assert exc.code in {"42501", "PGRST301", "PGRST302"} or "permission denied" in message
        return
    assert not result.data, f"signed-out client read {table}"


def test_IT_16_signed_out_cannot_read_profiles(anon_client: Client) -> None:
    """IT-16: a signed-out client cannot read profiles."""
    _assert_signed_out_cannot_read(anon_client, "profiles")


def test_IT_17_signed_out_cannot_read_requests(anon_client: Client) -> None:
    """IT-17: a signed-out client cannot read shipment requests."""
    _assert_signed_out_cannot_read(anon_client, "shipment_requests")


def test_IT_18_signed_out_cannot_read_trips(anon_client: Client) -> None:
    """IT-18: a signed-out client cannot read trips."""
    _assert_signed_out_cannot_read(anon_client, "trips")


def test_IT_19_signed_out_cannot_read_offers(anon_client: Client) -> None:
    """IT-19: a signed-out client cannot read offers."""
    _assert_signed_out_cannot_read(anon_client, "offers")
