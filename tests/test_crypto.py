from __future__ import annotations

import dataclasses

import pytest
from cryptography.fernet import Fernet
from pydantic import BaseModel
from starlette.datastructures import Headers

from traceveil import crypto
from traceveil.crypto import (
    _REDACTED,
    _SENSITIVE_NAME_PARTS,
    EncryptedText,
    _redact_value,
    _redact_value_shape,
    configure_encryption,
    is_sensitive_name,
    redact_by_name_value,
)

KEY_ONE = Fernet.generate_key().decode()
KEY_TWO = Fernet.generate_key().decode()


@pytest.fixture(autouse=True)
def reset_encryption(monkeypatch):
    monkeypatch.setattr(crypto, "_fernet", None)


def test_configure_encryption_rejects_missing_empty_and_invalid_keys():
    with pytest.raises(ValueError, match="required"):
        configure_encryption("")

    with pytest.raises(ValueError, match="cannot be empty"):
        configure_encryption(" , ")

    with pytest.raises(ValueError, match="Invalid trace_encryption_key at position 2"):
        configure_encryption(f"{KEY_ONE},not-a-fernet-key")


def test_encrypted_text_requires_configured_encryption():
    encrypted = EncryptedText()

    # The value is intentionally not decrypted because encryption is not configured.
    with pytest.raises(RuntimeError, match="Trace encryption has not been configured."):
        encrypted.process_bind_param("secret", None)

    with pytest.raises(RuntimeError, match="Trace encryption has not been configured."):
        encrypted.process_result_value("gAAAA", None)


def test_encrypted_text_encrypts_decrypts_and_preserves_none():
    encrypted = EncryptedText()
    configure_encryption(KEY_ONE)

    stored = encrypted.process_bind_param("plain text", None)

    assert stored != "plain text"

    # Fernet tokens use a versioned format that Base64URL-encodes with the "gAAAA" prefix.
    assert stored.startswith("gAAAA")

    assert encrypted.process_result_value(stored, None) == "plain text"

    assert encrypted.process_bind_param(None, None) is None
    assert encrypted.process_result_value(None, None) is None


def test_encrypted_text_raises_clear_error_for_wrong_key():
    configure_encryption(KEY_ONE)
    encrypted = EncryptedText()

    stored = encrypted.process_bind_param("plain text", None)

    configure_encryption(KEY_TWO)

    with pytest.raises(ValueError, match="Unable to decrypt trace data"):
        encrypted.process_result_value(stored, None)


def test_configure_encryption_supports_key_rotation_with_multiple_keys():
    configure_encryption(KEY_TWO)
    encrypted = EncryptedText()

    old_token = encrypted.process_bind_param("from old key", None)

    configure_encryption(f"{KEY_ONE},{KEY_TWO}")
    assert encrypted.process_result_value(old_token, None) == "from old key"

    new_token = encrypted.process_bind_param("from new key", None)

    configure_encryption(KEY_ONE)
    assert encrypted.process_result_value(new_token, None) == "from new key"


