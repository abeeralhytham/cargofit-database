"""Load simulated CARGOFIT data into a development Supabase project.

The CSVs in seed/data are simulated (see seed/data/README.md). They do not
match the tables one-to-one, so this script reshapes them.

Users
    Profiles reference auth.users. The script creates test users with the
    Auth Admin API and puts full_name, phone, and role in user_metadata.
    A carrier also gets license_number (TGA-TEST-0001 upward). The
    handle_new_user trigger inserts the profiles row. Carriers 01–25 are
    then marked verified with a service-role update; license_verified_by
    stays null. Carriers 26–30 stay unverified. At the end, customer 12
    and carrier 11 are set to account_status suspended. Neither is used by
    a demo-match request or a workflow scenario. Customer 12 still has the
    ordinary round-robin shipments. Carrier 11 stays verified and still has
    a vehicle and trip; that trip is not a demo-match trip. The script does
    not write to the auth tables itself.

Carriers (first 30 CSV rows)
    One vehicle and one active trip per carrier. The plate is TST-0001
    upward. Cargo length, width, and height are chosen so the box volume
    equals capacity_volume_m3. max_payload_kg is capacity_weight_kg.

Shipments (first 100 CSV rows)
    One open shipment_request per row, assigned round-robin to the 20
    customers. For a shipment of one parcel, one packages row is written.
    For two or more parcels, two rows are written: the largest parcel
    itself, then the remaining parcels combined with quantity. The
    on_request_created trigger writes the open history row; this script
    does not insert status_history for those rows. After the normal seed,
    the workflow-scenarios step moves selected demo-match requests through
    the real offer and status functions (see seed_workflow_scenarios).

Dates
    CSV dates are shifted by the same number of days so the earliest one
    lands on tomorrow. Gaps between departure and arrival, and between
    pickup dates, stay the same. If those dates are already in the future,
    they are left where they are.

Safety
    The script exits unless SEED_TARGET=dev. It uses the service-role key,
    which bypasses row level security; triggers still run. Without --reset
    it stops when any @cargofit.test user already exists. With --reset it
    deletes only those users, after removing their rows in an order the
    foreign keys allow.

A row that would break a CHECK constraint or a trigger is skipped and
logged. A carrier or shipment whose city is not in public.cities is
skipped and logged. The run ends with a count of what was inserted and
what was skipped.

Demo matches
    The first 10 trips each get one extra open request, assigned to
    customers 01–10. Pickup and destination match the trip, except trips
    1–3, which use the nearest other city within 100 km of the origin when
    one exists. preferred_pickup_date is the day before departure. The
    first trip that starts in Jeddah gets one further request with pickup
    Makkah, for customer 11. These requests belong to seed customers, so
    --reset deletes them with the other seed requests.

Workflow scenarios
    After a normal seed (and after --reset), when SEED_TARGET=dev, selected
    demo-match requests are moved through the real app functions. The
    service-role client only finds the rows. Each insert and RPC uses a
    separate anon-key client signed in as that test user. --scenarios-only
    runs just that step on an already seeded database, then suspends the
    same two accounts. --reset still removes the offers and status changes
    with the rest of the seed data, then loads and suspends again.
"""

from __future__ import annotations

import argparse
import csv
import math
import os
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from supabase import create_client

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "seed" / "data"

CUSTOMER_COUNT = 20
CARRIER_COUNT = 30
SHIPMENT_COUNT = 100
VERIFIED_CARRIER_COUNT = 25
DEMO_TRIP_COUNT = 10
NEARBY_DEMO_TRIPS = 3
# Same kilometre value as public.default_match_radius_km().
NEARBY_RADIUS_KM = 100.0
JEDDAH_EXAMPLE_CUSTOMER = 11
# Outside demo matches (customers 01–11, trips 01–10, and the Jeddah trip
# CAR-014) and outside WORKFLOW_SCENARIOS (carriers 01–10). Carrier 11 is
# inside the verified range.
SUSPENDED_CUSTOMER_NUMBER = 12
SUSPENDED_CARRIER_NUMBER = 11
SEED_DOMAIN = "@cargofit.test"
DEMO_DESCRIPTION = "Simulated parcel (demo match)"
# Asia/Riyadh is UTC+3 year-round (no DST). Avoid ZoneInfo so Windows
# works without the tzdata package.
RIYADH = timezone(timedelta(hours=3))
CANCEL_REASON = "Customer no longer needs this shipment."

# Box in centimetres. The product divided by 1_000_000 is the CSV capacity.
VEHICLE_CARGO_CM: dict[str, tuple[Decimal, Decimal, Decimal]] = {
    "small_van": (Decimal("250.0"), Decimal("140.0"), Decimal("100.0")),  # 3.5 m3
    "light_truck": (Decimal("500.0"), Decimal("200.0"), Decimal("150.0")),  # 15 m3
    "medium_truck": (Decimal("700.0"), Decimal("250.0"), Decimal("200.0")),  # 35 m3
    "semi_trailer": (Decimal("1600.0"), Decimal("250.0"), Decimal("200.0")),  # 80 m3
}

TENTH = Decimal("0.1")
THOUSANDTH = Decimal("0.001")


@dataclass(frozen=True)
class PackageSpec:
    """One packages row. quantity identical parcels are stored as one row."""

    description: str
    length_cm: Decimal
    width_cm: Decimal
    height_cm: Decimal
    weight_kg: Decimal
    quantity: int

    def volume_m3(self) -> Decimal:
        cubic_cm = self.length_cm * self.width_cm * self.height_cm * self.quantity
        return cubic_cm / Decimal(1_000_000)


@dataclass
class SeededTrip:
    """One carrier trip that was inserted, used to build demo-match requests."""

    number: int
    label: str
    origin: str
    destination: str
    departure: date
    available_weight_kg: Decimal
    available_volume_m3: Decimal
    cargo: tuple[Decimal, Decimal, Decimal]


@dataclass
class Summary:
    customers: int = 0
    carriers: int = 0
    vehicles: int = 0
    trips: int = 0
    requests: int = 0
    packages: int = 0
    demo_matches: int = 0
    jeddah_example: str = ""
    skipped: list[str] = field(default_factory=list)
    max_volume_deviation: Decimal = Decimal(0)
    max_weight_deviation: Decimal = Decimal(0)
    max_volume_rounded_deviation: Decimal = Decimal(0)
    max_volume_row: str = ""
    max_weight_row: str = ""


