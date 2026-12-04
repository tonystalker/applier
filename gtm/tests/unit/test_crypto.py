"""Unit tests for Fernet OAuth token encryption, key rotation, and HMAC verification."""

from __future__ import annotations

import hashlib
import hmac

import pytest

from app.core.config import Settings
from app.core.crypto import (
    CryptoError,
    TokenCipher,
    TokenDecryptionError,
    TokenEncryptionError,
    generate_fernet_key,
)
from app.core.security import verify_hmac_sha256


def test_encrypt_decrypt_roundtrip(test_settings: Settings) -> None:
    """TokenCipher round-trips arbitrary UTF-8 refresh tokens."""
    cipher = TokenCipher.from_settings(test_settings)
    raw_token = "1//0gRefreshTokenWithSpecialChars+=/🚀"

    encrypted = cipher.encrypt(raw_token)
    assert encrypted != raw_token
    assert cipher.decrypt(encrypted) == raw_token


def test_empty_inputs_raise_explicit_errors(test_settings: Settings) -> None:
    """Empty plaintext/ciphertext and empty key lists raise typed CryptoError subclasses."""
    with pytest.raises(CryptoError):
        TokenCipher([])

    cipher = TokenCipher.from_settings(test_settings)
    with pytest.raises(TokenEncryptionError):
        cipher.encrypt("")
    with pytest.raises(TokenDecryptionError):
        cipher.decrypt("")


def test_tampered_ciphertext_fails_decryption(test_settings: Settings) -> None:
    """Tampering or wrong-key decryption fails cleanly."""
    cipher = TokenCipher.from_settings(test_settings)
    other_cipher = TokenCipher([generate_fernet_key()])

    encrypted = cipher.encrypt("ya29.secret-refresh-token")
    with pytest.raises(TokenDecryptionError):
        other_cipher.decrypt(encrypted)

    tampered = encrypted[:-4] + "AAAA"
    with pytest.raises(TokenDecryptionError):
        cipher.decrypt(tampered)


def test_multi_fernet_key_rotation() -> None:
    """Cipher with [new, old] decrypts old tokens and rotates them to new-only."""
    old_key = generate_fernet_key()
    new_key = generate_fernet_key()

    old_cipher = TokenCipher([old_key])
    legacy_ciphertext = old_cipher.encrypt("refresh_token_v1")

    rotating_cipher = TokenCipher([new_key, old_key])
    assert rotating_cipher.decrypt(legacy_ciphertext) == "refresh_token_v1"

    rotated_ciphertext = rotating_cipher.rotate(legacy_ciphertext)
    new_only_cipher = TokenCipher([new_key])
    assert new_only_cipher.decrypt(rotated_ciphertext) == "refresh_token_v1"

    with pytest.raises(TokenDecryptionError):
        old_cipher.decrypt(rotated_ciphertext)


def test_verify_hmac_sha256() -> None:
    """Constant-time HMAC verifier handles prefixed and unprefixed signatures."""
    secret = "whsec_test_secret"
    payload = b'{"event":"test"}'
    hex_digest = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()

    assert verify_hmac_sha256(secret, payload, hex_digest) is True
    assert verify_hmac_sha256(secret, payload, f"v0={hex_digest}", prefix="v0=") is True
    assert verify_hmac_sha256(secret, payload, "v0=deadbeef", prefix="v0=") is False
    assert verify_hmac_sha256("", payload, hex_digest) is False
    assert verify_hmac_sha256(secret, payload, "") is False
