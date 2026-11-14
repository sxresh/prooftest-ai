"""FastAPI application factory and authentication runtime composition."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import AsyncIterator

import httpx
from fastapi import FastAPI
from sqlalchemy import Engine
from sqlalchemy.orm import Session as ORMSession
from sqlalchemy.orm import sessionmaker

from backend.api.auth import router as auth_router
from backend.core.config import Settings, get_settings
from backend.persistence.database import create_database_engine, create_session_factory
from backend.persistence.identities import IdentityService
from backend.security.google_oidc import GoogleOIDCProvider
from backend.security.oidc_transactions import OIDCTransactionService
from backend.security.sessions import CSRFService, SessionService
from backend.security.tokens import CSRFTokenManager, PKCEVerifierCipher


@dataclass(frozen=True)
class AuthRuntime:
    """One app-lifespan-owned set of authentication services and resources."""

    database_engine: Engine
    session_factory: sessionmaker[ORMSession]
    frontend_origin: str
    oidc_transactions: OIDCTransactionService
    google_oidc: GoogleOIDCProvider
    identities: IdentityService
    sessions: SessionService
    csrf: CSRFService


SettingsLoader = Callable[[], Settings]
DatabaseEngineFactory = Callable[[Settings], Engine]
SessionFactoryFactory = Callable[[Engine], sessionmaker[ORMSession]]
ProviderFactory = Callable[[Settings, httpx.BaseTransport | None], GoogleOIDCProvider]


def _create_provider(
    settings: Settings, transport: httpx.BaseTransport | None
) -> GoogleOIDCProvider:
    return GoogleOIDCProvider(settings, transport=transport)


def create_app(
    settings: Settings | None = None,
    *,
    settings_loader: SettingsLoader = get_settings,
    database_engine_factory: DatabaseEngineFactory = create_database_engine,
    session_factory_factory: SessionFactoryFactory = create_session_factory,
    provider_factory: ProviderFactory = _create_provider,
    provider_transport: httpx.BaseTransport | None = None,
) -> FastAPI:
    """Create the API without loading secrets or opening external connections.

    Authentication settings and resources are resolved once per app lifespan, which
    keeps module import and app construction safe for tooling and test discovery.
    Factories and a provider transport can be injected for isolated tests.
    """

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        engine: Engine | None = None
        provider: GoogleOIDCProvider | None = None
        try:
            runtime_settings = settings if settings is not None else settings_loader()
            runtime_settings.require_auth_runtime()
            application.title = runtime_settings.app_name
            engine = database_engine_factory(runtime_settings)
            factory = session_factory_factory(engine)
            provider = provider_factory(runtime_settings, provider_transport)

            assert runtime_settings.csrf_key_ring is not None
            csrf_tokens = CSRFTokenManager(runtime_settings.csrf_key_ring)
            application.state.auth_runtime = AuthRuntime(
                database_engine=engine,
                session_factory=factory,
                frontend_origin=runtime_settings.frontend_origins[0],
                oidc_transactions=OIDCTransactionService(
                    factory, PKCEVerifierCipher(runtime_settings.pkce_encryption_keys)
                ),
                google_oidc=provider,
                identities=IdentityService(factory),
                sessions=SessionService(factory, csrf_tokens),
                csrf=CSRFService(factory, csrf_tokens),
            )
            yield
        finally:
            application.state.auth_runtime = None
            try:
                if provider is not None:
                    provider.close()
            finally:
                if engine is not None:
                    engine.dispose()

    application = FastAPI(
        title=settings.app_name if settings is not None else "ProofTest AI API",
        lifespan=lifespan,
    )
    application.include_router(auth_router)

    @application.get("/health")
    def health() -> dict[str, str]:
        """Return a non-sensitive liveness response."""
        return {"status": "ok"}

    return application


app = create_app()