def tenth(value: Decimal) -> Decimal:
    """Round half up to 0.1, which is how numeric(7,1) and numeric(8,1) store values."""
    return value.quantize(TENTH, rounding=ROUND_HALF_UP)


def at_least_tenth(value: Decimal) -> Decimal:
    """A stored weight is at least 0.1 kg so the weight_kg > 0 check passes."""
    rounded = tenth(value)
    if rounded < TENTH:
        return TENTH
    return rounded


def scale_box(
    volume_each_m3: Decimal,
    length: Decimal,
    width: Decimal,
    height: Decimal,
) -> tuple[Decimal, Decimal, Decimal]:
    """Shrink the largest parcel so one copy is about volume_each_m3.

    Each side is scaled by the cube root of (target volume / box volume),
    then rounded to 0.1 cm. The result stays inside the largest parcel.
    When the target is at least as big as the box, the box itself is used.
    """
    box_cm3 = length * width * height
    target_cm3 = volume_each_m3 * Decimal(1_000_000)
    if target_cm3 >= box_cm3:
        return (tenth(length), tenth(width), tenth(height))

    scale = (float(target_cm3) / float(box_cm3)) ** (1.0 / 3.0)
    scaled: list[Decimal] = []
    for side in (length, width, height):
        raw = tenth(side * Decimal(str(scale)))
        if raw < TENTH:
            raw = TENTH
        if raw > side:
            raw = tenth(side)
        scaled.append(raw)
    return (scaled[0], scaled[1], scaled[2])


def _description(fragile: bool, largest: bool) -> str:
    if largest and fragile:
        return "Simulated parcel (largest, fragile)"
    if largest:
        return "Simulated parcel (largest)"
    if fragile:
        return "Simulated parcel (fragile)"
    return "Simulated parcel"


def _single_row(
    description: str,
    count: int,
    total_volume: Decimal,
    total_weight: Decimal,
    length: Decimal,
    width: Decimal,
    height: Decimal,
) -> PackageSpec:
    """Every parcel shares one size. Identical parcels use quantity."""
    dimensions = scale_box(total_volume / Decimal(count), length, width, height)
    weight = at_least_tenth(total_weight / Decimal(count))
    return PackageSpec(description, *dimensions, weight, count)


def _two_rows(
    fragile: bool,
    count: int,
    total_volume: Decimal,
    total_weight: Decimal,
    length: Decimal,
    width: Decimal,
    height: Decimal,
) -> list[PackageSpec] | None:
    """Largest parcel as its own row, plus one row for the rest.

    Returns None when the remainder would have no volume or no weight.
    The caller then uses the single-row method instead.
    """
    box_m3 = length * width * height / Decimal(1_000_000)
    density = total_weight / total_volume
    largest_weight = at_least_tenth(box_m3 * density)
    remaining_volume = total_volume - box_m3
    remaining_weight = total_weight - largest_weight
    if remaining_volume <= 0 or remaining_weight <= 0:
        return None

    rest_count = count - 1
    dimensions = scale_box(remaining_volume / Decimal(rest_count), length, width, height)
    rest_weight = at_least_tenth(remaining_weight / Decimal(rest_count))
    largest = PackageSpec(
        _description(fragile, largest=True),
        tenth(length),
        tenth(width),
        tenth(height),
        largest_weight,
        1,
    )
    rest = PackageSpec(_description(fragile, largest=False), *dimensions, rest_weight, rest_count)
    return [largest, rest]


def build_packages(row: dict[str, str]) -> list[PackageSpec]:
    """Turn one shipments CSV row into one or two packages rows.

    num_parcels = 1 uses a single row sized from the shipment totals.
    num_parcels >= 2 uses the largest parcel exactly (quantity 1) and puts
    the remaining parcels in a second row. The fallback is the single row.
    """
    count = int(row["num_parcels"])
    total_volume = Decimal(row["total_volume_m3"])
    total_weight = Decimal(row["total_weight_kg"])
    length = Decimal(row["largest_parcel_L_cm"])
    width = Decimal(row["largest_parcel_W_cm"])
    height = Decimal(row["largest_parcel_H_cm"])
    if count < 1:
        raise ValueError("num_parcels must be at least 1")
    if min(length, width, height) <= 0:
        raise ValueError("largest parcel dimensions must be positive")
    if total_volume <= 0 or total_weight <= 0:
        raise ValueError("total volume and weight must be positive")

    fragile = row.get("fragile", "0") == "1"
    if count == 1:
        specs = [_single_row(_description(fragile, False), count, total_volume, total_weight, length, width, height)]
    else:
        specs = _two_rows(fragile, count, total_volume, total_weight, length, width, height)
        if specs is None:
            specs = [_single_row(_description(fragile, False), count, total_volume, total_weight, length, width, height)]

    for spec in specs:
        if spec.quantity < 1:
            raise ValueError("quantity must be at least 1")
        if min(spec.length_cm, spec.width_cm, spec.height_cm, spec.weight_kg) <= 0:
            raise ValueError("package size and weight must be positive")
        if spec.length_cm > length or spec.width_cm > width or spec.height_cm > height:
            raise ValueError("a package exceeds the largest parcel")
    return specs


def package_deviation(row: dict[str, str], specs: list[PackageSpec]) -> tuple[Decimal, Decimal, Decimal]:
    """Return (volume error m3, weight error kg, volume error after round-to-3-decimals)."""
    stored_volume = sum((spec.volume_m3() for spec in specs), Decimal(0))
    stored_weight = sum((spec.weight_kg * spec.quantity for spec in specs), Decimal(0))
    csv_volume = Decimal(row["total_volume_m3"])
    csv_weight = Decimal(row["total_weight_kg"])
    rounded_volume = stored_volume.quantize(THOUSANDTH, rounding=ROUND_HALF_UP)
    return (
        abs(stored_volume - csv_volume),
        abs(stored_weight - csv_weight),
        abs(rounded_volume - csv_volume),
    )


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def compute_shift(carrier_rows: list[dict[str, str]], shipment_rows: list[dict[str, str]]) -> timedelta:
    """Move every stored date by the same amount, onto tomorrow or later."""
    dates = [date.fromisoformat(row["departure_date"]) for row in carrier_rows]
    dates += [date.fromisoformat(row["arrival_date"]) for row in carrier_rows]
    dates += [date.fromisoformat(row["pickup_earliest"]) for row in shipment_rows]
    earliest = min(dates)
    delta = (date.today() + timedelta(days=1)) - earliest
    if delta < timedelta(0):
        return timedelta(0)
    return delta


