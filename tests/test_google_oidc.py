"""Deterministic security tests for the Google OIDC provider adapter."""

from __future__ import annotations

import base64
import json
import threading
import time
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from backend.core import config as core_config
from backend.core.config import Settings
from backend.security.google_oidc import (
    AUTHORIZATION_ENDPOINT,
    CANONICAL_ISSUER,
    DISCOVERY_URL,
    JWKS_ENDPOINT,
    MAX_DISCOVERY_BYTES,
    MAX_ID_TOKEN_CHARS,
    MAX_JWKS_BYTES,
    MAX_JWKS_CACHE_SECONDS,
    MAX_NEGATIVE_KID_CACHE_ENTRIES,
    MAX_TOKEN_RESPONSE_BYTES,
    TOKEN_ENDPOINT,
    UNKNOWN_KID_COOLDOWN_SECONDS,
    GoogleOIDCConfigurationError,
    GoogleOIDCError,
    GoogleOIDCProvider,
)
from backend.security.oidc_transactions import (
    ConsumedOIDCTransaction,
    OIDCTransactionCredentials,
)
from backend.security.tokens import generate_pkce_verifier, generate_token, sha256_digest

CLIENT_ID = "test-client.apps.googleusercontent.com"
CLIENT_SECRET = "test-client-secret"
REDIRECT_URI = "https://app.example.test/auth/callback"
KID = "test-key-1"


