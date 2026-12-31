"""Google OpenID Connect provider adapter with bounded HTTP and JWKS handling."""

from __future__ import annotations

import json
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx
import jwt

from backend.core.config import Settings
from backend.security.oidc_transactions import (
    ConsumedOIDCTransaction,
    OIDCTransactionCredentials,
    transaction_id_from_state,
)
from backend.security.tokens import constant_time_equal, pkce_s256_challenge, sha256_digest

DISCOVERY_URL = "https://accounts.google.com/.well-known/openid-configuration"
CANONICAL_ISSUER = "https://accounts.google.com"
LEGACY_ISSUER = "accounts.google.com"
AUTHORIZATION_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
JWKS_ENDPOINT = "https://www.googleapis.com/oauth2/v3/certs"
CLOCK_SKEW_SECONDS = 60
MAX_DISCOVERY_BYTES = 64 * 1024
MAX_JWKS_BYTES = 256 * 1024
MAX_TOKEN_RESPONSE_BYTES = 64 * 1024
MAX_ID_TOKEN_CHARS = 16 * 1024
MAX_JWKS_CACHE_SECONDS = 60 * 60
DEFAULT_JWKS_CACHE_SECONDS = 5 * 60
# Suppress repeat fetches for a missing key briefly without delaying key rotation indefinitely.
UNKNOWN_KID_COOLDOWN_SECONDS = 30
MAX_NEGATIVE_KID_CACHE_ENTRIES = 256
_AUTH_URL_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}\Z")
_ALLOWED_ISSUERS = {CANONICAL_ISSUER, LEGACY_ISSUER}
_REQUIRED_ID_TOKEN_CLAIMS = ["iss", "sub", "aud", "exp", "iat", "nonce"]


class GoogleOIDCError(RuntimeError):
    """Safe provider failure that never includes response or credential contents."""


class GoogleOIDCConfigurationError(ValueError):
    """Missing or invalid non-secret Google OIDC configuration."""


@dataclass(frozen=True)
class VerifiedGoogleIdentity:
    """Minimal identity returned after complete ID-token verification."""

    issuer: str
    subject: str
    name: str = ""
    email: str = ""


@dataclass(frozen=True)
class _Discovery:
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str


