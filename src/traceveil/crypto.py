"""
crypto.py -- transparent at-rest encryption for trace data.

Threat model this covers: someone gets the database file (backup leak,
stolen disk, misconfigured bucket) without the encryption key. It does NOT
protect data served through the API -- decryption happens automatically on
read, so anyone who can call /api/traces/* still sees plaintext. If those
routes aren't authenticated, that's the bigger hole and this doesn't touch it.

Usage:
    export TRACE_ENCRYPTION_KEY=$(python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())")

Then in models.py, swap Text -> EncryptedText on any column that might hold
sensitive data:
    data = Column(EncryptedText)          # Event.data
    query_string = Column(EncryptedText)  # Request.query_string
    exception = Column(EncryptedText)     # Request.exception
"""

from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from pydantic import BaseModel
from sqlalchemy import Text
from sqlalchemy.types import TypeDecorator

_fernet: Fernet | MultiFernet | None = None


def configure_encryption(key: str) -> None:
    global _fernet

    if not key:
        raise ValueError("trace_encryption_key is required.")

    keys = [item.strip() for item in key.split(",") if item.strip()]

    if not keys:
        raise ValueError("trace_encryption_key cannot be empty.")

    fernet_keys = []

    for index, item in enumerate(keys, start=1):
        try:
            fernet_keys.append(Fernet(item.encode()))
        except (ValueError, TypeError) as exc:
            raise ValueError(
                f"Invalid trace_encryption_key at position {index}. "
                "Expected a valid Fernet key."
            ) from exc

    _fernet = fernet_keys[0] if len(fernet_keys) == 1 else MultiFernet(fernet_keys)


class EncryptedText(TypeDecorator):
    """
    SQLAlchemy Text type that encrypts values before storing them
    and decrypts them when reading them back.
    """

    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        """
        Encrypt a value before it is sent to the database.

        `dialect` is required by SQLAlchemy's TypeDecorator interface.
        It is intentionally unused because encryption is database-independent.
        """

        if value is None:
            return None

        if _fernet is None:
            raise RuntimeError("Trace encryption has not been configured.")

        return _fernet.encrypt(value.encode("utf-8")).decode("ascii")

    def process_result_value(self, value, dialect):
        """
        Decrypt a value after it is loaded from the database.

        `dialect` is required by SQLAlchemy's TypeDecorator interface.
        It is intentionally unused because decryption is database-independent.
        """

        if value is None:
            return None

        if _fernet is None:
            raise RuntimeError("Trace encryption has not been configured.")

        try:
            return _fernet.decrypt(value.encode("ascii")).decode("utf-8")
        except InvalidToken as exc:
            raise ValueError(
                "Unable to decrypt trace data. "
                "The configured TRACE_ENCRYPTION_KEY may be incorrect "
                "or the stored value may be corrupted."
            ) from exc


# ---------------------------------------------------------------------------
# Redaction: encryption protects the DB file, but doesn't stop a sensitive
# value from being captured in the first place. Anyone with the key (or
# hitting the live API) can still read it. This is defense in depth --
# redact known-sensitive names before the value is ever serialized.
# ---------------------------------------------------------------------------

_SENSITIVE_NAME_PARTS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "authorization",
    "auth",
    "credential",
    "private_key",
    "ssn",
    "credit_card",
    "card_number",
    "cvv",
)


_REDACTED = "***REDACTED***"


def is_sensitive_name(name: str) -> bool:
    lowered = name.lower()

    # Return True if at least one sensitive keyword is found in the name, e.g., "password" in "user_password"  # True
    return any(part in lowered for part in _SENSITIVE_NAME_PARTS)


def redact_repr(name: str, value_repr: str) -> str:
    return _REDACTED if is_sensitive_name(name) else value_repr


def _redact_value(value: any) -> any:

    if isinstance(value, Exception):
        return _redact_value(value.args)

    if isinstance(value, BaseModel):
        return _redact_value(value.model_dump())

    if isinstance(value, dict):
        return {
            key: (_REDACTED if is_sensitive_name(str(key)) else _redact_value(item))
            for key, item in value.items()
        }

    if isinstance(value, list):
        return [_redact_value(item) for item in value]

    if isinstance(value, tuple):
        return tuple(_redact_value(item) for item in value)

    if isinstance(value, set):
        return {_redact_value(item) for item in value}

    return value
