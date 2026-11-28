"""Symmetric encryption utilities for OAuth refresh tokens and sensitive secrets at rest."""

from __future__ import annotations

from collections.abc import Sequence

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from app.core.config import Settings


class CryptoError(Exception):
    """Base error for cryptographic operations."""


class TokenEncryptionError(CryptoError):
    """Raised when encrypting a token fails."""


class TokenDecryptionError(CryptoError):
    """Raised when decrypting or rotating a ciphertext fails."""


def generate_fernet_key() -> str:
    """Generate a fresh URL-safe base64-encoded 32-byte Fernet key."""
    return Fernet.generate_key().decode("utf-8")


class TokenCipher:
    """Fernet/MultiFernet wrapper supporting seamless key rotation for OAuth tokens."""

    def __init__(self, keys: Sequence[str | bytes]) -> None:
        if not keys:
            raise CryptoError("TokenCipher requires at least one encryption key.")

        fernets: list[Fernet] = []
        for raw_key in keys:
            key_bytes = raw_key.encode("utf-8") if isinstance(raw_key, str) else raw_key
            try:
                fernets.append(Fernet(key_bytes))
            except Exception as exc:
                raise CryptoError("Invalid Fernet encryption key provided.") from exc

        self._fernet = MultiFernet(fernets)

    @classmethod
    def from_settings(cls, settings: Settings) -> TokenCipher:
        """Instantiate a TokenCipher from validated application settings."""
        return cls(settings.effective_oauth_keys)

    def encrypt(self, plaintext: str) -> str:
        """Encrypt a non-empty UTF-8 secret into a Fernet token string."""
        if not plaintext:
            raise TokenEncryptionError("Cannot encrypt an empty token.")
        token = self._fernet.encrypt(plaintext.encode("utf-8"))
        return token.decode("utf-8")

    def decrypt(self, ciphertext: str) -> str:
        """Decrypt a Fernet token string back to UTF-8 plaintext."""
        if not ciphertext:
            raise TokenDecryptionError("Cannot decrypt an empty ciphertext.")
        try:
            plaintext = self._fernet.decrypt(ciphertext.encode("utf-8"))
        except InvalidToken as exc:
            raise TokenDecryptionError(
                "Failed to decrypt token: invalid ciphertext or rotation key mismatch."
            ) from exc
        return plaintext.decode("utf-8")

    def rotate(self, ciphertext: str) -> str:
        """Re-encrypt an existing ciphertext under the current primary key."""
        if not ciphertext:
            raise TokenDecryptionError("Cannot rotate an empty ciphertext.")
        try:
            rotated = self._fernet.rotate(ciphertext.encode("utf-8"))
        except InvalidToken as exc:
            raise TokenDecryptionError(
                "Failed to rotate token: invalid ciphertext or key mismatch."
            ) from exc
        return rotated.decode("utf-8")