def require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        print(f"Missing {name}. Copy .env.example to .env and fill it in.", file=sys.stderr)
        raise SystemExit(1)
    return value


def assert_dev_target() -> None:
    target = os.environ.get("SEED_TARGET", "").strip()
    if target != "dev":
        print(
            "Refusing to run: set SEED_TARGET=dev. This script is for the development project only.",
            file=sys.stderr,
        )
        raise SystemExit(1)


def make_client() -> Any:
    url = require_env("SUPABASE_URL")
    key = require_env("SUPABASE_SERVICE_ROLE_KEY")
    # The service-role key bypasses RLS. Do not use it in a frontend.
    return create_client(url, key)


def check_connection(client: Any) -> None:
    """Fail before creating users if the URL or key cannot read the project."""
    client.table("profiles").select("id").limit(1).execute()


def chunked(values: list[str], size: int = 100) -> list[list[str]]:
    return [values[start : start + size] for start in range(0, len(values), size)]


def select_where_in(client: Any, table: str, columns: str, column: str, ids: list[str]) -> list[dict[str, Any]]:
    """Read matching rows, one page at a time. The API caps a response at 1000 rows."""
    found: list[dict[str, Any]] = []
    for group in chunked(ids):
        start = 0
        while True:
            result = (
                client.table(table)
                .select(columns)
                .in_(column, group)
                .range(start, start + 999)
                .execute()
            )
            batch = result.data or []
            found.extend(batch)
            if len(batch) < 1000:
                break
            start += 1000
    return found


def update_null_where_in(client: Any, table: str, column: str, ids: list[str]) -> None:
    for group in chunked(ids):
        client.table(table).update({column: None}).in_(column, group).execute()


def delete_where_in(client: Any, table: str, column: str, ids: list[str]) -> None:
    for group in chunked(ids):
        client.table(table).delete().in_(column, group).execute()


def users_from_list_result(batch: Any) -> list[Any]:
    """list_users has returned either a list or an object with a users attribute."""
    if isinstance(batch, list):
        return batch
    users = getattr(batch, "users", None)
    if users is None and isinstance(batch, dict):
        users = batch.get("users", [])
    return list(users or [])


def list_all_users(client: Any) -> list[Any]:
    found: list[Any] = []
    page = 1
    per_page = 200
    while True:
        batch = client.auth.admin.list_users(page=page, per_page=per_page)
        chunk = users_from_list_result(batch)
        if not chunk:
            break
        found.extend(chunk)
        if len(chunk) < per_page:
            break
        page += 1
    return found


def user_email(user: Any) -> str:
    email = getattr(user, "email", None)
    if email is None and isinstance(user, dict):
        email = user.get("email")
    return email or ""


def user_id(user: Any) -> str:
    value = getattr(user, "id", None)
    if value is None and isinstance(user, dict):
        value = user["id"]
    return str(value)


def is_seed_email(email: str) -> bool:
    return email.lower().endswith(SEED_DOMAIN)


def reset_seed_data(client: Any, users: list[Any]) -> None:
    """Delete @cargofit.test users after clearing the foreign keys that block a cascade.

    accepted_offer_id has no ON DELETE action, so an accepted offer cannot be
    removed while a request still points at it. trips.vehicle_id is
    ON DELETE RESTRICT, so a vehicle cannot be removed while a trip points
    at it. Deleting the auth user cascades to the profile, and that profile
    delete reaches both tables, so the plain cascade can fail. Rows are
    removed in an order those two keys allow. Only seed users are touched.
    Demo-match requests belong to seed customers, so deleting those
    customers removes the requests. Packages and status history cascade.
    """
    seed_users = [user for user in users if is_seed_email(user_email(user))]
    ids = [user_id(user) for user in seed_users]
    if not ids:
        print("No @cargofit.test users to delete.")
        return

    requests = select_where_in(client, "shipment_requests", "id", "customer_id", ids)
    request_ids = [row["id"] for row in requests]
    carrier_offers = select_where_in(client, "offers", "id", "carrier_id", ids)
    request_offers = select_where_in(client, "offers", "id", "request_id", request_ids) if request_ids else []
    offer_ids = list(dict.fromkeys([row["id"] for row in carrier_offers + request_offers]))

    if offer_ids:
        update_null_where_in(client, "shipment_requests", "accepted_offer_id", offer_ids)
    update_null_where_in(client, "shipment_requests", "cancelled_by", ids)
    update_null_where_in(client, "status_history", "changed_by", ids)
    delete_where_in(client, "offers", "id", offer_ids)
    delete_where_in(client, "trips", "carrier_id", ids)
    delete_where_in(client, "vehicles", "carrier_id", ids)
    delete_where_in(client, "shipment_requests", "customer_id", ids)

    for seed_id in ids:
        # Hard-delete so the same email can be created again. The default is a hard delete.
        client.auth.admin.delete_user(seed_id)
    print(f"Deleted {len(ids)} @cargofit.test users.")


def create_seed_user(
    client: Any,
    email: str,
    password: str,
    full_name: str,
    phone: str,
    role: str,
    license_number: str | None = None,
) -> str:
    """Create one auth user. handle_new_user inserts the matching profile."""
    metadata: dict[str, str] = {
        "full_name": full_name,
        "phone": phone,
        "role": role,
    }
    if license_number is not None:
        metadata["license_number"] = license_number
    created = client.auth.admin.create_user(
        {
            "email": email,
            "password": password,
            "email_confirm": True,
            "user_metadata": metadata,
        }
    )
    account = getattr(created, "user", created)
    created_id = str(account.id)
    profile = (
        client.table("profiles")
        .select("id, role, license_number")
        .eq("id", created_id)
        .limit(1)
        .execute()
    )
    rows = profile.data or []
    if not rows:
        raise RuntimeError("handle_new_user did not create a profile")
    if rows[0]["role"] != role:
        raise RuntimeError(f"profile role is {rows[0]['role']}, expected {role}")
    if license_number is not None and rows[0].get("license_number") != license_number:
        raise RuntimeError("handle_new_user did not store license_number")
    return created_id


