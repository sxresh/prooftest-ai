"""Small, explicit cryptographic helpers for authentication flows."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

_KEY_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_CSRF_PATTERN = re.compile(r"^v1\.([A-Za-z0-9_-]{1,32})\.([A-Za-z0-9_-]{43})$")
_CSRF_CONTEXT = b"prooftest-ai:csrf:v1\x00"


class SecurityConfigurationError(ValueError):
    """Raised when cryptographic key configuration is invalid."""


class VerifierDecryptionError(ValueError):
    """Raised when encrypted PKCE verifier data cannot be authenticated."""


def generate_token(nbytes: int = 32) -> str:
    """Return a URL-safe token generated from cryptographically random bytes."""
    if nbytes < 1:
        raise ValueError("nbytes must be positive")
    return secrets.token_urlsafe(nbytes)


def sha256_digest(value: str | bytes) -> bytes:
    """Return the SHA-256 digest of a token or byte string."""
    raw = value.encode("ascii") if isinstance(value, str) else value
    return hashlib.sha256(raw).digest()


def session_token_digest(token: str) -> bytes:
    """Validate the 32-byte URL-safe session-token format and return its SHA-256 hash."""
    try:
        encoded = token.encode("ascii")
        decoded = base64.b64decode(encoded + b"=", altchars=b"-_", validate=True)
    except (UnicodeEncodeError, ValueError):
        raise ValueError("Session token format is invalid") from None
    if len(encoded) != 43 or len(decoded) != 32:
        raise ValueError("Session token format is invalid")
    return hashlib.sha256(encoded).digest()


def constant_time_equal(left: str | bytes, right: str | bytes) -> bool:
    """Compare secret values without content-dependent early exit."""
    left_bytes = left.encode("ascii") if isinstance(left, str) else left
    right_bytes = right.encode("ascii") if isinstance(right, str) else right
    return hmac.compare_digest(left_bytes, right_bytes)


def _b64url_encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def generate_pkce_verifier() -> str:
    """Return a 43-character RFC 7636-compatible verifier with 32 random bytes."""
    return _b64url_encode(secrets.token_bytes(32))


def pkce_s256_challenge(verifier: str) -> str:
    """Return the PKCE S256 challenge for a verifier."""
    if not 43 <= len(verifier) <= 128 or not verifier.isascii():
        raise ValueError("PKCE verifier must contain 43 to 128 ASCII characters")
    if not re.fullmatch(r"[A-Za-z0-9._~-]+", verifier):
        raise ValueError("PKCE verifier contains unsupported characters")
    return _b64url_encode(hashlib.sha256(verifier.encode("ascii")).digest())


@dataclass(frozen=True)
class CSRFKeyRing:
    """Current HMAC key plus previous keys accepted until explicit expiry times."""

    current_key_id: str
    keys: Mapping[str, bytes] = field(repr=False)
    previous_valid_until: Mapping[str, datetime]

    def __post_init__(self) -> None:
        if self.current_key_id not in self.keys:
            raise SecurityConfigurationError("Current CSRF key ID is not configured")
        if not _KEY_ID_PATTERN.fullmatch(self.current_key_id):
            raise SecurityConfigurationError("CSRF key ID has an invalid format")
        if len(self.keys[self.current_key_id]) < 32:
            raise SecurityConfigurationError("CSRF HMAC keys must contain at least 32 bytes")
        for key_id, key in self.keys.items():
            if not _KEY_ID_PATTERN.fullmatch(key_id) or len(key) < 32:
                raise SecurityConfigurationError("CSRF key ring contains invalid key material")
        if set(self.previous_valid_until) - set(self.keys):
            raise SecurityConfigurationError("CSRF overlap references an unknown key ID")
        if self.current_key_id in self.previous_valid_until:
            raise SecurityConfigurationError("Current CSRF key cannot have an expiry")
        for expiry in self.previous_valid_until.values():
            if expiry.tzinfo is None or expiry.utcoffset() is None:
                raise SecurityConfigurationError("CSRF key overlap expiries must be timezone-aware")

    def active_key(self, key_id: str, now: datetime) -> bytes | None:
        key = self.keys.get(key_id)
        if key is None:
            return None
        if key_id == self.current_key_id:
            return key
        expiry = self.previous_valid_until.get(key_id)
        if expiry is None or now > expiry:
            return None
        return key


class CSRFTokenManager:
    """Derive and validate key-versioned CSRF tokens bound to a session cookie."""

    def __init__(self, key_ring: CSRFKeyRing) -> None:
        self._key_ring = key_ring

    def issue(self, session_token: str, *, key_id: str | None = None) -> str:
        session_token_digest(session_token)
        selected_id = key_id or self._key_ring.current_key_id
        key = self._key_ring.keys.get(selected_id)
        if key is None:
            raise SecurityConfigurationError("Requested CSRF key ID is not configured")
        message = _CSRF_CONTEXT + session_token.encode("ascii")
        mac = hmac.digest(key, message, "sha256")
        return f"v1.{selected_id}.{_b64url_encode(mac)}"

    def validate(self, session_token: str, presented: str, *, now: datetime) -> str | None:
        """Return the validated key ID, or None for malformed, expired, or invalid tokens."""
        match = _CSRF_PATTERN.fullmatch(presented)
        if match is None:
            return None
        try:
            session_token_digest(session_token)
        except ValueError:
            return None
        key_id, supplied_mac = match.groups()
        key = self._key_ring.active_key(key_id, now)
        if key is None:
            return None
        expected = self.issue(session_token, key_id=key_id).rsplit(".", 1)[1]
        return key_id if constant_time_equal(supplied_mac, expected) else None

    @property
    def current_key_id(self) -> str:
        return self._key_ring.current_key_id


class PKCEVerifierCipher:
    """Encrypt PKCE verifiers with Fernet and support an explicit decryption key ring."""

    def __init__(self, keys: Sequence[bytes], *, ttl_seconds: int = 600) -> None:
        if not keys or ttl_seconds < 1:
            raise SecurityConfigurationError("PKCE encryption keys and positive TTL are required")
        try:
            fernets = [Fernet(key) for key in keys]
        except (TypeError, ValueError):
            raise SecurityConfigurationError(
                "PKCE encryption key configuration is invalid"
            ) from None
        self._fernet = MultiFernet(fernets)
        self._ttl_seconds = ttl_seconds

    def encrypt(self, verifier: str) -> bytes:
        pkce_s256_challenge(verifier)
        return self._fernet.encrypt(verifier.encode("ascii"))

    def decrypt(self, ciphertext: bytes) -> str:
        try:
            plaintext = self._fernet.decrypt(ciphertext, ttl=self._ttl_seconds)
            verifier = plaintext.decode("ascii")
            pkce_s256_challenge(verifier)
            return verifier
        except (InvalidToken, TypeError, UnicodeDecodeError, ValueError):
            raise VerifierDecryptionError("Encrypted PKCE verifier is invalid or expired") from None
