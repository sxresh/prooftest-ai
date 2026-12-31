"""Validated environment-based settings for the ProofTest AI backend."""

from __future__ import annotations

import base64
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import certifi
from cryptography.fernet import Fernet
from dotenv import load_dotenv
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from backend.security.tokens import CSRFKeyRing, SecurityConfigurationError

PROJECT_ROOT = Path(__file__).resolve().parents[2]
MAX_CSRF_PREVIOUS_KEY_OVERLAP = timedelta(hours=12)
DEFAULT_RETENTION_CLEANUP_INTERVAL_SECONDS = 3600
MIN_RETENTION_CLEANUP_INTERVAL_SECONDS = 60
MAX_RETENTION_CLEANUP_INTERVAL_SECONDS = 86400
DEFAULT_RETENTION_CLEANUP_BATCH_SIZE = 100
MAX_RETENTION_CLEANUP_BATCH_SIZE = 500


class SettingsConfigurationError(ValueError):
    """Raised when non-secret configuration is missing or invalid."""


@dataclass(frozen=True)
class Settings:
    """Application settings; all cryptographic key material is excluded from repr."""

    app_name: str = "ProofTest AI API"
    environment: str = "development"
    host: str = "127.0.0.1"
    port: int = 8000
    database_url: str | None = field(default=None, repr=False)
    google_oidc_client_id: str | None = None
    google_oidc_client_secret: str | None = field(default=None, repr=False)
    google_oidc_redirect_uri: str | None = None
    frontend_origins: tuple[str, ...] = ()
    pkce_encryption_keys: tuple[bytes, ...] = field(default=(), repr=False)
    csrf_key_ring: CSRFKeyRing | None = field(default=None, repr=False)
    retention_cleanup_interval_seconds: int = DEFAULT_RETENTION_CLEANUP_INTERVAL_SECONDS
    retention_cleanup_batch_size: int = DEFAULT_RETENTION_CLEANUP_BATCH_SIZE

    @classmethod
    def from_environment(cls) -> Settings:
        """Load local ignored .env values, then validate the process environment."""
        load_dotenv(PROJECT_ROOT / ".env", override=False)
        return cls.from_mapping(os.environ)

    @classmethod
    def from_mapping(cls, environ: Mapping[str, str]) -> Settings:
        """Build settings from a mapping, keeping secret parsing deterministic in tests."""
        app_name = environ.get("PROOFTEST_APP_NAME", cls.app_name)
        environment = environ.get("PROOFTEST_ENVIRONMENT", cls.environment)
        host = environ.get("PROOFTEST_HOST", cls.host)
        port_text = environ.get("PROOFTEST_PORT", str(cls.port))
        try:
            port = int(port_text)
        except (TypeError, ValueError):
            raise SettingsConfigurationError("PROOFTEST_PORT must be an integer") from None
        if not 1 <= port <= 65535:
            raise SettingsConfigurationError("PROOFTEST_PORT must be between 1 and 65535")
        interval_text = environ.get(
            "PROOFTEST_RETENTION_CLEANUP_INTERVAL_SECONDS",
            str(DEFAULT_RETENTION_CLEANUP_INTERVAL_SECONDS),
        )
        try:
            retention_cleanup_interval_seconds = int(interval_text)
        except (TypeError, ValueError):
            raise SettingsConfigurationError(
                "PROOFTEST_RETENTION_CLEANUP_INTERVAL_SECONDS must be an integer"
            ) from None
        _validate_retention_cleanup_interval(retention_cleanup_interval_seconds)
        batch_size_text = environ.get(
            "PROOFTEST_RETENTION_CLEANUP_BATCH_SIZE",
            str(DEFAULT_RETENTION_CLEANUP_BATCH_SIZE),
        )
        try:
            retention_cleanup_batch_size = int(batch_size_text)
        except (TypeError, ValueError):
            raise SettingsConfigurationError(
                "PROOFTEST_RETENTION_CLEANUP_BATCH_SIZE must be an integer"
            ) from None
        _validate_retention_cleanup_batch_size(retention_cleanup_batch_size)
        if not app_name.strip() or not environment.strip() or not host.strip():
            raise SettingsConfigurationError("Application name, environment, and host are required")
        environment = environment.strip()

        try:
            origins = _parse_frontend_origins(
                environ.get("PROOFTEST_FRONTEND_ORIGINS", ""),
                require_https=environment.casefold() in {"prod", "production"},
            )
            pkce_keys = _parse_fernet_keys(environ.get("PROOFTEST_PKCE_FERNET_KEYS", ""))
            csrf_ring = _parse_csrf_key_ring(
                current_id=environ.get("PROOFTEST_CSRF_CURRENT_KEY_ID", ""),
                keys_json=environ.get("PROOFTEST_CSRF_KEYS_JSON", ""),
                previous_expiry_json=environ.get("PROOFTEST_CSRF_PREVIOUS_VALID_UNTIL_JSON", "{}"),
                now=datetime.now(UTC),
            )
        except SettingsConfigurationError:
            raise
        except (SecurityConfigurationError, TypeError, ValueError):
            raise SettingsConfigurationError(
                "Authentication runtime configuration is invalid"
            ) from None

        return cls(
            app_name=app_name,
            environment=environment,
            host=host,
            port=port,
            database_url=environ.get("DATABASE_URL"),
            google_oidc_client_id=environ.get("GOOGLE_OIDC_CLIENT_ID"),
            google_oidc_client_secret=environ.get("GOOGLE_OIDC_CLIENT_SECRET"),
            google_oidc_redirect_uri=environ.get("GOOGLE_OIDC_REDIRECT_URI"),
            frontend_origins=origins,
            pkce_encryption_keys=pkce_keys,
            csrf_key_ring=csrf_ring,
            retention_cleanup_interval_seconds=retention_cleanup_interval_seconds,
            retention_cleanup_batch_size=retention_cleanup_batch_size,
        )

    def require_auth_runtime(self) -> None:
        """Reject incomplete or malformed injected settings before resource creation."""
        if not self.frontend_origins or not self.pkce_encryption_keys or self.csrf_key_ring is None:
            raise SettingsConfigurationError("Authentication runtime configuration is incomplete")
        try:
            _validate_retention_cleanup_interval(self.retention_cleanup_interval_seconds)
            _validate_retention_cleanup_batch_size(self.retention_cleanup_batch_size)
            if not isinstance(self.environment, str) or not self.environment.strip():
                raise SettingsConfigurationError("Authentication runtime configuration is invalid")
            validated_database_url(self.database_url, self.environment)
            require_https = self.environment.casefold() in {"prod", "production"}
            validated_origins = tuple(
                _validate_frontend_origin(origin, require_https=require_https)
                for origin in self.frontend_origins
            )
            if len(set(validated_origins)) != len(validated_origins):
                raise SettingsConfigurationError("Frontend Origin configuration is invalid")
            if len(set(self.pkce_encryption_keys)) != len(self.pkce_encryption_keys):
                raise SettingsConfigurationError("PKCE key-ring configuration is invalid")
            for key in self.pkce_encryption_keys:
                Fernet(key)
            ring = self.csrf_key_ring
            if set(ring.previous_valid_until) != set(ring.keys) - {ring.current_key_id}:
                raise SettingsConfigurationError("CSRF key-ring configuration is invalid")
            now = datetime.now(UTC)
            if any(
                expiry > now + MAX_CSRF_PREVIOUS_KEY_OVERLAP
                for expiry in ring.previous_valid_until.values()
            ):
                raise SettingsConfigurationError("CSRF previous-key overlap cannot exceed 12 hours")
            CSRFKeyRing(
                current_key_id=ring.current_key_id,
                keys=ring.keys,
                previous_valid_until=ring.previous_valid_until,
            )
            # Share the provider's canonical checks without constructing its HTTP client.
            from backend.security.google_oidc import GoogleOIDCProvider

            GoogleOIDCProvider.validate_settings(self)
        except SettingsConfigurationError:
            raise
        except (SecurityConfigurationError, TypeError, ValueError):
            raise SettingsConfigurationError(
                "Authentication runtime configuration is invalid"
            ) from None