def mark_license_verified(client: Any, carrier_id: str) -> None:
    """Record verification. The service role has no auth.uid(), so the profile trigger allows it."""
    client.table("profiles").update(
        {"license_verified_at": datetime.now(timezone.utc).isoformat()}
    ).eq("id", carrier_id).execute()


def seed_users(client: Any, password: str, summary: Summary) -> tuple[dict[int, str], dict[int, str]]:
    """Return ({1..20: customer uuid}, {1..30: carrier uuid}). Missing numbers were skipped."""
    customers: dict[int, str] = {}
    carriers: dict[int, str] = {}
    for number in range(1, CUSTOMER_COUNT + 1):
        email = f"customer{number:02d}{SEED_DOMAIN}"
        try:
            customers[number] = create_seed_user(
                client,
                email,
                password,
                f"Test Customer {number:02d}",
                f"051{number:07d}",
                "customer",
            )
            summary.customers += 1
        except Exception as exc:  # a bad row is logged; the rest of the seed continues
            summary.skipped.append(f"{email}: {short_error(exc)}")
    for number in range(1, CARRIER_COUNT + 1):
        email = f"carrier{number:02d}{SEED_DOMAIN}"
        try:
            created_id = create_seed_user(
                client,
                email,
                password,
                f"Test Carrier {number:02d}",
                f"052{number:07d}",
                "carrier",
                license_number=f"TGA-TEST-{number:04d}",
            )
            if number <= VERIFIED_CARRIER_COUNT:
                mark_license_verified(client, created_id)
            carriers[number] = created_id
            summary.carriers += 1
        except Exception as exc:
            summary.skipped.append(f"{email}: {short_error(exc)}")
    return customers, carriers


def cargo_for(vehicle_type: str) -> tuple[Decimal, Decimal, Decimal]:
    try:
        return VEHICLE_CARGO_CM[vehicle_type]
    except KeyError as exc:
        raise ValueError(f"unknown vehicle_type {vehicle_type}") from exc


def trip_problem(
    row: dict[str, str],
    cargo: tuple[Decimal, Decimal, Decimal],
    departure: date,
    arrival: date,
    known_cities: set[str],
) -> str | None:
    """Return a reason to skip this carrier, or None when the row can be inserted."""
    origin = row["route_origin"].strip()
    destination = row["route_destination"].strip()
    if not origin or not destination:
        return "origin or destination is empty"
    if origin.lower() not in known_cities or destination.lower() not in known_cities:
        return "city is not in the cities table"
    if origin == destination:
        return "origin_city equals destination_city"
    if arrival < departure:
        return "arrival_date is before departure_date"
    if departure < date.today():
        return "departure_date is in the past"
    available_weight = Decimal(row["available_weight_kg"])
    available_volume = Decimal(row["available_volume_m3"])
    payload = Decimal(row["capacity_weight_kg"])
    if available_weight < 0 or available_volume < 0:
        return "available capacity is negative"
    if payload <= 0:
        return "capacity_weight_kg must be positive"
    if available_weight > payload:
        return "available weight exceeds the vehicle payload"
    length, width, height = cargo
    cargo_volume = length * width * height / Decimal(1_000_000)
    if available_volume > cargo_volume:
        return "available volume exceeds the vehicle cargo space"
    return None


def seed_carriers(
    client: Any,
    rows: list[dict[str, str]],
    carrier_ids: dict[int, str],
    shift: timedelta,
    known_cities: set[str],
    summary: Summary,
) -> list[SeededTrip]:
    seeded: list[SeededTrip] = []
    for number, row in enumerate(rows, start=1):
        label = row.get("carrier_id") or f"CAR-{number:03d}"
        carrier_id = carrier_ids.get(number)
        if carrier_id is None:
            summary.skipped.append(f"{label}: carrier user was not created")
            continue
        try:
            cargo = cargo_for(row["vehicle_type"].strip())
            departure = date.fromisoformat(row["departure_date"]) + shift
            arrival = date.fromisoformat(row["arrival_date"]) + shift
            reason = trip_problem(row, cargo, departure, arrival, known_cities)
            if reason:
                raise ValueError(reason)
            length, width, height = cargo
            vehicle = insert_row(
                client,
                "vehicles",
                {
                    "carrier_id": carrier_id,
                    "vehicle_type": row["vehicle_type"].strip(),
                    "plate_number": f"TST-{number:04d}",
                    "cargo_length_cm": format(length, "f"),
                    "cargo_width_cm": format(width, "f"),
                    "cargo_height_cm": format(height, "f"),
                    "max_payload_kg": row["capacity_weight_kg"],
                },
            )
            summary.vehicles += 1
            insert_row(
                client,
                "trips",
                {
                    "carrier_id": carrier_id,
                    "vehicle_id": vehicle["id"],
                    "origin_city": row["route_origin"].strip(),
                    "destination_city": row["route_destination"].strip(),
                    "departure_date": departure.isoformat(),
                    "arrival_date": arrival.isoformat(),
                    "available_weight_kg": row["available_weight_kg"],
                    "available_volume_m3": row["available_volume_m3"],
                    "status": "active",
                },
            )
            summary.trips += 1
            seeded.append(
                SeededTrip(
                    number=number,
                    label=label,
                    origin=row["route_origin"].strip(),
                    destination=row["route_destination"].strip(),
                    departure=departure,
                    available_weight_kg=Decimal(row["available_weight_kg"]),
                    available_volume_m3=Decimal(row["available_volume_m3"]),
                    cargo=cargo,
                )
            )
        except Exception as exc:
            summary.skipped.append(f"{label}: {short_error(exc)}")
    return seeded


