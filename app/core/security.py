"""Encryption helpers for Telegram Bot tokens and webhook verification."""

import hmac

from cryptography.fernet import Fernet, InvalidToken

from app.core.exceptions import ConfigurationError, ValidationError


def generate_encryption_key() -> str:
    """Generate a URL-safe base64-encoded 32-byte Fernet key."""
    return Fernet.generate_key().decode("utf-8")


class TokenCipher:
    """Encrypt and decrypt Telegram Bot tokens with a controlled Fernet key."""

    def __init__(self, key: str) -> None:
        if not key or not key.strip():
            raise ConfigurationError("TOKEN_ENCRYPTION_KEY must not be empty")
        try:
            self._fernet = Fernet(key.strip().encode("utf-8"))
        except (ValueError, TypeError) as exc:
            raise ConfigurationError("TOKEN_ENCRYPTION_KEY is not a valid Fernet key") from exc

    def encrypt(self, plaintext_token: str) -> str:
        """Encrypt a plaintext Bot token and return ciphertext string."""
        if not plaintext_token or not plaintext_token.strip():
            raise ValidationError("Bot token must not be empty")
        return self._fernet.encrypt(plaintext_token.strip().encode("utf-8")).decode("utf-8")

    def decrypt(self, encrypted_token: str) -> str:
        """Decrypt an encrypted Bot token ciphertext back to plaintext."""
        if not encrypted_token or not encrypted_token.strip():
            raise ValidationError("Encrypted token must not be empty")
        try:
            return self._fernet.decrypt(encrypted_token.strip().encode("utf-8")).decode("utf-8")
        except InvalidToken as exc:
            raise ValidationError("Encrypted token is invalid or corrupted") from exc


def verify_webhook_secret(expected: str, provided: str | None) -> bool:
    """Constant-time verification for Telegram webhook secret tokens."""
    if not expected or provided is None:
        return False
    return hmac.compare_digest(expected, provided)