def _validate_retention_cleanup_interval(value: object) -> None:
    if (
        type(value) is not int
        or not MIN_RETENTION_CLEANUP_INTERVAL_SECONDS
        <= value
        <= MAX_RETENTION_CLEANUP_INTERVAL_SECONDS
    ):
        raise SettingsConfigurationError(
            "PROOFTEST_RETENTION_CLEANUP_INTERVAL_SECONDS must be between "
            f"{MIN_RETENTION_CLEANUP_INTERVAL_SECONDS} and "
            f"{MAX_RETENTION_CLEANUP_INTERVAL_SECONDS} seconds"
        )


def _validate_retention_cleanup_batch_size(value: object) -> None:
    if type(value) is not int or not 1 <= value <= MAX_RETENTION_CLEANUP_BATCH_SIZE:
        raise SettingsConfigurationError(
            "PROOFTEST_RETENTION_CLEANUP_BATCH_SIZE must be between 1 and "
            f"{MAX_RETENTION_CLEANUP_BATCH_SIZE}"
        )


def _parse_frontend_origins(raw: str, *, require_https: bool) -> tuple[str, ...]:
    values = [part.strip() for part in raw.split(",") if part.strip()]
    if not values:
        raise SettingsConfigurationError("PROOFTEST_FRONTEND_ORIGINS is required")
    origins = tuple(
        _validate_frontend_origin(value, require_https=require_https) for value in values
    )
    if len(set(origins)) != len(origins):
        raise SettingsConfigurationError("PROOFTEST_FRONTEND_ORIGINS contains duplicates")
    return origins


