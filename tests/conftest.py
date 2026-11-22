"""Fixtures for CARGOFIT database integration tests.

Reads SUPABASE_URL, SUPABASE_ANON_KEY, and SEED_USER_PASSWORD from .env.
Refuses to run unless SEED_TARGET=dev. Signs in as seeded users with the
anon key only.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from dotenv import load_dotenv
from supabase import Client, create_client

TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

from support import SignedIn, seed_email, settings, sign_in

ROOT = TESTS.parent


def pytest_configure(config: pytest.Config) -> None:
    """Stop before any test if this is not the dev project."""
    load_dotenv(ROOT / ".env")
    target = os.environ.get("SEED_TARGET", "").strip()
    if target != "dev":
        pytest.exit("Refusing to run: SEED_TARGET must be dev.", returncode=2)
    missing = [
        name
        for name in ("SUPABASE_URL", "SUPABASE_ANON_KEY", "SEED_USER_PASSWORD")
        if not os.environ.get(name, "").strip()
    ]
    if missing:
        pytest.exit("Refusing to run: missing " + ", ".join(missing) + ".", returncode=2)


@pytest.fixture(scope="session")
def anon_client() -> Client:
    """Signed-out client. The anon key is sent, and no user session is set."""
    current = settings()
    return create_client(current.url, current.anon_key)


@pytest.fixture(scope="session")
def customer_one() -> SignedIn:
    return sign_in(seed_email("customer", 1))


@pytest.fixture(scope="session")
def customer_other() -> SignedIn:
    return sign_in(seed_email("customer", 20))


@pytest.fixture(scope="session")
def carrier_one() -> SignedIn:
    """Verified carrier. The offered scenario leaves a pending offer."""
    return sign_in(seed_email("carrier", 1))


@pytest.fixture(scope="session")
def carrier_other() -> SignedIn:
    """Verified carrier with a separate trip, vehicle, and pending offer."""
    return sign_in(seed_email("carrier", 2))


@pytest.fixture(scope="session")
def carrier_accepted() -> SignedIn:
    """Verified carrier whose demo offer was accepted (confirmed scenario)."""
    return sign_in(seed_email("carrier", 3))