def test_sensitive_names():

    assert _SENSITIVE_NAME_PARTS == (
        "password",
        "passwd",
        "secret",
        "token",
        "cookie",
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


def test_sensitive_name_detection_and_repr_redaction():

    assert is_sensitive_name("api_token")
    assert is_sensitive_name("Authorization")
    assert not is_sensitive_name("display_name")

    assert redact_by_name_value("password", "'secret'") == _REDACTED
    assert redact_by_name_value("display_name", "'Ada'") == "'Ada'"


def test_redact_value_shape_only_takes_str():

    assert _redact_value_shape(10) == 10


def test_redact_repr_redacts_bearer_token():
    assert redact_by_name_value("value", "Bearer abc123") == f"Bearer {_REDACTED}"


def test_redact_repr_redacts_jwt():
    value = "eyJhbGciOiJIUzI1NiJ9.payload.signature"

    assert redact_by_name_value("value", value) == _REDACTED


def test_redact_repr_redacts_aws_access_key():
    value = "AKIAIOSFODNN7EXAMPLE"

    assert redact_by_name_value("value", value) == _REDACTED


def test_redact_repr_redacts_openai_style_key():
    value = "sk-abcdefghijklmnopqrstuvwxyz"

    assert redact_by_name_value("value", value) == _REDACTED


def test_redact_repr_redacts_url_credentials():
    value = "postgresql://user:secret@example.com/db"

    assert redact_by_name_value("value", value) == (
        f"postgresql://user:{_REDACTED}@example.com/db"
    )


def test_redact_value_recurses_through_supported_containers():
    value = {
        "username": "ada",
        "password": "hidden",
        "nested": [
            {
                "api_key": "abc",
                "access_token": "Bearer secret-token",
                "value": "Bearer secret-token",
                "others": "eyJhbGciOiJIUzI1NiJ9.payload.signature",
            },
            (
                "visible",
                {
                    "secret_note": "nope",
                    "url": "https://user:password@example.com",
                },
            ),
        ],
        "set_value": {"ok", "public"},
        "frozenset_value": frozenset({"ok", "public"}),
    }

    redacted = _redact_value(value)

    assert redacted["username"] == "ada"
    assert redacted["password"] == _REDACTED

    assert redacted["nested"][0]["api_key"] == _REDACTED
    assert redacted["nested"][0]["access_token"] == _REDACTED
    assert redacted["nested"][0]["value"] == "Bearer " + _REDACTED
    assert redacted["nested"][0]["others"] == _REDACTED

    assert redacted["nested"][1][0] == "visible"
    assert redacted["nested"][1][1]["secret_note"] == _REDACTED
    assert redacted["nested"][1][1]["url"] == (
        "https://user:" + _REDACTED + "@example.com"
    )

    assert redacted["set_value"] == {"ok", "public"}
    assert redacted["frozenset_value"] == frozenset({"ok", "public"})


def test_redact_value_supports_exceptions():

    redacted = _redact_value(
        Exception({
            "info": {"name": "admin", "password": "admin123"},
            "api_key": "ajk_123",
        })
    )
    assert redacted == (
        {
            "info": {"name": "admin", "password": _REDACTED},
            "api_key": _REDACTED,
        },
    )


def test_redact_value_supports_pydantic_models():

    class Credentials(BaseModel):
        username: str
        api_token: str

    redacted = _redact_value(
        Credentials(username="ada", api_token="abc"),
    )

    assert redacted == {
        "username": "ada",
        "api_token": _REDACTED,
    }


def test_redact_value_supports_dataclasses():

    @dataclasses.dataclass
    class Credentials:
        username: str
        password: str

    redacted = _redact_value(
        Credentials(
            username="ada",
            password="secret",
        )
    )

    assert redacted == {
        "username": "ada",
        "password": _REDACTED,
    }


def test_redact_value_handles_circular_pydantic_serialization_reference():
    class Node(BaseModel):
        name: str
        child: Node | None = None

    root = Node(name="root")
    child = Node(name="child")

    root.child = child
    child.child = root

    redacted = _redact_value(root)

    assert redacted == {
        "name": "root",
        "child": {"name": "child", "child": "<circular reference>"},
    }


def test_redact_value_handles_circular_dataclass_reference():
    @dataclasses.dataclass
    class Node:
        name: str
        child: object = None

    node = Node("root")
    node.child = node

    redacted = _redact_value(node)

    assert redacted == {
        "name": "root",
        "child": "<circular reference>",
    }


def test_redact_value_handles_circular_dict_reference():
    value = {}
    value["name"] = "ada"
    value["self"] = value

    redacted = _redact_value(value)

    assert redacted == {
        "name": "ada",
        "self": "<circular reference>",
    }


def test_redact_value_handles_circular_list_reference():
    value = []
    value.append("ada")
    value.append(value)

    redacted = _redact_value(value)

    assert redacted == [
        "ada",
        "<circular reference>",
    ]


def test_redact_value_recurses_through_headers():
    headers = Headers(
        raw=[
            (b"host", b"example.com"),
            (b"authorization", b"Bearer secret-token"),
            (b"cookie", b"session=secret-session"),
            (b"user-agent", b"test-client"),
        ]
    )

    redacted = _redact_value(headers)

    assert redacted["host"] == "example.com"
    assert redacted["authorization"] == _REDACTED
    assert redacted["cookie"] == _REDACTED
    assert redacted["user-agent"] == "test-client"
