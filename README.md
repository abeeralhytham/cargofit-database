# Cargofit database

Shared Supabase (PostgreSQL) database for the Cargofit mobile app and admin dashboard.
The schema lives in `supabase/migrations`, simulated development data in `seed/`,
and integration tests in `tests/`.

## Apply the schema

```bash
npx supabase login
npx supabase link --project-ref YOUR_PROJECT_REF
npx supabase db push
```

Do not edit a migration that has already been applied. Add a new file with
`npx supabase migration new <name>`.

## Seed the development project

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r seed/requirements.txt
copy .env.example .env
```

Fill in `.env` (see `.env.example`), then run:

```bash
python seed/seed.py
```

The seed runs on a development project only (`SEED_TARGET=dev`). All seed data is simulated.

## Integration tests

```bash
pytest
```

## Security

The service role key is used only by the seed script on a local machine.
Never commit `.env`, and never put the service role key in the app or the dashboard.
