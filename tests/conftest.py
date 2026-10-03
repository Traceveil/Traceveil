from __future__ import annotations

import tempfile
from typing import TYPE_CHECKING

import pgembed
import pytest
from cryptography.fernet import Fernet

from traceveil.store import TraceStore

if TYPE_CHECKING:
    from collections.abc import Generator


FERNET_KEY = Fernet.generate_key().decode()


@pytest.fixture(scope="session")
def postgres_url() -> Generator[str]:
    """Start one embedded PostgreSQL server for the test session."""

    pg = pgembed.get_server(tempfile.mkdtemp())  # type: ignore
    yield pg.get_uri()
    pg.cleanup()


@pytest.fixture
def uninitialized_trace_store(postgres_url: str) -> TraceStore:
    """Create a TraceStore instance without initializing the database."""
    store = TraceStore(
        trace_encryption_key=FERNET_KEY,
        database_url=postgres_url,
    )

    assert store.engine is None

    return store


@pytest.fixture
def trace_store(postgres_url: str) -> TraceStore:
    """Create a TraceStore instance and ensure the database is initialized and clean."""

    store = TraceStore(
        trace_encryption_key=FERNET_KEY,
        database_url=postgres_url,
    )

    assert store.engine is None

    # Trigger lazy initialization and ensure the database starts clean.
    store.delete_all()

    return store
