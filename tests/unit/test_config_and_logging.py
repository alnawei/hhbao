"""Unit tests for configuration, structured UTC logging, and token encryption."""

import json
import logging

import pytest

from app.config import Settings
from app.core.exceptions import ConfigurationError, ValidationError
from app.core.logging import REDACTED_VALUE, configure_logging, get_logger, redact_sensitive_fields
from app.core.security import TokenCipher, generate_encryption_key, verify_webhook_secret


def test_settings_defaults_and_utc_requirement() -> None:
    cfg = Settings(_env_file=None)
    assert cfg.default_timezone == "UTC"
    assert cfg.log_format == "json"
    assert cfg.bot_run_mode == "polling"

    with pytest.raises(ValueError, match="UTC"):
        Settings(_env_file=None, default_timezone="Asia/Taipei")


def test_redact_sensitive_fields_nested() -> None:
    event = {
        "event": "bot_register",
        "bot_token": "123456:SECRET_TOKEN",
        "encrypted_token": "gAAAAAB...",
        "nested": {
            "api_key": "abc",
            "password": "pw",
            "authorization": "Bearer xyz",
            "safe_field": "visible",
        },
        "items": [{"client_secret": "s1", "name": "ok"}],
    }
    redacted = redact_sensitive_fields(None, "info", event)
    assert redacted["bot_token"] == REDACTED_VALUE
    assert redacted["encrypted_token"] == REDACTED_VALUE
    assert redacted["nested"]["api_key"] == REDACTED_VALUE
    assert redacted["nested"]["password"] == REDACTED_VALUE
    assert redacted["nested"]["authorization"] == REDACTED_VALUE
    assert redacted["nested"]["safe_field"] == "visible"
    assert redacted["items"][0]["client_secret"] == REDACTED_VALUE
    assert redacted["items"][0]["name"] == "ok"


def test_structured_json_logging_outputs_utc_and_redacts(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO", "json")
    logger = get_logger("tests.logging")
    logger.info("sample_event", bot_token="PLAINTEXT_SHOULD_NOT_LEAK", count=3)

    captured = capsys.readouterr().out.strip()
    assert captured
    payload = json.loads(captured.splitlines()[-1])
    assert payload["event"] == "sample_event"
    assert payload["count"] == 3
    assert payload["bot_token"] == REDACTED_VALUE
    assert "PLAINTEXT_SHOULD_NOT_LEAK" not in captured
    assert payload["timestamp"].endswith("Z")
    logging.getLogger().handlers.clear()


def test_token_cipher_roundtrip_and_failure_modes() -> None:
    key = generate_encryption_key()
    cipher = TokenCipher(key)
    plaintext = "987654321:AAFakeTelegramBotTokenValue_12345"

    encrypted = cipher.encrypt(plaintext)
    assert encrypted != plaintext
    assert plaintext not in encrypted
    assert cipher.decrypt(encrypted) == plaintext

    other_cipher = TokenCipher(generate_encryption_key())
    with pytest.raises(ValidationError):
        other_cipher.decrypt(encrypted)

    with pytest.raises(ValidationError):
        cipher.decrypt("not-a-valid-fernet-token")

    with pytest.raises(ValidationError):
        cipher.encrypt("   ")

    with pytest.raises(ConfigurationError):
        TokenCipher("")

    with pytest.raises(ConfigurationError):
        TokenCipher("invalid-key")


def test_verify_webhook_secret() -> None:
    assert verify_webhook_secret("my-secret", "my-secret") is True
    assert verify_webhook_secret("my-secret", "wrong-secret") is False
    assert verify_webhook_secret("my-secret", None) is False
    assert verify_webhook_secret("", "") is False
