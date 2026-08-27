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

import os

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from pydantic import BaseModel
from sqlalchemy import Text
from sqlalchemy.types import TypeDecorator


def _load_fernet():
    """
    Supports comma-separated keys via TRACE_ENCRYPTION_KEY for rotation:
    the FIRST key is used to encrypt new data; ALL keys are tried when
    decrypting, so old data stays readable while you roll to a new key.
    Rotate by prepending a new key, redeploying, then -- once nothing old
    remains that needs the retired key -- dropping it from the list.
    """
    raw = os.environ.get("TRACE_ENCRYPTION_KEY")
    if not raw:
        return None
    keys = [k.strip().encode() for k in raw.split(",") if k.strip()]
    return MultiFernet([Fernet(k) for k in keys]) if len(keys) > 1 else Fernet(keys[0])


_fernet = _load_fernet()


class EncryptedText(TypeDecorator):
    """A Text column that's encrypted at rest and decrypted transparently
    on read. If TRACE_ENCRYPTION_KEY isn't set, this is a no-op passthrough
    -- lets you deploy the schema change before wiring up key management."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None or _fernet is None:
            return value
        return _fernet.encrypt(value.encode("utf-8")).decode("ascii")

    def process_result_value(self, value, dialect):
        if value is None or _fernet is None:
            return value
        try:
            return _fernet.decrypt(value.encode("ascii")).decode("utf-8")
        except InvalidToken:
            # Either the key is wrong, or this row predates encryption being
            # turned on (plaintext already in the column). Surface it as-is
            # rather than silently swallowing data -- a garbled value here is
            # a signal worth noticing, not hiding.
            return value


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
    return any(part in lowered for part in _SENSITIVE_NAME_PARTS)


def redact_repr(name: str, value_repr: str) -> str:
    return _REDACTED if is_sensitive_name(name) else value_repr


def _redact_value(value: any) -> any:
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
