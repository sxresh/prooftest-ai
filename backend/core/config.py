"""Environment-based settings for the ProofTest AI backend."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Settings:
    """Application and local ASGI server settings."""

    app_name: str = "ProofTest AI API"
    environment: str = "development"
    host: str = "127.0.0.1"
    port: int = 8000
    database_url: str | None = field(default=None, repr=False)
    google_oidc_client_id: str | None = None
    google_oidc_client_secret: str | None = field(default=None, repr=False)
    google_oidc_redirect_uri: str | None = None

    @classmethod
    def from_environment(cls) -> Settings:
        """Load settings from environment variables with local defaults."""
        load_dotenv(PROJECT_ROOT / ".env", override=False)
        app_name = os.getenv("PROOFTEST_APP_NAME", cls.app_name)
        environment = os.getenv("PROOFTEST_ENVIRONMENT", cls.environment)
        host = os.getenv("PROOFTEST_HOST", cls.host)
        port_text = os.getenv("PROOFTEST_PORT", str(cls.port))

        try:
            port = int(port_text)
        except ValueError as error:
            raise ValueError("PROOFTEST_PORT must be an integer") from error
        if not 1 <= port <= 65535:
            raise ValueError("PROOFTEST_PORT must be between 1 and 65535")
        if not app_name.strip():
            raise ValueError("PROOFTEST_APP_NAME must not be empty")
        if not environment.strip():
            raise ValueError("PROOFTEST_ENVIRONMENT must not be empty")
        if not host.strip():
            raise ValueError("PROOFTEST_HOST must not be empty")

        return cls(
            app_name=app_name,
            environment=environment,
            host=host,
            port=port,
            database_url=os.getenv("DATABASE_URL"),
            google_oidc_client_id=os.getenv("GOOGLE_OIDC_CLIENT_ID"),
            google_oidc_client_secret=os.getenv("GOOGLE_OIDC_CLIENT_SECRET"),
            google_oidc_redirect_uri=os.getenv("GOOGLE_OIDC_REDIRECT_URI"),
        )


def get_settings() -> Settings:
    """Return the current settings loaded from the process environment."""
    return Settings.from_environment()