def seed_shipments(
    client: Any,
    rows: list[dict[str, str]],
    customer_ids: dict[int, str],
    shift: timedelta,
    known_cities: set[str],
    summary: Summary,
) -> None:
    for index, row in enumerate(rows):
        label = row.get("shipment_id") or f"SHP-{index + 1:04d}"
        customer_number = (index % CUSTOMER_COUNT) + 1
        customer_id = customer_ids.get(customer_number)
        if customer_id is None:
            summary.skipped.append(f"{label}: customer {customer_number:02d} was not created")
            continue
        try:
            specs = build_packages(row)
            origin = row["origin"].strip()
            destination = row["destination"].strip()
            pickup_address = f"1 Pickup Road, {origin}"
            destination_address = f"1 Delivery Road, {destination}"
            pickup_date = date.fromisoformat(row["pickup_earliest"]) + shift
            if not origin or not destination:
                raise ValueError("origin or destination is empty")
            if origin.lower() not in known_cities or destination.lower() not in known_cities:
                raise ValueError("city is not in the cities table")
            if pickup_address == destination_address:
                raise ValueError("pickup_address equals destination_address")
            if pickup_date < date.today():
                raise ValueError("preferred pickup date is in the past")

            # status stays at the default 'open'. No offer is inserted.
            request = insert_row(
                client,
                "shipment_requests",
                {
                    "customer_id": customer_id,
                    "pickup_address": pickup_address,
                    "pickup_city": origin,
                    "destination_address": destination_address,
                    "destination_city": destination,
                    "preferred_pickup_date": pickup_date.isoformat(),
                },
            )
            summary.requests += 1
            for spec in specs:
                insert_row(
                    client,
                    "packages",
                    {
                        "request_id": request["id"],
                        "description": spec.description,
                        "length_cm": format(spec.length_cm, "f"),
                        "width_cm": format(spec.width_cm, "f"),
                        "height_cm": format(spec.height_cm, "f"),
                        "weight_kg": format(spec.weight_kg, "f"),
                        "quantity": spec.quantity,
                        "dimension_source": "manual",
                    },
                )
                summary.packages += 1
            volume_error, weight_error, rounded_error = package_deviation(row, specs)
            note_deviation(summary, label, volume_error, weight_error, rounded_error)
        except Exception as exc:
            summary.skipped.append(f"{label}: {short_error(exc)}")


def note_deviation(
    summary: Summary,
    label: str,
    volume_error: Decimal,
    weight_error: Decimal,
    rounded_error: Decimal,
) -> None:
    if volume_error > summary.max_volume_deviation:
        summary.max_volume_deviation = volume_error
        summary.max_volume_row = label
    if weight_error > summary.max_weight_deviation:
        summary.max_weight_deviation = weight_error
        summary.max_weight_row = label
    if rounded_error > summary.max_volume_rounded_deviation:
        summary.max_volume_rounded_deviation = rounded_error


def insert_row(client: Any, table: str, payload: dict[str, Any]) -> dict[str, Any]:
    result = client.table(table).insert(payload).execute()
    if not result.data:
        raise RuntimeError(f"insert into {table} returned no row")
    return result.data[0]


def short_error(exc: Exception) -> str:
    message = str(exc).strip().splitlines()[0] if str(exc).strip() else exc.__class__.__name__
    return message[:300]


def load_cities(client: Any) -> list[dict[str, Any]]:
    result = client.table("cities").select("name_en, lat, lng").order("id").execute()
    return list(result.data or [])