def migration_database_url() -> str:
    """Validate only the migration connection, without initializing authentication."""
    if "DATABASE_URL" not in os.environ and "PROOFTEST_ENVIRONMENT" not in os.environ:
        load_dotenv(PROJECT_ROOT / ".env", override=False)
    url = os.environ.get("DATABASE_URL", "")
    environment = os.environ.get("PROOFTEST_ENVIRONMENT", "development").strip().casefold()
    if not environment:
        raise SettingsConfigurationError("PROOFTEST_ENVIRONMENT is empty")
    return migration_target(url, os.environ.get("MIGRATION_DATABASE_URL"), environment)


def migration_target(url: str, direct: str | None, environment: str) -> str:
    runtime = validated_database_url(url, environment)
    app = make_url(runtime)
    if not is_neon_host(app.host):
        if direct is not None:
            raise SettingsConfigurationError("MIGRATION_DATABASE_URL requires Neon")
        return runtime
    target = validated_database_url(direct, environment) if direct is not None else runtime
    db = make_url(target)
    endpoint, region = app.host.split(".", 1)
    expected = endpoint.removesuffix("-pooler") + "." + region
    if (db.host, db.database, db.port or 5432) != (expected, app.database, app.port or 5432):
        raise SettingsConfigurationError("Use the matching direct Neon migration endpoint")
    return target


def is_neon_host(host: str | None) -> bool:
    return bool(re.fullmatch(r"ep-[a-z0-9-]+(?:\.[a-z0-9-]+)+\.neon\.tech", host or ""))


