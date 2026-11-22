"""Anon-key sign-in and reads for the dev integration tests."""

from __future__ import annotations

import os
from dataclasses import dataclass

from supabase import Client, create_client

SEED_DOMAIN = "@cargofit.test"


@dataclass(frozen=True)
class Settings:
    url: str
    anon_key: str
    password: str


@dataclass
class SignedIn:
    """Anon-key client whose session is one seeded user."""

    client: Client
    user_id: str
    email: str


def settings() -> Settings:
    return Settings(
        url=os.environ["SUPABASE_URL"],
        anon_key=os.environ["SUPABASE_ANON_KEY"],
        password=os.environ["SEED_USER_PASSWORD"],
    )


def sign_in(email: str) -> SignedIn:
    """Open a new anon-key client and sign in as one seeded user."""
    current = settings()
    client = create_client(current.url, current.anon_key)
    result = client.auth.sign_in_with_password(
        {"email": email, "password": current.password}
    )
    account = result.user
    if account is None or not account.id:
        raise RuntimeError(f"sign-in failed for {email}")
    return SignedIn(client=client, user_id=str(account.id), email=email)


def seed_email(role: str, number: int) -> str:
    return f"{role}{number:02d}{SEED_DOMAIN}"


def select_eq(user: SignedIn, table: str, columns: str, **filters: str) -> list[dict]:
    query = user.client.table(table).select(columns)
    for column, value in filters.items():
        query = query.eq(column, value)
    return list(query.execute().data or [])


def select_in(
    user: SignedIn,
    table: str,
    columns: str,
    column: str,
    values: list[str],
) -> list[dict]:
    if not values:
        raise AssertionError(f"{table}.{column} was given an empty list")
    found: list[dict] = []
    for start in range(0, len(values), 50):
        chunk = values[start : start + 50]
        data = user.client.table(table).select(columns).in_(column, chunk).execute().data
        found.extend(data or [])
    return found
