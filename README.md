# CARGOFIT database

This repository is the shared database for **cargofit-api**, **cargofit-dashboard**, and **cargofit-app**. It is a Supabase project (PostgreSQL). The schema lives in `supabase/migrations`. Simulated development data lives in `seed/`.

## Migrations

Apply the files in this order. Each file is one section of the Phase 1 schema.

| File | What it contains |
|---|---|
| `supabase/migrations/20261108000001_types.sql` | Enum types (roles, account status, trip status, request status, offer status, dimension source) and the original file preamble. |
| `supabase/migrations/20261108000002_tables.sql` | Tables and indexes: profiles (UC-01), vehicles (UC-08), trips (UC-09), shipment requests (UC-03, UC-04), packages (UC-03), offers (UC-05, UC-06, UC-12), status history (UC-07, UC-13). |
| `supabase/migrations/20261108000003_helper_functions.sql` | Role checks, package fit, request totals, and the access checks used by row level security (BR-03, UC-05, UC-07). |
| `supabase/migrations/20261108000004_triggers.sql` | Sign-up profile (UC-01, BR-01), protection of role and account status (UC-14), trip checks (UC-09), open-request logging (UC-03), offer checks (UC-12), and `updated_at`. |
| `supabase/migrations/20261108000005_rpc_functions.sql` | Functions the app calls: matching (UC-10, UC-11), offers (UC-05, UC-06), withdraw and reopen (UC-12, UC-04), cancel (UC-15, BR-07), status steps (UC-13, BR-06), and account status (UC-14). |
| `supabase/migrations/20261108000006_row_level_security.sql` | Row level security policies (BR-08). |
| `supabase/migrations/20261108000007_privileges.sql` | Grants and revokes. Status columns change only through the RPC functions. The file ends with the original note on promoting an admin. |
| `supabase/migrations/20261110000001_matching_compliance_admin_rules.sql` | Radius and date matching, the Saudi city list, carrier licence, transport document, cancellation, and the admin fallback. See Business rules. |
| `supabase/migrations/20261121000001_shipment_reference.sql` | `shipment_requests.ref_no`, a database-assigned shipment number. See Business rules. |

The line `-- Original schema text follows.` in each of the first seven files marks the start of the copied schema text.

## Apply the schema

From this directory:

```bash
npx supabase login
npx supabase link --project-ref <ref>
npx supabase db push
```

`<ref>` is the project reference from the Supabase dashboard (Project Settings → General).

`supabase/config.toml` was created by `npx supabase init`. The local CLI default also points `[db.seed] sql_paths` at `supabase/seed.sql`, which this repo does not use. Load data with the Python script below. If a local `npx supabase db reset` stops because `supabase/seed.sql` is missing, set `[db.seed] enabled = false` in `config.toml`.

## Rules

- Do not edit a migration that has already been applied. Add a new file with `npx supabase migration new <name>` and put the change there.
- Do not change the schema from the Supabase dashboard (Table Editor, SQL Editor, or the policy UI). The migration files are the source of truth.
- The one exception is the admin promotion in the next section. There is no admin yet, so that single `UPDATE` has to be run by hand. It changes one profile row. It is not a schema change.

## Seed the development project

