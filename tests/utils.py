from __future__ import annotations

from pathlib import Path

from cryptography.fernet import Fernet

from traceveil.store import TraceStore

FERNET_KEY = Fernet.generate_key().decode()  # type: ignore

TRACES_UI = "/traceveil"
TRACES_API = "/traceveil/api"
ENDPOINT_TAG = "Traceveil services"


def construct_store(tmp_path: Path) -> TraceStore:
    """
    Create a fresh TraceStore and verify lazy database initialization.

    The helper verifies that neither the database file
    nor the SQLAlchemy engine is created during construction.
    """
    db_path = tmp_path / "traces.db"

    store = TraceStore(
        trace_encryption_key=FERNET_KEY,
        sqlite_db_path=str(db_path),
    )

    assert store.engine is None
    assert not db_path.exists()

    return store