def city_name_set(cities: list[dict[str, Any]]) -> set[str]:
    return {str(row["name_en"]).strip().lower() for row in cities}


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Kilometres between two points. Same 6371 km radius as city_distance_km."""
    radius = 6371.0
    p1, lng1_rad, p2, lng2_rad = (math.radians(value) for value in (lat1, lng1, lat2, lng2))
    dlat = p2 - p1
    dlng = lng2_rad - lng1_rad
    chord = math.sin(dlat / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlng / 2) ** 2
    return radius * 2 * math.asin(min(1.0, math.sqrt(chord)))


def nearest_city_within(
    origin: str,
    destination: str,
    cities: list[dict[str, Any]],
    radius_km: float,
) -> str | None:
    """Nearest other city within radius_km of origin, excluding the destination."""
    origin_row = next(
        (row for row in cities if str(row["name_en"]).strip().lower() == origin.strip().lower()),
        None,
    )
    if origin_row is None:
        return None
    best_name: str | None = None
    best_distance: float | None = None
    origin_lat = float(origin_row["lat"])
    origin_lng = float(origin_row["lng"])
    blocked = {origin.strip().lower(), destination.strip().lower()}
    for row in cities:
        name = str(row["name_en"]).strip()
        if name.lower() in blocked:
            continue
        distance = haversine_km(origin_lat, origin_lng, float(row["lat"]), float(row["lng"]))
        if distance <= radius_km and (best_distance is None or distance < best_distance):
            best_distance = distance
            best_name = name
    return best_name


def box_fits(
    length: Decimal,
    width: Decimal,
    height: Decimal,
    cargo_length: Decimal,
    cargo_width: Decimal,
    cargo_height: Decimal,
) -> bool:
    """Same orientation check as public.package_fits."""
    sides = (length, width, height)
    cargo = (cargo_length, cargo_width, cargo_height)
    return (
        min(sides) <= min(cargo)
        and (sum(sides) - min(sides) - max(sides)) <= (sum(cargo) - min(cargo) - max(cargo))
        and max(sides) <= max(cargo)
    )


def demo_packages_fit(count: int, trip: SeededTrip) -> bool:
    side = Decimal("20.0")
    weight = Decimal("1.0")
    cargo_length, cargo_width, cargo_height = trip.cargo
    if not box_fits(side, side, side, cargo_length, cargo_width, cargo_height):
        return False
    total_weight = weight * Decimal(count)
    total_volume = side * side * side / Decimal(1_000_000) * Decimal(count)
    return total_weight <= trip.available_weight_kg and total_volume <= trip.available_volume_m3


def add_demo_request(
    client: Any,
    trip: SeededTrip,
    pickup_city: str,
    customer_id: str | None,
    summary: Summary,
    label: str,
) -> bool:
    """Insert one open demo request. Returns True when the request and its packages land."""
    if customer_id is None:
        summary.skipped.append(f"{label}: customer was not created")
        return False
    try:
        pickup_address = f"1 Pickup Road, {pickup_city}"
        destination_address = f"1 Delivery Road, {trip.destination}"
        pickup_date = trip.departure - timedelta(days=1)
        if pickup_address == destination_address:
            raise ValueError("pickup_address equals destination_address")
        if pickup_date < date.today():
            raise ValueError("preferred pickup date is in the past")
        count = ((trip.number - 1) % 3) + 1
        if not demo_packages_fit(count, trip):
            raise ValueError("demo packages do not fit the trip")
        request = insert_row(
            client,
            "shipment_requests",
            {
                "customer_id": customer_id,
                "pickup_address": pickup_address,
                "pickup_city": pickup_city,
                "destination_address": destination_address,
                "destination_city": trip.destination,
                "preferred_pickup_date": pickup_date.isoformat(),
            },
        )
        summary.requests += 1
        for _ in range(count):
            insert_row(
                client,
                "packages",
                {
                    "request_id": request["id"],
                    "description": DEMO_DESCRIPTION,
                    "length_cm": "20.0",
                    "width_cm": "20.0",
                    "height_cm": "20.0",
                    "weight_kg": "1.0",
                    "quantity": 1,
                    "dimension_source": "manual",
                },
            )
            summary.packages += 1
        summary.demo_matches += 1
        return True
    except Exception as exc:
        summary.skipped.append(f"{label}: {short_error(exc)}")
        return False


def seed_demo_matches(
    client: Any,
    trips: list[SeededTrip],
    customer_ids: dict[int, str],
    cities: list[dict[str, Any]],
    summary: Summary,
) -> None:
    """Extra open requests that satisfy the radius and date rules."""
    by_number = {trip.number: trip for trip in trips}
    for number in range(1, DEMO_TRIP_COUNT + 1):
        trip = by_number.get(number)
        if trip is None:
            summary.skipped.append(f"demo match {number:02d}: trip was not created")
            continue
        pickup = trip.origin
        if number <= NEARBY_DEMO_TRIPS:
            nearby = nearest_city_within(trip.origin, trip.destination, cities, NEARBY_RADIUS_KM)
            if nearby:
                pickup = nearby
        add_demo_request(
            client,
            trip,
            pickup,
            customer_ids.get(number),
            summary,
            f"demo {trip.label}",
        )

    jeddah = next(
        (trip for trip in sorted(trips, key=lambda item: item.number) if trip.origin.strip().lower() == "jeddah"),
        None,
    )
    if jeddah is None:
        summary.jeddah_example = "none"
        return
    if "makkah" not in city_name_set(cities):
        summary.skipped.append(f"demo {jeddah.label} Makkah: Makkah is not in the cities table")
        summary.jeddah_example = "skipped"
        return
    created = add_demo_request(
        client,
        jeddah,
        "Makkah",
        customer_ids.get(JEDDAH_EXAMPLE_CUSTOMER),
        summary,
        f"demo {jeddah.label} Makkah",
    )
    if created:
        summary.jeddah_example = f"Makkah pickup for {jeddah.label} ({jeddah.origin} to {jeddah.destination})"
    else:
        summary.jeddah_example = "skipped"


def print_summary(summary: Summary) -> None:
    user_total = summary.customers + summary.carriers
    print()
    print("Seed summary")
    print(f"  users:     {user_total} ({summary.customers} customers, {summary.carriers} carriers)")
    print(f"  vehicles:  {summary.vehicles}")
    print(f"  trips:     {summary.trips}")
    print(f"  requests:  {summary.requests}")
    print(f"  packages:  {summary.packages}")
    print(f"  demo matches: {summary.demo_matches}")
    print(f"  jeddah nearby example: {summary.jeddah_example or 'none'}")
    print(f"  skipped:   {len(summary.skipped)}")
    for line in summary.skipped:
        print(f"    - {line}")
    print(f"  max |volume - csv|:          {summary.max_volume_deviation} m3 ({summary.max_volume_row or 'n/a'})")
    print(f"  max |round(volume, 3) - csv|: {summary.max_volume_rounded_deviation} m3")
    print(f"  max |weight - csv|:          {summary.max_weight_deviation} kg ({summary.max_weight_row or 'n/a'})")


@dataclass(frozen=True)
class ScenarioSpec:
    """One workflow scenario. Trip number matches carriers_simulated.csv order."""

    name: str
    trip_number: int
    customer_number: int
    carrier_number: int | None
    price_sar: int | None
    late_pickup: bool = False
    transport_document: str | None = None


@dataclass
class ScenarioOutcome:
    scenario: str
    request_id: str
    route: str
    final_status: str


# Demo-match requests moved through the real offer and status path.
WORKFLOW_SCENARIOS: tuple[ScenarioSpec, ...] = (
    ScenarioSpec("offered", 1, 1, 1, 450),
    ScenarioSpec("offered", 2, 2, 2, 780),
    ScenarioSpec("confirmed", 3, 3, 3, 960),
    ScenarioSpec("confirmed", 4, 4, 4, 620),
    ScenarioSpec("confirmed, late", 5, 5, 5, 540, late_pickup=True),
    ScenarioSpec("picked_up", 6, 6, 6, 1200, transport_document="ETD-TEST-0001"),
    ScenarioSpec("picked_up", 7, 7, 7, 1350, transport_document="ETD-TEST-0002"),
    ScenarioSpec("in_transit", 8, 8, 8, 480),
    ScenarioSpec("in_transit", 9, 9, 9, 1100),
    ScenarioSpec("delivered", 10, 10, 10, 1500),
    ScenarioSpec("cancelled", 14, 11, None, None),
)


def seed_email_ids(users: list[Any]) -> dict[str, str]:
    """Map lower-case @cargofit.test emails to auth user ids."""
    mapping: dict[str, str] = {}
    for user in users:
        email = user_email(user).lower()
        if is_seed_email(email):
            mapping[email] = user_id(user)
    return mapping


def as_signed_in_user(email: str, password: str) -> Any:
    """Anon-key client signed in as one test user. auth.uid() is that user."""
    url = require_env("SUPABASE_URL")
    anon_key = require_env("SUPABASE_ANON_KEY")
    client = create_client(url, anon_key)
    result = client.auth.sign_in_with_password({"email": email, "password": password})
    account = getattr(result, "user", None)
    if account is None and isinstance(result, dict):
        account = result.get("user")
    if account is None:
        raise RuntimeError(f"sign-in failed for {email}")
    return client


def departure_pickup_at(departure: date) -> datetime:
    """15:00 Asia/Riyadh on the trip departure day."""
    return datetime(departure.year, departure.month, departure.day, 15, 0, tzinfo=RIYADH)


def late_pickup_at() -> datetime:
    """About 12 hours from now, so a later cancel would be marked late."""
    return datetime.now(timezone.utc) + timedelta(hours=12)


def load_carrier_trip(service: Any, carrier_id: str) -> dict[str, Any]:
    result = (
        service.table("trips")
        .select("id, carrier_id, origin_city, destination_city, departure_date, status")
        .eq("carrier_id", carrier_id)
        .limit(1)
        .execute()
    )
    rows = result.data or []
    if not rows:
        raise RuntimeError("trip not found for carrier")
    return rows[0]


def demo_request_ids(service: Any) -> list[str]:
    result = (
        service.table("packages")
        .select("request_id")
        .eq("description", DEMO_DESCRIPTION)
        .execute()
    )
    return list(dict.fromkeys(row["request_id"] for row in (result.data or [])))


def find_demo_request(
    service: Any,
    customer_id: str,
    trip: dict[str, Any],
) -> dict[str, Any] | None:
    """Demo request for this customer whose destination and pickup date fit the trip."""
    request_ids = demo_request_ids(service)
    if not request_ids:
        return None
    preferred = (date.fromisoformat(str(trip["departure_date"])) - timedelta(days=1)).isoformat()
    destination = str(trip["destination_city"]).strip()
    matches: list[dict[str, Any]] = []
    for group in chunked(request_ids):
        result = (
            service.table("shipment_requests")
            .select("id, status, pickup_city, destination_city, preferred_pickup_date, customer_id")
            .in_("id", group)
            .eq("customer_id", customer_id)
            .eq("destination_city", destination)
            .eq("preferred_pickup_date", preferred)
            .execute()
        )
        matches.extend(result.data or [])
    if not matches:
        return None
    return matches[0]


def request_status(service: Any, request_id: str) -> str:
    result = (
        service.table("shipment_requests")
        .select("status")
        .eq("id", request_id)
        .limit(1)
        .execute()
    )
    rows = result.data or []
    if not rows:
        raise RuntimeError("request disappeared")
    return str(rows[0]["status"])


def insert_offer_as_carrier(
    email: str,
    password: str,
    carrier_id: str,
    request_id: str,
    trip_id: str,
    price_sar: int,
    proposed_pickup_at: datetime,
) -> str:
    client = as_signed_in_user(email, password)
    try:
        offer = insert_row(
            client,
            "offers",
            {
                "request_id": request_id,
                "carrier_id": carrier_id,
                "trip_id": trip_id,
                "price_sar": price_sar,
                "proposed_pickup_at": proposed_pickup_at.isoformat(),
            },
        )
        return str(offer["id"])
    finally:
        client.auth.sign_out()


def rpc_as_user(email: str, password: str, function: str, params: dict[str, Any]) -> Any:
    client = as_signed_in_user(email, password)
    try:
        return client.rpc(function, params).execute()
    finally:
        client.auth.sign_out()


def run_one_scenario(
    service: Any,
    password: str,
    emails: dict[str, str],
    spec: ScenarioSpec,
) -> ScenarioOutcome:
    customer_email = f"customer{spec.customer_number:02d}{SEED_DOMAIN}"
    customer_id = emails.get(customer_email.lower())
    if customer_id is None:
        raise RuntimeError(f"{customer_email} was not found")

    if spec.carrier_number is None:
        # Cancelled scenario uses the Makkah demo on CAR-014's trip.
        carrier_email = f"carrier{spec.trip_number:02d}{SEED_DOMAIN}"
    else:
        carrier_email = f"carrier{spec.carrier_number:02d}{SEED_DOMAIN}"
    carrier_id = emails.get(carrier_email.lower())
    if carrier_id is None:
        raise RuntimeError(f"{carrier_email} was not found")

    trip = load_carrier_trip(service, carrier_id)
    request = find_demo_request(service, customer_id, trip)
    if request is None:
        raise RuntimeError(
            f"no open demo request for {customer_email} matching "
            f"CAR-{spec.trip_number:03d} destination and departure - 1 day"
        )

    route = f"{request['pickup_city']} → {request['destination_city']}"
    request_id = str(request["id"])
    if str(request["status"]) != "open":
        raise RuntimeError(f"request is no longer open (status={request['status']})")

    if spec.name == "cancelled":
        rpc_as_user(
            customer_email,
            password,
            "cancel_request",
            {"p_request": request_id, "p_reason": CANCEL_REASON},
        )
        return ScenarioOutcome(spec.name, request_id, route, request_status(service, request_id))

    if spec.price_sar is None or spec.carrier_number is None:
        raise RuntimeError("offer scenarios require a carrier and price")

    departure = date.fromisoformat(str(trip["departure_date"]))
    pickup_at = late_pickup_at() if spec.late_pickup else departure_pickup_at(departure)
    offer_id = insert_offer_as_carrier(
        carrier_email,
        password,
        carrier_id,
        request_id,
        str(trip["id"]),
        spec.price_sar,
        pickup_at,
    )

    if spec.name == "offered":
        return ScenarioOutcome(spec.name, request_id, route, request_status(service, request_id))

    rpc_as_user(customer_email, password, "accept_offer", {"p_offer": offer_id})

    if spec.name in ("confirmed", "confirmed, late"):
        return ScenarioOutcome(spec.name, request_id, route, request_status(service, request_id))

    if spec.transport_document:
        rpc_as_user(
            carrier_email,
            password,
            "set_transport_document",
            {"p_request": request_id, "p_number": spec.transport_document},
        )

    rpc_as_user(
        carrier_email,
        password,
        "advance_shipment_status",
        {"p_request": request_id, "p_expected": "confirmed"},
    )
    if spec.name == "picked_up":
        return ScenarioOutcome(spec.name, request_id, route, request_status(service, request_id))

    rpc_as_user(
        carrier_email,
        password,
        "advance_shipment_status",
        {"p_request": request_id, "p_expected": "picked_up"},
    )
    if spec.name == "in_transit":
        return ScenarioOutcome(spec.name, request_id, route, request_status(service, request_id))

    rpc_as_user(
        carrier_email,
        password,
        "advance_shipment_status",
        {"p_request": request_id, "p_expected": "in_transit"},
    )
    if spec.name == "delivered":
        return ScenarioOutcome(spec.name, request_id, route, request_status(service, request_id))

    raise RuntimeError(f"unknown scenario {spec.name}")


def suspend_seed_accounts(client: Any) -> None:
    """Set the unused customer and verified carrier to suspended.

    The service role has no auth.uid(), so the profile trigger allows the
    account_status change. Licence verification is left as it is.
    """
    emails = seed_email_ids(list_all_users(client))
    targets = (
        (SUSPENDED_CUSTOMER_NUMBER, "customer", False),
        (SUSPENDED_CARRIER_NUMBER, "carrier", True),
    )
    print()
    print("Suspending accounts")
    for number, role, must_be_verified in targets:
        email = f"{role}{number:02d}{SEED_DOMAIN}"
        account_id = emails.get(email.lower())
        if account_id is None:
            raise RuntimeError(f"{email} was not found")
        client.table("profiles").update({"account_status": "suspended"}).eq("id", account_id).execute()
        result = (
            client.table("profiles")
            .select("role, account_status, license_verified_at")
            .eq("id", account_id)
            .limit(1)
            .execute()
        )
        rows = result.data or []
        if not rows:
            raise RuntimeError(f"{email} profile was not found after the update")
        row = rows[0]
        if row["role"] != role or row["account_status"] != "suspended":
            raise RuntimeError(
                f"{email} is role={row['role']} account_status={row['account_status']}"
            )
        if must_be_verified and not row.get("license_verified_at"):
            raise RuntimeError(f"{email} is suspended but the licence is not verified")
        print(f"  {email}: suspended")


def print_scenario_summary(outcomes: list[ScenarioOutcome], skipped: list[str]) -> None:
    print()
    print("Scenario summary")
    print(f"  {'scenario':<16}  {'request id':<36}  {'route':<28}  final status")
    for row in outcomes:
        print(f"  {row.scenario:<16}  {row.request_id:<36}  {row.route:<28}  {row.final_status}")
    if not outcomes:
        print("  (none completed)")
    print(f"  skipped: {len(skipped)}")
    for line in skipped:
        print(f"    - {line}")


def seed_workflow_scenarios(service: Any, password: str) -> None:
    """Move selected demo-match requests through the real offer and status path."""
    require_env("SUPABASE_ANON_KEY")
    emails = seed_email_ids(list_all_users(service))
    outcomes: list[ScenarioOutcome] = []
    skipped: list[str] = []
    print()
    print("Running workflow scenarios…")
    for spec in WORKFLOW_SCENARIOS:
        label = f"{spec.name} (CAR-{spec.trip_number:03d}, customer{spec.customer_number:02d})"
        try:
            outcome = run_one_scenario(service, password, emails, spec)
            outcomes.append(outcome)
            print(f"  ok: {label} → {outcome.final_status}")
        except Exception as exc:
            message = f"{label}: {short_error(exc)}"
            skipped.append(message)
            print(f"  skip: {message}")
    print_scenario_summary(outcomes, skipped)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Seed the CARGOFIT development database.")
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Delete existing @cargofit.test users and their rows before seeding.",
    )
    parser.add_argument(
        "--scenarios-only",
        action="store_true",
        help="Run only the workflow-scenarios step on an already seeded database, then suspend the unused test accounts.",
    )
    return parser.parse_args()


def main() -> None:
    load_dotenv(ROOT / ".env")
    assert_dev_target()
    args = parse_args()
    if args.reset and args.scenarios_only:
        print("Refusing to run: --reset cannot be used with --scenarios-only.", file=sys.stderr)
        raise SystemExit(1)

    # Read the password here so it is never written into source code.
    password = require_env("SEED_USER_PASSWORD")
    client = make_client()
    check_connection(client)

    if args.scenarios_only:
        seed_workflow_scenarios(client, password)
        suspend_seed_accounts(client)
        return

    # Fail before creating or deleting users when the cities migration is missing.
    cities = load_cities(client)
    known_cities = city_name_set(cities)

    existing = list_all_users(client)
    seed_existing = [user for user in existing if is_seed_email(user_email(user))]
    if seed_existing and not args.reset:
        print(
            "Seed users (@cargofit.test) already exist. Re-run with --reset to replace them.",
            file=sys.stderr,
        )
        raise SystemExit(1)
    if args.reset:
        reset_seed_data(client, existing)

    carrier_rows = read_csv(DATA_DIR / "carriers_simulated.csv")[:CARRIER_COUNT]
    shipment_rows = read_csv(DATA_DIR / "shipments_simulated.csv")[:SHIPMENT_COUNT]
    if len(carrier_rows) < CARRIER_COUNT or len(shipment_rows) < SHIPMENT_COUNT:
        print("The simulated CSVs do not have enough rows.", file=sys.stderr)
        raise SystemExit(1)

    shift = compute_shift(carrier_rows, shipment_rows)
    print(f"Date shift: {shift.days} day(s). Every stored date moves forward by that many days.")

    summary = Summary()
    customer_ids, carrier_ids = seed_users(client, password, summary)
    seeded_trips = seed_carriers(client, carrier_rows, carrier_ids, shift, known_cities, summary)
    seed_shipments(client, shipment_rows, customer_ids, shift, known_cities, summary)
    seed_demo_matches(client, seeded_trips, customer_ids, cities, summary)
    print_summary(summary)
    seed_workflow_scenarios(client, password)
    suspend_seed_accounts(client)


if __name__ == "__main__":
    main()