The seed writes to a **development** project only. It refuses to run unless `SEED_TARGET=dev`.

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r seed/requirements.txt
copy .env.example .env
```

Fill in `.env`:

- `SUPABASE_URL` — the project URL
- `SUPABASE_SERVICE_ROLE_KEY` — the service role key (Project Settings → API)
- `SUPABASE_ANON_KEY` — the anon key (Project Settings → API). Used only for the workflow-scenarios step, which signs in as each test user so `auth.uid()` is set.
- `SEED_USER_PASSWORD` — one shared password for the test users
- `SEED_TARGET` — the word `dev`

Then:

```bash
python seed/seed.py
python seed/seed.py --reset
python seed/seed.py --scenarios-only
```

The first command loads the data, then runs the workflow scenarios, then suspends the two accounts below. If users ending in `@cargofit.test` already exist, it stops. `--reset` deletes only those users (and their vehicles, trips, requests, offers, and packages, including demo-match requests and scenario rows) and loads the data again, then runs the scenarios and suspends the same two accounts. `--scenarios-only` runs only the scenarios on an already seeded database, then suspends those accounts; it skips any chosen request that is no longer `open`. Do not combine `--reset` with `--scenarios-only`.

What it creates:

- 20 customers, `customer01@cargofit.test` … `customer20@cargofit.test`
- 30 carriers, `carrier01@cargofit.test` … `carrier30@cargofit.test`, with licence numbers `TGA-TEST-0001` … `TGA-TEST-0030`. Carriers 01–25 are verified. Carriers 26–30 are not. `license_verified_by` stays empty.
- two suspended accounts, set at the end with the service-role client: `customer12@cargofit.test` and verified `carrier11@cargofit.test`. They are not used by a demo-match request or a workflow scenario. Customer 12 still has the ordinary round-robin shipments. Carrier 11 still has a vehicle and trip (CAR-011); that trip is not a demo-match trip.
- one vehicle and one active trip for each of the first 30 carrier rows. A row whose city is not in `cities` is skipped and logged.
- one open shipment request for each of the first 100 shipment rows, with packages. A row whose city is not in `cities` is skipped and logged.
- one extra open demo-match request for each of the first 10 trips (customers 01–10). Trips 1–3 use the nearest other city within 100 km of the origin when one exists. With the current coordinates, trip 1 stays Hail → Tabuk, and trips 2 and 3 pick up in Unaizah.
- one further demo-match request for the first trip that starts in Jeddah, with pickup Makkah and the same destination, assigned to customer 11. In the current CSV that trip is CAR-014, Jeddah → Riyadh.

The sign-up trigger creates each profile from the user metadata, including the carrier licence number. The new-request trigger writes the `open` history row. Demo packages use the description `Simulated parcel (demo match)`.

### Workflow scenarios

After the normal seed (also after `--reset`), the script signs in as the matching test users and moves selected demo-match requests through the same functions the apps use (`on_offer_created` via an `offers` insert, `accept_offer`, `set_transport_document`, `advance_shipment_status`, `cancel_request`). The service-role key is used only to find the demo rows. A scenario that fails is logged with the database error and skipped; the run does not crash. A summary table prints at the end (scenario, request id, route, final status).

| Scenario | Request (trip, customer) | Carrier | Price (SAR) |
| --- | --- | --- | --- |
| offered | CAR-001, customer01 | carrier01 | 450 |
| offered | CAR-002, customer02 | carrier02 | 780 |
| confirmed | CAR-003, customer03 | carrier03 | 960 |
| confirmed | CAR-004, customer04 | carrier04 | 620 |
| confirmed, late | CAR-005, customer05 | carrier05 | 540 |
| picked_up | CAR-006, customer06 | carrier06 | 1200 |
| picked_up | CAR-007, customer07 | carrier07 | 1350 |
| in_transit | CAR-008, customer08 | carrier08 | 480 |
| in_transit | CAR-009, customer09 | carrier09 | 1100 |
| delivered | CAR-010, customer10 | carrier10 | 1500 |
| cancelled | CAR-014, customer11 (Makkah pickup) | — | — |

Pickup times are 15:00 Asia/Riyadh on the trip’s departure day, except **confirmed, late**, which uses about 12 hours from now (so a later cancel would be marked late). The two **picked_up** rows set transport documents `ETD-TEST-0001` and `ETD-TEST-0002`. The **cancelled** row calls `cancel_request` while the request is still `open`, with reason `Customer no longer needs this shipment.` The other 100 shipment requests, and any demo matches not listed above, stay `open`.

On the first 100 shipment rows, the stored package totals differ from the CSV by at most **0.006 m³** (after rounding to 3 decimals, which is what `request_totals` does) and **1.1 kg**. The script prints the actual maximum at the end of a run.

## Make an admin

Admins are not created by sign-up. The trigger only accepts `customer` and `carrier`.

1. In the Supabase dashboard, open Authentication → Users → Add user, and set an email and password. The trigger creates a profile (role `customer` when no role was sent).
2. Run the statement from the schema notes, with that email:

```sql
update public.profiles set role = 'admin', full_name = 'Admin'
where id = (select id from auth.users where email = 'admin@example.com');
```

The profile trigger allows this when it is run without a logged-in user (the SQL Editor, or the service role). After that, promote further admins while signed in as an admin, or run the same statement again.

## Simulated data

Every row in `seed/data/` is simulated. Read [seed/data/README.md](seed/data/README.md) before treating any number as a real measurement. The generator assumptions (parcel density, vehicle capacities, prices) are documented there.

## Security

`SUPABASE_SERVICE_ROLE_KEY` bypasses row level security. The seed script is the only thing in this repo that uses it, and only on your machine. The workflow-scenarios step also needs `SUPABASE_ANON_KEY` so it can sign in as each test user; that key is safe for clients but still belongs only in local `.env` here. Do not commit either key, do not put the service-role key in a frontend, and do not put it in the mobile app or the dashboard. `.env` is gitignored. Commit `.env.example` only.

## Business rules

Rules 1–9 are defined in `supabase/migrations/20261110000001_matching_compliance_admin_rules.sql`. The shipment reference (rule 10) is defined in `supabase/migrations/20261121000001_shipment_reference.sql`. Change the three constants below rather than repeating the numbers in the checks.

| Constant | Value | Used for |
|---|---|---|
| `match_date_window_days()` | 3 | A request matches a trip when its preferred pickup date is on the departure date, or up to this many days before it. |
| `default_match_radius_km()` | 100 | Default origin and destination radius on a new trip. Each radius must be from 0 to 300 km. |
| `late_cancellation_hours()` | 24 | A confirmed cancellation is marked late when the accepted offer's pickup is sooner than this. |

1. **Cities (radius matching).** `cities` holds 23 Saudi city centres (`name_en`, `name_ar`, `lat`, `lng`). Any signed-in user can read it. The apps cannot write it. `city_distance_km(a, b)` is the Haversine distance in kilometres between two English names. Equal names, ignoring case and surrounding spaces, are 0 km even when the name is not in the table. A missing city returns null. Trip and request city columns stay plain text.
2. **UC-09 / UC-11.** A request matches a trip when the pickup city is within `origin_radius_km`, the destination city is within `destination_radius_km`, and the preferred pickup date falls in the window above. A null distance is not a match. The load must also fit the vehicle and the remaining capacity (`request_fits_trip`).
3. **UC-12.** Creating an offer keeps the previous checks and also rejects a request that fails the route and date match, and a carrier whose licence is not verified yet.
4. **Carrier licence (TGA).** Carriers can send `license_number` in sign-up metadata. Customers cannot. An administrator verifies or clears it with `set_license_verification`. `license_verified_by` references `profiles(id)` and becomes null if that admin is deleted. A non-admin cannot change the verification columns, and cannot change the number after it has been verified. The apps can still update only `full_name` and `phone` directly.
5. **Transport document.** The assigned carrier can store `transport_document_no` while the shipment is `confirmed` or `picked_up`. Advancing the status does not require the number.
6. **UC-14.** `set_account_status` is unchanged, so suspension is always allowed. The dashboard still shows `active_shipment_count` first. A suspended carrier can still read an accepted shipment and call `advance_shipment_status`. A suspended customer can still read their own requests. `admin_remove_carrier` is the separate action that takes a carrier off one confirmed load: the accepted offer becomes `rejected`, the reserved weight and volume return to the trip, and the request goes back to `open`.
7. **UC-04 / UC-15.** The customer who owns the request, or an administrator, can cancel `open`, `offered`, or `confirmed`. An administrator must give a reason. `picked_up` and `in_transit` raise `The shipment has already been picked up`. `delivered` and `cancelled` raise `This shipment cannot be cancelled`. Capacity returns to the trip only when the status was `confirmed`. That same case sets `late_cancellation` when the pickup is sooner than `late_cancellation_hours()` from now. A pickup exactly that many hours away is not late.
8. **Status retries.** `advance_shipment_status` takes the status the app is currently showing. If the row has already moved on, it raises `Status already updated` and writes nothing.
9. **UC-15 admin fallback.** `admin_advance_status` moves a shipment along the same path (`confirmed` → `picked_up` → `in_transit` → `delivered`) when the carrier stops updating. It uses the same expected-status check and requires a note, which is stored as `Updated by admin: ` plus that note.
10. **Shipment reference.** `shipment_requests.ref_no` is `bigint generated always as identity`, unique and not null. Adding the column numbers the rows that already exist, and each new request receives the next number. Signed-in users who can already see the request can read it: `authenticated` still has table-level `SELECT` from `20261108000007_privileges.sql`, and the `requests: read` policy covers every column, so this migration adds no column grant. `anon` has no table access. `INSERT` and `UPDATE` for `authenticated` stay limited to the columns named in that privileges migration, which do not include `ref_no`. `GENERATED ALWAYS` also rejects a value supplied on insert or update. The apps display it as `CF-` plus `ref_no` zero-padded to 6 digits, for example `CF-000123`. A number with more than 6 digits is shown in full.

`accept_offer` is unchanged. It still re-checks capacity inside one transaction with row locks.

### Functions the app calls

Every function below is granted to `authenticated`. The function itself checks the role. `anon` cannot call them.

| Function | Who may succeed | What it does |
|---|---|---|
| `compatible_requests(p_trip uuid)` | The carrier who owns that active trip | Open and offered requests that match the route, the date window, and the vehicle. Returns `pickup_deadhead_km` and `destination_deadhead_km` (kilometres, one decimal) instead of `route_rank`. Ordered by the sum of those two, then days from departure, then pickup date. |
| `advance_shipment_status(p_request uuid, p_expected request_status)` | The carrier of the accepted offer | Moves `confirmed` → `picked_up` → `in_transit` → `delivered`, and only when `p_expected` is still the stored status. Returns the new status. |
| `set_license_verification(p_user uuid, p_verified boolean)` | An administrator | The user must be a carrier with a licence number. `true` sets `license_verified_at` to now and `license_verified_by` to the admin. `false` clears both. |
| `set_transport_document(p_request uuid, p_number text)` | The carrier of the accepted offer | Stores the trimmed number while the status is `confirmed` or `picked_up`. An empty number is rejected. |
| `admin_remove_carrier(p_request uuid, p_reason text)` | An administrator | Only when the status is `confirmed`. Reason required. Rejects the accepted offer, returns capacity, sets the request back to `open`, and logs `Carrier removed: ` plus the reason. |
| `admin_advance_status(p_request uuid, p_expected request_status, p_note text)` | An administrator | Same steps and same expected-status check as `advance_shipment_status`. Note required. Returns the new status. |
| `cancel_request(p_request uuid, p_reason text)` | The customer who owns it, or an administrator | Cancels `open`, `offered`, or `confirmed`, with the limits in rule 7. The administrator's reason is still required. |

`match_date_window_days()`, `default_match_radius_km()`, `late_cancellation_hours()`, `city_distance_km(text, text)`, and `request_matches_trip(uuid, uuid)` are also granted to `authenticated`, so the apps can read the constants and test one pair.

## Known schema issues

These two foreign keys make a plain `DELETE` of a carrier fail once that carrier has a trip or an accepted offer. They will be fixed in a **future migration**. Do not edit the first seven migration files to fix them.

1. `shipment_requests.accepted_offer_id` references `offers(id)` with **no `ON DELETE` action**. Deleting an offer that is the accepted offer fails while the request still points at it. Deleting that request can also fail, because `offers.request_id` is `ON DELETE CASCADE` while the request points back at the offer.
2. `trips.vehicle_id` is `ON DELETE RESTRICT`. Deleting a vehicle that still has a trip fails. A carrier profile delete cascades to both `vehicles` and `trips`. If the vehicle row is removed while a trip still references it, the restrict check stops the delete, so deleting the auth user can fail as well.

`python seed/seed.py --reset` works around both limits. It clears `accepted_offer_id`, `cancelled_by`, and `status_history.changed_by` for seed users, then deletes their offers, trips, vehicles, and requests, and only then deletes the auth users. It deletes only emails ending in `@cargofit.test`.