def validated_database_url(value: str | None, environment: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise SettingsConfigurationError("DATABASE_URL is missing or invalid")
    try:
        parsed = make_url(value)
        backend = parsed.get_backend_name()
        supported_driver = parsed.drivername in {
            "postgresql+psycopg",
            "sqlite",
            "sqlite+pysqlite",
        }
    except (ArgumentError, TypeError, ValueError):
        raise SettingsConfigurationError("DATABASE_URL is missing or invalid") from None
    production = environment.casefold() in {"prod", "production"}
    if is_neon_host(parsed.host):
        params = parse_qsl(value.partition("?")[2], keep_blank_values=True)
        if (
            parsed.drivername not in {"postgresql", "postgresql+psycopg"}
            or not parsed.username
            or not parsed.password
            or not re.fullmatch(r"[a-zA-Z0-9_.-]+", parsed.database or "")
            or parsed.port not in {None, 5432}
            or len(params) != len(parsed.query)
            or set(parsed.query) - {"sslmode", "sslrootcert", "channel_binding"}
            or parsed.query.get("sslmode", "require") not in {"require", "verify-full"}
            or parsed.query.get("channel_binding", "require") != "require"
            or parsed.query.get("sslrootcert", "system") not in {"system", certifi.where()}
        ):
            raise SettingsConfigurationError("Invalid Neon connection settings")
        return parsed.set(
            drivername="postgresql+psycopg",
            query={
                "sslmode": "verify-full",
                "sslrootcert": certifi.where(),
                "channel_binding": "require",
            },
        ).render_as_string(hide_password=False)
    verified_rds_tls = (
        parsed.query.get("sslmode") == "verify-full"
        and parsed.query.get("sslrootcert") == "/etc/ssl/certs/rds-global-bundle.pem"
    )
    if (
        backend not in {"postgresql", "sqlite"}
        or not supported_driver
        or not parsed.database
        or (production and (backend != "postgresql" or not parsed.host))
        or (production and not verified_rds_tls)
    ):
        raise SettingsConfigurationError("DATABASE_URL is missing or invalid")
    return value


def _validate_frontend_origin(value: str, *, require_https: bool) -> str:
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise SettingsConfigurationError("A configured frontend Origin is invalid") from None
    if (
        parsed.scheme not in {"http", "https"}
        or (require_https and parsed.scheme != "https")
        or not parsed.hostname
        or parsed.hostname != parsed.hostname.lower()
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path
        or parsed.query
        or parsed.fragment
        or value != f"{parsed.scheme}://{parsed.netloc}"
        or (parsed.scheme == "http" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"})
        or (port is not None and not 1 <= port <= 65535)
        or (parsed.scheme == "https" and port == 443)
        or (parsed.scheme == "http" and port == 80)
    ):
        raise SettingsConfigurationError("A configured frontend Origin is invalid")
    return value


def _parse_fernet_keys(raw: str) -> tuple[bytes, ...]:
    values = [part.strip().encode("ascii") for part in raw.split(",") if part.strip()]
    if not values:
        raise SettingsConfigurationError("PROOFTEST_PKCE_FERNET_KEYS is required")
    if len(set(values)) != len(values):
        raise SettingsConfigurationError("PROOFTEST_PKCE_FERNET_KEYS contains duplicate keys")
    try:
        for value in values:
            Fernet(value)
    except (TypeError, ValueError):
        raise SettingsConfigurationError(
            "PROOFTEST_PKCE_FERNET_KEYS contains an invalid key"
        ) from None
    return tuple(values)


def _decode_csrf_key(value: object) -> bytes:
    if not isinstance(value, str) or not value:
        raise SettingsConfigurationError("CSRF key configuration is invalid")
    try:
        encoded = value.encode("ascii")
        decoded = base64.b64decode(
            encoded + b"=" * (-len(encoded) % 4), altchars=b"-_", validate=True
        )
    except (UnicodeEncodeError, ValueError):
        raise SettingsConfigurationError("CSRF key configuration is invalid") from None
    if len(decoded) < 32 or base64.urlsafe_b64encode(decoded).rstrip(b"=") != encoded:
        raise SettingsConfigurationError("CSRF key configuration is invalid")
    return decoded


def _parse_csrf_key_ring(
    *, current_id: str, keys_json: str, previous_expiry_json: str, now: datetime
) -> CSRFKeyRing:
    try:
        encoded_keys = json.loads(keys_json)
        expiry_values = json.loads(previous_expiry_json)
    except (json.JSONDecodeError, TypeError):
        raise SettingsConfigurationError("CSRF key-ring configuration is invalid") from None
    if not isinstance(encoded_keys, dict) or not isinstance(expiry_values, dict):
        raise SettingsConfigurationError("CSRF key-ring configuration is invalid")
    keys = {key_id: _decode_csrf_key(value) for key_id, value in encoded_keys.items()}
    if set(expiry_values) != set(keys) - {current_id}:
        raise SettingsConfigurationError("CSRF previous-key expiries do not match configured keys")

    expiries: dict[str, datetime] = {}
    for key_id, value in expiry_values.items():
        if not isinstance(value, str):
            raise SettingsConfigurationError("CSRF previous-key expiry is invalid")
        try:
            expiry = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            raise SettingsConfigurationError("CSRF previous-key expiry is invalid") from None
        if expiry.tzinfo is None or expiry.utcoffset() is None:
            raise SettingsConfigurationError("CSRF previous-key expiry must include a timezone")
        expiry = expiry.astimezone(UTC)
        if expiry > now + MAX_CSRF_PREVIOUS_KEY_OVERLAP:
            raise SettingsConfigurationError("CSRF previous-key overlap cannot exceed 12 hours")
        expiries[key_id] = expiry
    try:
        return CSRFKeyRing(
            current_key_id=current_id,
            keys=keys,
            previous_valid_until=expiries,
        )
    except SecurityConfigurationError:
        raise SettingsConfigurationError("CSRF key-ring configuration is invalid") from None


def get_settings() -> Settings:
    """Return the current validated settings from the process environment."""
    return Settings.from_environment()