class GoogleOIDCProvider:
    """Small Google OIDC adapter; it does not create or consume transactions."""

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
        monotonic: Any = time.monotonic,
    ) -> None:
        client_id, client_secret, redirect_uri = self.validate_settings(settings)

        self._client_id = client_id
        self._client_secret = client_secret
        self._redirect_uri = redirect_uri
        self._client = httpx.Client(
            timeout=httpx.Timeout(connect=2.0, read=3.0, write=3.0, pool=1.0),
            verify=True,
            follow_redirects=False,
            trust_env=False,
            transport=transport or httpx.HTTPTransport(retries=0),
        )
        self._monotonic = monotonic
        self._discovery: _Discovery | None = None
        self._discovery_lock = threading.Lock()
        self._jwks_lock = threading.Lock()
        self._jwks_by_kid: dict[str, Any] = {}
        self._jwks_expires_at = 0.0
        self._jwks_generation = 0
        self._jwks_successful_generation = 0
        self._negative_kid_cache: OrderedDict[str, float] = OrderedDict()

    @classmethod
    def validate_settings(cls, settings: Settings) -> tuple[str, str, str]:
        """Validate required Google OIDC values without creating a client or doing I/O."""
        client_id = settings.google_oidc_client_id
        client_secret = settings.google_oidc_client_secret
        redirect_uri = settings.google_oidc_redirect_uri
        if not isinstance(client_id, str) or not client_id.strip():
            raise GoogleOIDCConfigurationError("Google OIDC client configuration is incomplete")
        if not isinstance(client_secret, str) or not client_secret.strip():
            raise GoogleOIDCConfigurationError("Google OIDC client configuration is incomplete")
        if not isinstance(redirect_uri, str) or not cls._valid_redirect_uri(redirect_uri):
            raise GoogleOIDCConfigurationError("Google OIDC redirect URI is invalid")
        return client_id, client_secret, redirect_uri

    def close(self) -> None:
        """Close the internally-created HTTP client, if any."""
        self._client.close()

    def __enter__(self) -> GoogleOIDCProvider:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def build_authorization_url(self, credentials: OIDCTransactionCredentials) -> str:
        """Build a code-flow URL from the existing transaction's one-time values."""
        if (
            transaction_id_from_state(credentials.state) != credentials.transaction_id
            or not _AUTH_URL_TOKEN.fullmatch(credentials.nonce)
            or not _AUTH_URL_TOKEN.fullmatch(credentials.pkce_challenge)
        ):
            raise GoogleOIDCError("OIDC authorization transaction is invalid")
        discovery = self._get_discovery()
        parameters = {
            "client_id": self._client_id,
            "redirect_uri": self._redirect_uri,
            "response_type": "code",
            "scope": "openid email profile",
            "state": credentials.state,
            "nonce": credentials.nonce,
            "code_challenge": credentials.pkce_challenge,
            "code_challenge_method": "S256",
        }
        return f"{discovery.authorization_endpoint}?{urlencode(parameters)}"

    def exchange_code_and_verify_identity(
        self, code: str, transaction: ConsumedOIDCTransaction
    ) -> VerifiedGoogleIdentity:
        """Exchange one code using the consumed verifier, then verify the ID token."""
        if not isinstance(code, str) or not code or len(code) > 4096:
            raise GoogleOIDCError("Google authorization response is invalid")
        try:
            pkce_s256_challenge(transaction.pkce_verifier)
        except (UnicodeEncodeError, TypeError, ValueError):
            raise GoogleOIDCError("OIDC transaction is invalid") from None

        discovery = self._get_discovery()
        token_payload = self._request_json(
            "POST",
            discovery.token_endpoint,
            max_bytes=MAX_TOKEN_RESPONSE_BYTES,
            data={
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "code": code,
                "code_verifier": transaction.pkce_verifier,
                "grant_type": "authorization_code",
                "redirect_uri": self._redirect_uri,
            },
        )
        id_token = token_payload.get("id_token")
        if not isinstance(id_token, str) or not id_token or len(id_token) > MAX_ID_TOKEN_CHARS:
            raise GoogleOIDCError("Google token response is invalid")
        return self._verify_id_token(id_token, transaction.nonce_hash)

    def _verify_id_token(
        self, encoded_token: str, expected_nonce_hash: bytes
    ) -> VerifiedGoogleIdentity:
        discovery = self._get_discovery()
        try:
            header = jwt.get_unverified_header(encoded_token)
        except (jwt.InvalidTokenError, TypeError, ValueError):
            raise GoogleOIDCError("Google identity token is invalid") from None
        if (
            header.get("alg") != "RS256"
            or not isinstance(header.get("kid"), str)
            or not header["kid"]
            or len(header["kid"]) > 256
            or "jku" in header
            or "x5u" in header
        ):
            raise GoogleOIDCError("Google identity token is invalid")

        key = self._key_for_kid(header["kid"], discovery)
        try:
            claims = jwt.decode(
                encoded_token,
                key=key,
                algorithms=["RS256"],
                audience=self._client_id,
                leeway=CLOCK_SKEW_SECONDS,
                options={"require": _REQUIRED_ID_TOKEN_CLAIMS},
            )
        except jwt.InvalidTokenError:
            raise GoogleOIDCError("Google identity token is invalid") from None

        issuer = claims.get("iss")
        subject = claims.get("sub")
        audience = claims.get("aud")
        authorized_party = claims.get("azp")
        nonce = claims.get("nonce")
        if (
            not isinstance(issuer, str)
            or issuer not in _ALLOWED_ISSUERS
            or not isinstance(subject, str)
            or not subject
            or len(subject) > 255
            or not subject.isascii()
            or not isinstance(nonce, str)
            or len(nonce) > 256
            or (authorized_party is not None and not isinstance(authorized_party, str))
        ):
            raise GoogleOIDCError("Google identity token is invalid")
        audience_values = [audience] if isinstance(audience, str) else audience
        if (
            not isinstance(audience_values, list)
            or not audience_values
            or any(not isinstance(value, str) for value in audience_values)
            or self._client_id not in audience_values
        ):
            raise GoogleOIDCError("Google identity token is invalid")
        if (len(audience_values) > 1 and authorized_party != self._client_id) or (
            authorized_party is not None and authorized_party != self._client_id
        ):
            raise GoogleOIDCError("Google identity token is invalid")
        try:
            received_nonce_hash = sha256_digest(nonce)
        except (UnicodeEncodeError, TypeError):
            raise GoogleOIDCError("Google identity token is invalid") from None
        if not constant_time_equal(received_nonce_hash, expected_nonce_hash):
            raise GoogleOIDCError("Google identity token is invalid")
        name = claims.get("name")
        email = claims.get("email")
        return VerifiedGoogleIdentity(
            issuer=CANONICAL_ISSUER,
            subject=subject,
            name=name.strip()
            if isinstance(name, str) and name.isprintable() and len(name) <= 100
            else "",
            email=email
            if claims.get("email_verified") is True
            and isinstance(email, str)
            and email.isprintable()
            and "@" in email
            and len(email) <= 254
            else "",
        )

    def _get_discovery(self) -> _Discovery:
        if self._discovery is not None:
            return self._discovery
        with self._discovery_lock:
            if self._discovery is not None:
                return self._discovery
            payload = self._request_json("GET", DISCOVERY_URL, max_bytes=MAX_DISCOVERY_BYTES)
            if payload.get("issuer") != CANONICAL_ISSUER:
                raise GoogleOIDCError("Google provider metadata is invalid")
            authorization_endpoint = payload.get("authorization_endpoint")
            token_endpoint = payload.get("token_endpoint")
            jwks_uri = payload.get("jwks_uri")
            if (
                not self._is_google_endpoint(authorization_endpoint, "accounts.google.com")
                or not self._is_google_endpoint(token_endpoint, "oauth2.googleapis.com")
                or not self._is_google_endpoint(jwks_uri, "www.googleapis.com")
                or not self._has_value(payload, "response_types_supported", "code")
                or not self._has_value(payload, "scopes_supported", "openid")
                or not self._has_value(payload, "id_token_signing_alg_values_supported", "RS256")
                or not self._has_value(payload, "code_challenge_methods_supported", "S256")
                or not self._has_value(
                    payload, "token_endpoint_auth_methods_supported", "client_secret_post"
                )
            ):
                raise GoogleOIDCError("Google provider metadata is invalid")
            self._discovery = _Discovery(
                issuer=CANONICAL_ISSUER,
                authorization_endpoint=authorization_endpoint,
                token_endpoint=token_endpoint,
                jwks_uri=jwks_uri,
            )
            return self._discovery

    def _key_for_kid(self, kid: str, discovery: _Discovery) -> Any:
        generation = self._jwks_generation
        if self._monotonic() < self._jwks_expires_at:
            key = self._jwks_by_kid.get(kid)
            if key is not None:
                return key
        with self._jwks_lock:
            if self._jwks_generation != generation:
                if self._monotonic() < self._jwks_expires_at:
                    key = self._jwks_by_kid.get(kid)
                    if key is not None:
                        return key
                if self._jwks_successful_generation == self._jwks_generation:
                    self._remember_unknown_kid(kid, self._monotonic())
                raise GoogleOIDCError("Google signing key is unavailable")
            now = self._monotonic()
            cache_is_fresh = now < self._jwks_expires_at
            if cache_is_fresh and self._unknown_kid_is_cached(kid, now):
                raise GoogleOIDCError("Google signing key is unavailable")
            if not cache_is_fresh or kid not in self._jwks_by_kid:
                try:
                    payload, headers = self._request_json_with_headers(
                        "GET", discovery.jwks_uri, max_bytes=MAX_JWKS_BYTES
                    )
                    refreshed_keys = self._parse_jwks(payload)
                except GoogleOIDCError:
                    self._jwks_generation += 1
                    raise
                cache_lifetime = self._cache_lifetime(headers)
                self._jwks_by_kid = refreshed_keys if cache_lifetime else {}
                self._jwks_expires_at = self._monotonic() + cache_lifetime
                self._jwks_generation += 1
                self._jwks_successful_generation = self._jwks_generation
                key = refreshed_keys.get(kid)
                if key is None:
                    self._remember_unknown_kid(kid, self._monotonic())
                else:
                    self._negative_kid_cache.pop(kid, None)
            else:
                key = self._jwks_by_kid.get(kid)
            if key is None:
                raise GoogleOIDCError("Google signing key is unavailable")
            return key

    def _unknown_kid_is_cached(self, kid: str, now: float) -> bool:
        expires_at = self._negative_kid_cache.get(kid)
        if expires_at is None:
            return False
        if now < expires_at:
            self._negative_kid_cache.move_to_end(kid)
            return True
        del self._negative_kid_cache[kid]
        return False

    def _remember_unknown_kid(self, kid: str, now: float) -> None:
        self._negative_kid_cache[kid] = now + UNKNOWN_KID_COOLDOWN_SECONDS
        self._negative_kid_cache.move_to_end(kid)
        while len(self._negative_kid_cache) > MAX_NEGATIVE_KID_CACHE_ENTRIES:
            self._negative_kid_cache.popitem(last=False)

    @staticmethod
    def _parse_jwks(payload: dict[str, Any]) -> dict[str, Any]:
        keys = payload.get("keys")
        if not isinstance(keys, list) or not keys or len(keys) > 100:
            raise GoogleOIDCError("Google signing keys are invalid")
        parsed: dict[str, Any] = {}
        try:
            for item in keys:
                if not isinstance(item, dict):
                    raise ValueError
                kid = item.get("kid")
                if (
                    not isinstance(kid, str)
                    or not kid
                    or len(kid) > 256
                    or kid in parsed
                    or item.get("kty") != "RSA"
                    or item.get("use") not in (None, "sig")
                    or item.get("alg") not in (None, "RS256")
                ):
                    raise ValueError
                key = jwt.PyJWK.from_dict(item, algorithm="RS256").key
                if not 2048 <= key.key_size <= 8192:
                    raise ValueError
                parsed[kid] = key
        except (ValueError, TypeError, jwt.PyJWTError):
            raise GoogleOIDCError("Google signing keys are invalid") from None
        return parsed

    def _request_json(
        self,
        method: str,
        url: str,
        *,
        max_bytes: int,
        data: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        payload, _ = self._request_json_with_headers(method, url, max_bytes=max_bytes, data=data)
        return payload

    def _request_json_with_headers(
        self,
        method: str,
        url: str,
        *,
        max_bytes: int,
        data: dict[str, str] | None = None,
    ) -> tuple[dict[str, Any], httpx.Headers]:
        try:
            with self._client.stream(
                method,
                url,
                data=data,
                headers={"Accept": "application/json"},
            ) as response:
                if response.status_code != 200:
                    raise GoogleOIDCError("Google provider request failed")
                if response.headers.get("content-type", "").split(";", 1)[0].strip().lower() != (
                    "application/json"
                ):
                    raise GoogleOIDCError("Google provider response is invalid")
                declared_length = response.headers.get("content-length")
                if declared_length is not None:
                    try:
                        if int(declared_length) > max_bytes:
                            raise GoogleOIDCError("Google provider response is too large")
                    except ValueError:
                        raise GoogleOIDCError("Google provider response is invalid") from None
                body = bytearray()
                for chunk in response.iter_bytes():
                    if len(body) + len(chunk) > max_bytes:
                        raise GoogleOIDCError("Google provider response is too large")
                    body.extend(chunk)
                payload = json.loads(body)
                if not isinstance(payload, dict):
                    raise GoogleOIDCError("Google provider response is invalid")
                return payload, response.headers
        except GoogleOIDCError:
            raise
        except (httpx.HTTPError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
            raise GoogleOIDCError("Google provider request failed safely") from None

    @staticmethod
    def _cache_lifetime(headers: httpx.Headers) -> int:
        cache_control = headers.get("cache-control", "")
        directives = {part.strip().lower() for part in cache_control.split(",")}
        if "no-store" in directives or "no-cache" in directives:
            return 0
        max_age: int | None = None
        for directive in directives:
            if directive.startswith("max-age="):
                try:
                    max_age = max(0, int(directive.partition("=")[2].strip('"')))
                except ValueError:
                    max_age = 0
                break
        if max_age is None:
            expires = headers.get("expires")
            if expires:
                try:
                    expiration = parsedate_to_datetime(expires)
                    date_value = headers.get("date")
                    base = parsedate_to_datetime(date_value) if date_value else datetime.now(UTC)
                    max_age = max(0, int((expiration - base).total_seconds()))
                except (TypeError, ValueError, OverflowError):
                    max_age = None
        if max_age is None:
            max_age = DEFAULT_JWKS_CACHE_SECONDS
        age = headers.get("age")
        if age is not None:
            try:
                max_age = max(0, max_age - int(age))
            except ValueError:
                max_age = 0
        return min(max_age, MAX_JWKS_CACHE_SECONDS)

    @staticmethod
    def _valid_redirect_uri(value: str) -> bool:
        try:
            parsed = urlsplit(value)
            return (
                parsed.scheme in {"https", "http"}
                and bool(parsed.hostname)
                and parsed.username is None
                and parsed.password is None
                and not parsed.fragment
                and (parsed.scheme == "https" or parsed.hostname in {"localhost", "127.0.0.1"})
            )
        except ValueError:
            return False

    @staticmethod
    def _is_google_endpoint(value: Any, expected_host: str) -> bool:
        if not isinstance(value, str):
            return False
        try:
            parsed = urlsplit(value)
            return (
                parsed.scheme == "https"
                and parsed.hostname == expected_host
                and parsed.port in (None, 443)
                and parsed.username is None
                and parsed.password is None
                and bool(parsed.path)
                and not parsed.query
                and not parsed.fragment
            )
        except ValueError:
            return False

    @staticmethod
    def _has_value(payload: dict[str, Any], field: str, expected: str) -> bool:
        values = payload.get(field)
        return isinstance(values, list) and expected in values