def _b64url_integer(value: int) -> str:
    raw = value.to_bytes((value.bit_length() + 7) // 8, "big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


@pytest.fixture(scope="module")
def signing_keys():
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    numbers = private_key.public_key().public_numbers()
    public_jwk = {
        "kty": "RSA",
        "kid": KID,
        "use": "sig",
        "alg": "RS256",
        "n": _b64url_integer(numbers.n),
        "e": _b64url_integer(numbers.e),
    }
    return private_key, public_jwk


def _settings(**overrides) -> Settings:
    values = {
        "google_oidc_client_id": CLIENT_ID,
        "google_oidc_client_secret": CLIENT_SECRET,
        "google_oidc_redirect_uri": REDIRECT_URI,
    }
    values.update(overrides)
    return Settings(**values)


def _discovery(**overrides) -> dict[str, object]:
    document: dict[str, object] = {
        "issuer": CANONICAL_ISSUER,
        "authorization_endpoint": AUTHORIZATION_ENDPOINT,
        "token_endpoint": TOKEN_ENDPOINT,
        "jwks_uri": JWKS_ENDPOINT,
        "response_types_supported": ["code"],
        "scopes_supported": ["openid", "email", "profile"],
        "id_token_signing_alg_values_supported": ["RS256"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["client_secret_post", "client_secret_basic"],
    }
    document.update(overrides)
    return document


def _token(private_key, *, nonce: str, **overrides) -> str:
    now = datetime.now(UTC)
    claims: dict[str, object] = {
        "iss": CANONICAL_ISSUER,
        "sub": "google-subject-123",
        "aud": CLIENT_ID,
        "exp": now + timedelta(minutes=5),
        "iat": now,
        "nonce": nonce,
    }
    claims.update(overrides)
    return jwt.encode(claims, private_key, algorithm="RS256", headers={"kid": KID})


def _token_with_kid(private_key, *, nonce: str, kid: str) -> str:
    now = datetime.now(UTC)
    claims = {
        "iss": CANONICAL_ISSUER,
        "sub": "unknown-key-subject",
        "aud": CLIENT_ID,
        "exp": now + timedelta(minutes=5),
        "iat": now,
        "nonce": nonce,
    }
    return jwt.encode(claims, private_key, algorithm="RS256", headers={"kid": kid})


def _synchronized_clock(clock, participants: int):
    barrier = threading.Barrier(participants)
    lock = threading.Lock()
    state = {"enabled": False, "calls": 0}

    def monotonic() -> float:
        wait_for_peers = False
        with lock:
            if state["enabled"] and state["calls"] < participants:
                state["calls"] += 1
                wait_for_peers = True
        if wait_for_peers:
            barrier.wait(timeout=3)
        return clock[0]

    def synchronize_next_calls() -> None:
        state["enabled"] = True

    return monotonic, synchronize_next_calls


def _make_provider(handler, *, monotonic=time.monotonic, settings=None):
    return GoogleOIDCProvider(
        settings or _settings(),
        transport=httpx.MockTransport(handler),
        monotonic=monotonic,
    )


def _base_handler(jwk, *, discovery=None, token_response=None, calls=None):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url == httpx.URL(DISCOVERY_URL):
            return httpx.Response(200, json=discovery or _discovery())
        if request.url == httpx.URL(JWKS_ENDPOINT):
            if calls is not None:
                calls["jwks"] = calls.get("jwks", 0) + 1
            return httpx.Response(
                200,
                json={"keys": jwk if isinstance(jwk, list) else [jwk]},
                headers={"Cache-Control": "public, max-age=300"},
            )
        if request.url == httpx.URL(TOKEN_ENDPOINT):
            if token_response is None:
                return httpx.Response(400, json={"error": "unexpected_token_request"})
            return httpx.Response(200, json=token_response(request))
        return httpx.Response(404)

    return handler


def _credentials() -> OIDCTransactionCredentials:
    transaction_id = uuid4()
    return OIDCTransactionCredentials(
        transaction_id=transaction_id,
        state=f"{transaction_id.hex}.{generate_token(32)}",
        nonce=generate_token(32),
        browser_binding_cookie_name=f"__Host-oidc_txn_{transaction_id.hex}",
        browser_binding_value=generate_token(32),
        pkce_challenge="C" * 43,
        expires_at=datetime.now(UTC) + timedelta(minutes=10),
    )


def _consumed(nonce: str, verifier: str | None = None) -> ConsumedOIDCTransaction:
    return ConsumedOIDCTransaction(
        transaction_id=uuid4(),
        nonce_hash=sha256_digest(nonce),
        pkce_verifier=verifier or generate_pkce_verifier(),
        consumed_at=datetime.now(UTC),
    )


def test_authorization_url_uses_only_transaction_values_and_profile_scopes(signing_keys):
    provider = _make_provider(_base_handler(signing_keys[1]))
    credentials = _credentials()

    result = provider.build_authorization_url(credentials)

    parsed = urlsplit(result)
    parameters = parse_qs(parsed.query)
    assert f"{parsed.scheme}://{parsed.netloc}{parsed.path}" == AUTHORIZATION_ENDPOINT
    assert parameters == {
        "client_id": [CLIENT_ID],
        "redirect_uri": [REDIRECT_URI],
        "response_type": ["code"],
        "scope": ["openid email profile"],
        "state": [credentials.state],
        "nonce": [credentials.nonce],
        "code_challenge": [credentials.pkce_challenge],
        "code_challenge_method": ["S256"],
    }
    assert credentials.browser_binding_value not in result
    assert CLIENT_SECRET not in result


@pytest.mark.parametrize(
    "field,value",
    [
        ("issuer", "https://attacker.example"),
        ("authorization_endpoint", "https://attacker.example/auth"),
        ("authorization_endpoint", "http://accounts.google.com/auth"),
        ("token_endpoint", "https://accounts.google.com/token"),
        ("jwks_uri", "https://oauth2.googleapis.com/certs"),
        ("code_challenge_methods_supported", ["plain"]),
        ("id_token_signing_alg_values_supported", ["HS256"]),
        ("token_endpoint_auth_methods_supported", ["client_secret_basic"]),
        ("scopes_supported", ["email", "profile"]),
    ],
)
def test_discovery_rejects_wrong_metadata(field, value, signing_keys):
    provider = _make_provider(
        _base_handler(signing_keys[1], discovery=_discovery(**{field: value}))
    )

    with pytest.raises(GoogleOIDCError):
        provider.build_authorization_url(_credentials())


def test_discovery_rejects_oversized_document(signing_keys):
    oversized = _discovery(extra="x" * MAX_DISCOVERY_BYTES)

    def handler(request):
        if request.url == httpx.URL(DISCOVERY_URL):
            return httpx.Response(200, json=oversized)
        return httpx.Response(404)

    provider = _make_provider(handler)
    with pytest.raises(GoogleOIDCError, match="too large"):
        provider.build_authorization_url(_credentials())


def test_token_exchange_uses_form_post_and_returns_minimal_identity(signing_keys):
    private_key, jwk = signing_keys
    nonce = generate_token(32)
    signed_token = _token(private_key, nonce=nonce, iss="accounts.google.com")
    seen: dict[str, str] = {}

    def token_response(request):
        seen["content_type"] = request.headers["content-type"]
        seen["url_query"] = request.url.query.decode("ascii")
        form = parse_qs(request.content.decode("ascii"))
        seen.update({name: values[0] for name, values in form.items()})
        return {"id_token": signed_token, "access_token": "not-returned"}

    provider = _make_provider(
        _base_handler(jwk, token_response=token_response),
    )
    transaction = _consumed(nonce)

    identity = provider.exchange_code_and_verify_identity("authorization-code", transaction)

    assert identity.issuer == CANONICAL_ISSUER
    assert identity.subject == "google-subject-123"
    assert set(identity.__dict__) == {"issuer", "subject", "name", "email"}
    assert seen["content_type"].startswith("application/x-www-form-urlencoded")
    assert seen["url_query"] == ""
    assert seen["client_id"] == CLIENT_ID
    assert seen["client_secret"] == CLIENT_SECRET
    assert seen["code"] == "authorization-code"
    assert seen["code_verifier"] == transaction.pkce_verifier
    assert seen["grant_type"] == "authorization_code"
    assert seen["redirect_uri"] == REDIRECT_URI


@pytest.mark.parametrize(
    "claim_changes",
    [
        {"iss": "https://attacker.example"},
        {"aud": "another-client"},
        {"aud": [CLIENT_ID, "another-client"]},
        {"aud": [CLIENT_ID, "another-client"], "azp": "another-client"},
        {"azp": "another-client"},
        {"exp": datetime.now(UTC) - timedelta(minutes=5)},
        {"iat": datetime.now(UTC) + timedelta(minutes=5)},
        {"nonce": "wrong-nonce"},
        {"sub": ""},
        {"sub": "x" * 256},
        {"sub": "\u2603"},
        {"iss": [CANONICAL_ISSUER]},
    ],
)
def test_id_token_rejects_invalid_claims(claim_changes, signing_keys):
    private_key, jwk = signing_keys
    nonce = generate_token(32)
    changes = dict(claim_changes)
    token_nonce = changes.pop("nonce", nonce)
    if isinstance(changes.get("iss"), list):
        header = {"alg": "RS256", "kid": KID, "typ": "JWT"}
        now = datetime.now(UTC)
        payload = {
            "iss": changes["iss"],
            "sub": "google-subject-123",
            "aud": CLIENT_ID,
            "exp": int((now + timedelta(minutes=5)).timestamp()),
            "iat": int(now.timestamp()),
            "nonce": nonce,
        }
        signing_input = ".".join(
            base64.urlsafe_b64encode(json.dumps(part, separators=(",", ":")).encode())
            .rstrip(b"=")
            .decode("ascii")
            for part in (header, payload)
        )
        signature = private_key.sign(
            signing_input.encode("ascii"), padding.PKCS1v15(), hashes.SHA256()
        )
        signed_token = (
            f"{signing_input}.{base64.urlsafe_b64encode(signature).rstrip(b'=').decode('ascii')}"
        )
    else:
        signed_token = _token(private_key, nonce=token_nonce, **changes)
    provider = _make_provider(_base_handler(jwk))

    with pytest.raises(GoogleOIDCError):
        provider._verify_id_token(signed_token, sha256_digest(nonce))


def test_id_token_rejects_bad_signature_and_unknown_kid(signing_keys):
    private_key, jwk = signing_keys
    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    nonce = generate_token(32)
    bad_signature_token = _token(other_key, nonce=nonce)
    provider = _make_provider(_base_handler(jwk))

    with pytest.raises(GoogleOIDCError):
        provider._verify_id_token(bad_signature_token, sha256_digest(nonce))

    unknown_kid_token = jwt.encode(
        {
            "iss": CANONICAL_ISSUER,
            "sub": "subject",
            "aud": CLIENT_ID,
            "exp": datetime.now(UTC) + timedelta(minutes=5),
            "iat": datetime.now(UTC),
            "nonce": nonce,
        },
        private_key,
        algorithm="RS256",
        headers={"kid": "unknown-key"},
    )
    calls: dict[str, int] = {}
    provider = _make_provider(_base_handler(jwk, calls=calls))
    with pytest.raises(GoogleOIDCError):
        provider._verify_id_token(unknown_kid_token, sha256_digest(nonce))
    assert calls["jwks"] == 1


def test_id_token_requires_subject_claim(signing_keys):
    private_key, jwk = signing_keys
    nonce = generate_token(32)
    now = datetime.now(UTC)
    claims = {
        "iss": CANONICAL_ISSUER,
        "aud": CLIENT_ID,
        "exp": now + timedelta(minutes=5),
        "iat": now,
        "nonce": nonce,
    }
    encoded = jwt.encode(claims, private_key, algorithm="RS256", headers={"kid": KID})
    provider = _make_provider(_base_handler(jwk))

    with pytest.raises(GoogleOIDCError):
        provider._verify_id_token(encoded, sha256_digest(nonce))


def test_id_token_requires_nonce_claim(signing_keys):
    private_key, jwk = signing_keys
    now = datetime.now(UTC)
    claims = {
        "iss": CANONICAL_ISSUER,
        "sub": "subject",
        "aud": CLIENT_ID,
        "exp": now + timedelta(minutes=5),
        "iat": now,
    }
    encoded = jwt.encode(claims, private_key, algorithm="RS256", headers={"kid": KID})
    provider = _make_provider(_base_handler(jwk))

    with pytest.raises(GoogleOIDCError):
        provider._verify_id_token(encoded, sha256_digest(generate_token(32)))


def test_id_token_rejects_non_rs256_and_token_key_urls(signing_keys):
    private_key, jwk = signing_keys
    nonce = generate_token(32)
    provider = _make_provider(_base_handler(jwk))
    payload = {
        "iss": CANONICAL_ISSUER,
        "sub": "subject",
        "aud": CLIENT_ID,
        "exp": datetime.now(UTC) + timedelta(minutes=5),
        "iat": datetime.now(UTC),
        "nonce": nonce,
    }
    hs_token = jwt.encode(
        payload, "test-only-hmac-key-at-least-32-bytes", algorithm="HS256", headers={"kid": KID}
    )
    token_with_jku = jwt.encode(
        payload,
        private_key,
        algorithm="RS256",
        headers={"kid": KID, "jku": "https://attacker.example/jwks"},
    )

    for encoded in (hs_token, token_with_jku):
        with pytest.raises(GoogleOIDCError):
            provider._verify_id_token(encoded, sha256_digest(nonce))


def test_multiple_audiences_require_client_authorized_party(signing_keys):
    private_key, jwk = signing_keys
    nonce = generate_token(32)
    valid = _token(
        private_key,
        nonce=nonce,
        aud=[CLIENT_ID, "another-client"],
        azp=CLIENT_ID,
    )
    provider = _make_provider(_base_handler(jwk))

    identity = provider._verify_id_token(valid, sha256_digest(nonce))

    assert identity.subject == "google-subject-123"


def test_clock_skew_allows_only_the_configured_sixty_second_window(signing_keys):
    private_key, jwk = signing_keys
    nonce = generate_token(32)
    now = datetime.now(UTC)
    within_skew = _token(
        private_key,
        nonce=nonce,
        exp=now - timedelta(seconds=30),
        iat=now + timedelta(seconds=30),
    )
    provider = _make_provider(_base_handler(jwk))

    identity = provider._verify_id_token(within_skew, sha256_digest(nonce))

    assert identity.subject == "google-subject-123"


def test_unknown_kid_refreshes_once_and_accepts_rotated_key(signing_keys):
    first_private, first_jwk = signing_keys
    rotated_private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    numbers = rotated_private.public_key().public_numbers()
    rotated_jwk = {
        "kty": "RSA",
        "kid": "rotated-key",
        "use": "sig",
        "alg": "RS256",
        "n": _b64url_integer(numbers.n),
        "e": _b64url_integer(numbers.e),
    }
    calls = {"jwks": 0}

    def handler(request):
        if request.url == httpx.URL(DISCOVERY_URL):
            return httpx.Response(200, json=_discovery())
        if request.url == httpx.URL(JWKS_ENDPOINT):
            calls["jwks"] += 1
            selected = [first_jwk] if calls["jwks"] == 1 else [rotated_jwk]
            return httpx.Response(
                200, json={"keys": selected}, headers={"Cache-Control": "max-age=60"}
            )
        return httpx.Response(404)

    nonce = generate_token(32)
    provider = _make_provider(handler)
    initial_token = _token(first_private, nonce=nonce)
    provider._verify_id_token(initial_token, sha256_digest(nonce))
    rotated_token = jwt.encode(
        {
            "iss": CANONICAL_ISSUER,
            "sub": "rotated-subject",
            "aud": CLIENT_ID,
            "exp": datetime.now(UTC) + timedelta(minutes=5),
            "iat": datetime.now(UTC),
            "nonce": nonce,
        },
        rotated_private,
        algorithm="RS256",
        headers={"kid": "rotated-key"},
    )
    identity = provider._verify_id_token(rotated_token, sha256_digest(nonce))

    assert identity.subject == "rotated-subject"
    assert calls["jwks"] == 2


def test_unknown_kid_refresh_is_suppressed_until_cooldown_expires(signing_keys):
    private_key, jwk = signing_keys
    calls = {"jwks": 0}

    def handler(request):
        if request.url == httpx.URL(DISCOVERY_URL):
            return httpx.Response(200, json=_discovery())
        if request.url == httpx.URL(JWKS_ENDPOINT):
            calls["jwks"] += 1
            return httpx.Response(
                200,
                json={"keys": [jwk]},
                headers={"Cache-Control": "max-age=300"},
            )
        return httpx.Response(404)

    clock = [100.0]
    nonce = generate_token(32)
    provider = _make_provider(handler, monotonic=lambda: clock[0])
    provider._verify_id_token(_token(private_key, nonce=nonce), sha256_digest(nonce))
    unknown = _token_with_kid(private_key, nonce=nonce, kid="missing-key")

    with pytest.raises(GoogleOIDCError):
        provider._verify_id_token(unknown, sha256_digest(nonce))
    assert calls["jwks"] == 2

    with pytest.raises(GoogleOIDCError):
        provider._verify_id_token(unknown, sha256_digest(nonce))
    assert calls["jwks"] == 2

    clock[0] += UNKNOWN_KID_COOLDOWN_SECONDS
    with pytest.raises(GoogleOIDCError):
        provider._verify_id_token(unknown, sha256_digest(nonce))
    assert calls["jwks"] == 3


@pytest.mark.parametrize(
    "cache_control,advance_seconds",
    [("max-age=5", 6), ("no-cache", 0)],
)
def test_expired_jwks_refresh_bypasses_negative_kid_cache(
    signing_keys, cache_control, advance_seconds
):
    first_private, first_jwk = signing_keys
    rotated_private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    numbers = rotated_private.public_key().public_numbers()
    rotated_jwk = {
        "kty": "RSA",
        "kid": "rotated-key",
        "use": "sig",
        "alg": "RS256",
        "n": _b64url_integer(numbers.n),
        "e": _b64url_integer(numbers.e),
    }
    calls = {"jwks": 0}

    def handler(request):
        if request.url == httpx.URL(DISCOVERY_URL):
            return httpx.Response(200, json=_discovery())
        if request.url == httpx.URL(JWKS_ENDPOINT):
            calls["jwks"] += 1
            keys = [rotated_jwk] if calls["jwks"] >= 3 else [first_jwk]
            return httpx.Response(
                200, json={"keys": keys}, headers={"Cache-Control": cache_control}
            )
        return httpx.Response(404)

    clock = [100.0]
    nonce = generate_token(32)
    provider = _make_provider(handler, monotonic=lambda: clock[0])
    provider._verify_id_token(_token(first_private, nonce=nonce), sha256_digest(nonce))
    rotated_token = _token_with_kid(rotated_private, nonce=nonce, kid="rotated-key")

    with pytest.raises(GoogleOIDCError):
        provider._verify_id_token(rotated_token, sha256_digest(nonce))
    assert calls["jwks"] == 2
    assert "rotated-key" in provider._negative_kid_cache

    if advance_seconds:
        assert advance_seconds < UNKNOWN_KID_COOLDOWN_SECONDS
        clock[0] += advance_seconds

    identity = provider._verify_id_token(rotated_token, sha256_digest(nonce))

    assert identity.subject == "unknown-key-subject"
    assert calls["jwks"] == 3
    assert "rotated-key" not in provider._negative_kid_cache


def test_different_unknown_kids_have_independent_cooldowns(signing_keys):
    private_key, jwk = signing_keys
    calls = {"jwks": 0}

    def handler(request):
        if request.url == httpx.URL(DISCOVERY_URL):
            return httpx.Response(200, json=_discovery())
        if request.url == httpx.URL(JWKS_ENDPOINT):
            calls["jwks"] += 1
            return httpx.Response(
                200,
                json={"keys": [jwk]},
                headers={"Cache-Control": "max-age=300"},
            )
        return httpx.Response(404)

    nonce = generate_token(32)
    provider = _make_provider(handler, monotonic=lambda: 100.0)
    provider._verify_id_token(_token(private_key, nonce=nonce), sha256_digest(nonce))

    for kid in ("missing-key-a", "missing-key-b"):
        with pytest.raises(GoogleOIDCError):
            provider._verify_id_token(
                _token_with_kid(private_key, nonce=nonce, kid=kid), sha256_digest(nonce)
            )

    assert calls["jwks"] == 3
    with pytest.raises(GoogleOIDCError):
        provider._verify_id_token(
            _token_with_kid(private_key, nonce=nonce, kid="missing-key-a"),
            sha256_digest(nonce),
        )
    assert calls["jwks"] == 3


def test_negative_kid_cache_is_bounded(signing_keys):
    provider = _make_provider(_base_handler(signing_keys[1]), monotonic=lambda: 100.0)

    for index in range(MAX_NEGATIVE_KID_CACHE_ENTRIES + 1):
        provider._remember_unknown_kid(f"missing-key-{index}", 100.0)

    assert len(provider._negative_kid_cache) == MAX_NEGATIVE_KID_CACHE_ENTRIES
    assert "missing-key-0" not in provider._negative_kid_cache
    assert f"missing-key-{MAX_NEGATIVE_KID_CACHE_ENTRIES}" in provider._negative_kid_cache


def test_concurrent_unknown_kid_refreshes_are_coalesced(signing_keys):
    private_key, initial_jwk = signing_keys
    new_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    numbers = new_key.public_key().public_numbers()
    rotated_jwk = {
        "kty": "RSA",
        "kid": "concurrent-new-key",
        "use": "sig",
        "alg": "RS256",
        "n": _b64url_integer(numbers.n),
        "e": _b64url_integer(numbers.e),
    }
    calls = {"jwks": 0}
    clock = [100.0]
    monotonic, synchronize_next_calls = _synchronized_clock(clock, participants=6)

    def handler(request):
        if request.url == httpx.URL(DISCOVERY_URL):
            return httpx.Response(200, json=_discovery())
        if request.url == httpx.URL(JWKS_ENDPOINT):
            calls["jwks"] += 1
            selected = [initial_jwk] if calls["jwks"] == 1 else [rotated_jwk]
            return httpx.Response(
                200, json={"keys": selected}, headers={"Cache-Control": "max-age=60"}
            )
        return httpx.Response(404)

    nonce = generate_token(32)
    provider = _make_provider(handler, monotonic=monotonic)
    initial_token = _token(private_key, nonce=nonce)
    provider._verify_id_token(initial_token, sha256_digest(nonce))
    encoded = jwt.encode(
        {
            "iss": CANONICAL_ISSUER,
            "sub": "concurrent-subject",
            "aud": CLIENT_ID,
            "exp": datetime.now(UTC) + timedelta(minutes=5),
            "iat": datetime.now(UTC),
            "nonce": nonce,
        },
        new_key,
        algorithm="RS256",
        headers={"kid": "concurrent-new-key"},
    )
    barrier = threading.Barrier(6)
    successes: list[str] = []
    synchronize_next_calls()

    def verify() -> None:
        barrier.wait()
        try:
            successes.append(provider._verify_id_token(encoded, sha256_digest(nonce)).subject)
        except GoogleOIDCError:
            pass

    threads = [threading.Thread(target=verify) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=3)

    assert all(not thread.is_alive() for thread in threads)
    assert successes == ["concurrent-subject"] * 6
    assert calls["jwks"] == 2


def test_concurrent_unknown_kid_refresh_failure_is_coalesced(signing_keys):
    private_key, jwk = signing_keys
    calls = {"jwks": 0}
    clock = [100.0]
    monotonic, synchronize_next_calls = _synchronized_clock(clock, participants=6)

    def handler(request):
        if request.url == httpx.URL(DISCOVERY_URL):
            return httpx.Response(200, json=_discovery())
        if request.url == httpx.URL(JWKS_ENDPOINT):
            calls["jwks"] += 1
            if calls["jwks"] > 1:
                raise httpx.ReadTimeout("provider failure detail")
            return httpx.Response(
                200, json={"keys": [jwk]}, headers={"Cache-Control": "max-age=60"}
            )
        return httpx.Response(404)

    nonce = generate_token(32)
    provider = _make_provider(handler, monotonic=monotonic)
    provider._verify_id_token(_token(private_key, nonce=nonce), sha256_digest(nonce))
    unknown = jwt.encode(
        {
            "iss": CANONICAL_ISSUER,
            "sub": "unknown-kid-subject",
            "aud": CLIENT_ID,
            "exp": datetime.now(UTC) + timedelta(minutes=5),
            "iat": datetime.now(UTC),
            "nonce": nonce,
        },
        private_key,
        algorithm="RS256",
        headers={"kid": "not-in-provider-set"},
    )
    barrier = threading.Barrier(6)
    failures: list[bool] = []
    synchronize_next_calls()

    def verify() -> None:
        barrier.wait()
        try:
            provider._verify_id_token(unknown, sha256_digest(nonce))
        except GoogleOIDCError:
            failures.append(True)

    threads = [threading.Thread(target=verify) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=3)

    assert all(not thread.is_alive() for thread in threads)
    assert len(failures) == 6
    assert calls["jwks"] == 2


@pytest.mark.parametrize(
    "cache_control,expected",
    [
        ("public, max-age=7200", MAX_JWKS_CACHE_SECONDS),
        ("public, max-age=30", 30),
        ("public, max-age=60", 60),
        ("no-cache", 0),
        ("public", 300),
    ],
)
def test_jwks_cache_lifetime_obeys_headers(cache_control, expected):
    assert (
        GoogleOIDCProvider._cache_lifetime(httpx.Headers({"Cache-Control": cache_control}))
        == expected
    )


def test_provider_responses_are_bounded_and_redirects_fail_closed(signing_keys):
    private_key, jwk = signing_keys
    oversized_jwks = {"keys": [jwk], "padding": "x" * MAX_JWKS_BYTES}

    def handler(request):
        if request.url == httpx.URL(DISCOVERY_URL):
            return httpx.Response(200, json=_discovery())
        if request.url == httpx.URL(JWKS_ENDPOINT):
            return httpx.Response(200, json=oversized_jwks)
        return httpx.Response(302, headers={"Location": "https://attacker.example/"})

    nonce = generate_token(32)
    provider = _make_provider(handler)
    encoded = _token(private_key, nonce=nonce)
    with pytest.raises(GoogleOIDCError, match="too large"):
        provider._verify_id_token(encoded, sha256_digest(nonce))
    assert MAX_TOKEN_RESPONSE_BYTES == 64 * 1024
    assert MAX_ID_TOKEN_CHARS == 16 * 1024


def test_token_response_failure_is_safe_and_not_retried(signing_keys):
    jwk = signing_keys[1]
    calls = {"token": 0}

    def handler(request):
        if request.url == httpx.URL(DISCOVERY_URL):
            return httpx.Response(200, json=_discovery())
        if request.url == httpx.URL(TOKEN_ENDPOINT):
            calls["token"] += 1
            return httpx.Response(302, headers={"Location": "https://attacker.example/token"})
        if request.url == httpx.URL(JWKS_ENDPOINT):
            return httpx.Response(200, json={"keys": [jwk]})
        return httpx.Response(404)

    provider = _make_provider(handler)
    with pytest.raises(GoogleOIDCError, match="provider request failed") as exc_info:
        provider.exchange_code_and_verify_identity("safe-test-code", _consumed(generate_token(32)))
    assert "attacker.example" not in str(exc_info.value)
    assert calls["token"] == 1


def test_token_response_without_id_token_fails_safely(signing_keys):
    def token_response(_request):
        return {"access_token": "not-returned"}

    provider = _make_provider(
        _base_handler(signing_keys[1], token_response=token_response),
    )
    with pytest.raises(GoogleOIDCError, match="token response is invalid"):
        provider.exchange_code_and_verify_identity("test-code", _consumed(generate_token(32)))


def test_token_response_size_and_malformed_json_are_rejected(signing_keys):
    calls = {"token": 0}

    def handler(request):
        if request.url == httpx.URL(DISCOVERY_URL):
            return httpx.Response(200, json=_discovery())
        if request.url == httpx.URL(TOKEN_ENDPOINT):
            calls["token"] += 1
            if calls["token"] == 1:
                return httpx.Response(
                    200,
                    content=b"{" + b" " * MAX_TOKEN_RESPONSE_BYTES,
                    headers={"Content-Type": "application/json"},
                )
            return httpx.Response(
                200,
                content=b"not-json",
                headers={"Content-Type": "application/json"},
            )
        return httpx.Response(404)

    provider = _make_provider(handler)
    transaction = _consumed(generate_token(32))
    with pytest.raises(GoogleOIDCError, match="too large"):
        provider.exchange_code_and_verify_identity("test-code", transaction)
    with pytest.raises(GoogleOIDCError, match="request failed safely"):
        provider.exchange_code_and_verify_identity("test-code", transaction)
    assert calls["token"] == 2


def test_provider_timeout_is_safe_and_not_retried(signing_keys, caplog):
    calls = {"discovery": 0}

    def handler(request):
        calls["discovery"] += 1
        raise httpx.ReadTimeout("sensitive provider text must not escape")

    provider = _make_provider(handler)
    with pytest.raises(GoogleOIDCError, match="request failed safely") as exc_info:
        provider.build_authorization_url(_credentials())
    assert "sensitive provider text" not in str(exc_info.value)
    assert calls["discovery"] == 1
    assert CLIENT_SECRET not in caplog.text


def test_jwks_cache_expiry_triggers_one_refresh(signing_keys):
    private_key, jwk = signing_keys
    calls = {"jwks": 0}
    clock = [100.0]

    def handler(request):
        if request.url == httpx.URL(DISCOVERY_URL):
            return httpx.Response(200, json=_discovery())
        if request.url == httpx.URL(JWKS_ENDPOINT):
            calls["jwks"] += 1
            return httpx.Response(
                200, json={"keys": [jwk]}, headers={"Cache-Control": "max-age=10"}
            )
        return httpx.Response(404)

    provider = _make_provider(handler, monotonic=lambda: clock[0])
    nonce = generate_token(32)
    encoded = _token(private_key, nonce=nonce)
    provider._verify_id_token(encoded, sha256_digest(nonce))
    provider._verify_id_token(encoded, sha256_digest(nonce))
    assert calls["jwks"] == 1

    clock[0] += 11
    provider._verify_id_token(encoded, sha256_digest(nonce))
    assert calls["jwks"] == 2


@pytest.mark.parametrize(
    "settings",
    [
        _settings(google_oidc_client_id=None),
        _settings(google_oidc_client_secret=None),
        _settings(google_oidc_redirect_uri="javascript:alert(1)"),
        _settings(google_oidc_redirect_uri="https://user:pass@example.test/callback"),
    ],
)
def test_invalid_configuration_fails_without_secret_values(settings):
    with pytest.raises(GoogleOIDCConfigurationError) as exc_info:
        GoogleOIDCProvider(settings)
    assert CLIENT_SECRET not in str(exc_info.value)


def test_provider_settings_repr_redacts_client_secret():
    assert CLIENT_SECRET not in repr(_settings())


def test_google_oidc_settings_load_without_exposing_secret(monkeypatch):
    monkeypatch.setattr(core_config, "load_dotenv", lambda *_args, **_kwargs: None)
    monkeypatch.setenv("GOOGLE_OIDC_CLIENT_ID", CLIENT_ID)
    monkeypatch.setenv("GOOGLE_OIDC_CLIENT_SECRET", CLIENT_SECRET)
    monkeypatch.setenv("GOOGLE_OIDC_REDIRECT_URI", REDIRECT_URI)
    monkeypatch.setenv("PROOFTEST_ENVIRONMENT", "development")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("PROOFTEST_FRONTEND_ORIGINS", "https://app.example.test")
    monkeypatch.setenv(
        "PROOFTEST_PKCE_FERNET_KEYS", base64.urlsafe_b64encode(b"f" * 32).decode("ascii")
    )
    monkeypatch.setenv("PROOFTEST_CSRF_CURRENT_KEY_ID", "active")
    monkeypatch.setenv(
        "PROOFTEST_CSRF_KEYS_JSON",
        json.dumps({"active": base64.urlsafe_b64encode(b"c" * 32).rstrip(b"=").decode()}),
    )
    monkeypatch.setenv("PROOFTEST_CSRF_PREVIOUS_VALID_UNTIL_JSON", "{}")

    settings = Settings.from_environment()

    assert settings.google_oidc_client_id == CLIENT_ID
    assert settings.google_oidc_client_secret == CLIENT_SECRET
    assert settings.google_oidc_redirect_uri == REDIRECT_URI
    assert CLIENT_SECRET not in repr(settings)


def test_jwks_response_limit_is_explicit():
    assert MAX_JWKS_BYTES == 256 * 1024
    assert MAX_DISCOVERY_BYTES == 64 * 1024
    assert MAX_TOKEN_RESPONSE_BYTES == 64 * 1024


@pytest.mark.parametrize("verified", [False, None, "true", 1])
def test_google_unverified_email_is_omitted(signing_keys, verified):
    private_key, jwk = signing_keys
    nonce = generate_token(32)
    token = _token(
        private_key,
        nonce=nonce,
        name=["unexpected"],
        email="test@example.test",
        email_verified=verified,
    )
    identity = _make_provider(_base_handler(jwk))._verify_id_token(token, sha256_digest(nonce))
    assert identity.email == ""
    assert identity.name == ""
