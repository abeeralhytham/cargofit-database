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

The line `-- Original schema text follows.` in each file marks the start of the copied schema text.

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
- `SEED_USER_PASSWORD` — one shared password for the test users
- `SEED_TARGET` — the word `dev`

Then:

```bash
python seed/seed.py
python seed/seed.py --reset
```

The first command loads the data. If users ending in `@cargofit.test` already exist, it stops. `--reset` deletes only those users (and their vehicles, trips, requests, and packages) and loads the data again.

What it creates:

- 20 customers, `customer01@cargofit.test` … `customer20@cargofit.test`
- 30 carriers, `carrier01@cargofit.test` … `carrier30@cargofit.test`
- one vehicle and one active trip for each of the first 30 carrier rows
- one open shipment request for each of the first 100 shipment rows, with packages

It does not create offers. Requests stay `open` so the team can test the real offer flow. The sign-up trigger creates each profile from the user metadata. The new-request trigger writes the `open` history row.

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

`SUPABASE_SERVICE_ROLE_KEY` bypasses row level security. The seed script is the only thing in this repo that uses it, and only on your machine. Do not commit the key, do not put it in a frontend, and do not put it in the mobile app or the dashboard. `.env` is gitignored. Commit `.env.example` only.

## Known schema issues

These two foreign keys make a plain `DELETE` of a carrier fail once that carrier has a trip or an accepted offer. They will be fixed in a **future migration**. Do not edit the seven files above to fix them.

1. `shipment_requests.accepted_offer_id` references `offers(id)` with **no `ON DELETE` action**. Deleting an offer that is the accepted offer fails while the request still points at it. Deleting that request can also fail, because `offers.request_id` is `ON DELETE CASCADE` while the request points back at the offer.
2. `trips.vehicle_id` is `ON DELETE RESTRICT`. Deleting a vehicle that still has a trip fails. A carrier profile delete cascades to both `vehicles` and `trips`. If the vehicle row is removed while a trip still references it, the restrict check stops the delete, so deleting the auth user can fail as well.

`python seed/seed.py --reset` works around both limits. It clears `accepted_offer_id`, `cancelled_by`, and `status_history.changed_by` for seed users, then deletes their offers, trips, vehicles, and requests, and only then deletes the auth users. It deletes only emails ending in `@cargofit.test`.
