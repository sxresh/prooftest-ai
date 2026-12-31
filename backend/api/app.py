"""FastAPI application factory and authentication runtime composition."""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import AsyncIterator
from uuid import uuid4

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import Engine
from sqlalchemy.orm import Session as ORMSession
from sqlalchemy.orm import sessionmaker

from backend.api.analyses import AnalysisBodyLimitMiddleware
from backend.api.analyses import router as analyses_router
from backend.api.auth import router as auth_router
from backend.api.dependencies import (
    AuthenticationRuntimeUnavailable,
    FrontendOriginNotAllowed,
    SessionAuthenticationRequired,
)
from backend.api.middleware import RuntimeCORSMiddleware
from backend.api.python_tests import router as python_tests_router
from backend.api.reports import router as reports_router
from backend.api.schemas import APIErrorResponse
from backend.core.config import Settings, get_settings
from backend.persistence.analyses import (
    DEFAULT_RETENTION_CLEANUP_BATCH_SIZE,
    AnalysisRepository,
)
from backend.persistence.database import (
    DatabaseConnectionError,
    check_database_connection,
    create_database_engine,
    create_session_factory,
)
from backend.persistence.identities import IdentityService
from backend.persistence.retention import AuthenticationRetentionRepository
from backend.sandbox_client import Admission
from backend.security.google_oidc import GoogleOIDCProvider
from backend.security.oidc_transactions import OIDCTransactionService
from backend.security.session_profiles import SessionProfiles
from backend.security.sessions import CSRFService, SessionService
from backend.security.tokens import CSRFTokenManager, PKCEVerifierCipher

logger = logging.getLogger(__name__)


def validate_production_worker() -> None:
    """The API must never own a development runner or privileged credentials."""
    for name in ("PROOFTEST_MODAL_DEV", "PROOFTEST_LOCAL_PYTHON"):
        if os.getenv(name, "0") not in {"0", "false"}:
            raise RuntimeError("Development execution is forbidden in production")
    for name in (
        "MODAL_TOKEN_ID",
        "MODAL_TOKEN_SECRET",
        "MODAL_CONFIG_PATH",
        "AWS_SECRET_ACCESS_KEY",
        "MIGRATION_DATABASE_URL",
        "PROOFTEST_MODAL_PYTHON",
        "PROOFTEST_MODAL_DEV_STATE",
    ):
        if os.getenv(name):
            raise RuntimeError("Remove privileged configuration from the production API")
    if os.getenv("PROOFTEST_ISOLATED_WORKER") == "1":
        if os.name != "posix" or os.geteuid() == 0 or not os.access("/usr/bin/ssh", os.X_OK):
            raise RuntimeError("Production verification requires a non-root SSH client")
        validate_worker_files(Path("/etc/prooftest"), os.geteuid())


def validate_worker_files(directory: Path, uid: int) -> None:
    parent = directory.lstat()
    if (
        directory.is_symlink()
        or not directory.is_dir()
        or parent.st_uid not in {0, uid}
        or parent.st_mode & 0o022
    ):
        raise RuntimeError("Unsafe worker SSH directory")
    for name in ("worker_key", "worker_known_hosts"):
        path = directory / name
        info = path.lstat()
        private = name == "worker_key"
        if (
            path.is_symlink()
            or not path.is_file()
            or not info.st_size
            or not os.access(path, os.R_OK)
            or info.st_uid not in ({uid} if private else {0, uid})
            or info.st_mode & (0o077 if private else 0o022)
        ):
            raise RuntimeError("Unsafe worker SSH configuration")


RETENTION_CLEANUP_MAX_BATCHES_PER_CYCLE = 5


@dataclass(frozen=True)
class AuthRuntime:
    """One app-lifespan-owned set of authentication services and resources."""

    database_engine: Engine
    session_factory: sessionmaker[ORMSession]
    frontend_origin: str
    frontend_origins: tuple[str, ...]
    oidc_transactions: OIDCTransactionService
    google_oidc: GoogleOIDCProvider
    identities: IdentityService
    sessions: SessionService
    csrf: CSRFService
    profiles: SessionProfiles = field(default_factory=SessionProfiles)


SettingsLoader = Callable[[], Settings]
DatabaseEngineFactory = Callable[[Settings], Engine]
SessionFactoryFactory = Callable[[Engine], sessionmaker[ORMSession]]
ProviderFactory = Callable[[Settings, httpx.BaseTransport | None], GoogleOIDCProvider]


def _create_provider(
    settings: Settings, transport: httpx.BaseTransport | None
) -> GoogleOIDCProvider:
    return GoogleOIDCProvider(settings, transport=transport)


def _authentication_error_response(status_code: int, code: str, message: str) -> JSONResponse:
    error = APIErrorResponse(error={"code": code, "message": message, "request_id": str(uuid4())})
    response = JSONResponse(status_code=status_code, content=error.model_dump(mode="json"))
    response.headers["Cache-Control"] = "no-store, private"
    response.headers["Pragma"] = "no-cache"
    response.headers["Vary"] = "Cookie"
    return response


def _run_bounded_retention_operation(
    cleanup: Callable[[int], int], operation: str, batch_size: int
) -> None:
    for _ in range(RETENTION_CLEANUP_MAX_BATCHES_PER_CYCLE):
        try:
            deleted = cleanup(batch_size)
        except Exception:
            logger.warning("Retention cleanup failed for %s; it will retry next cycle.", operation)
            return
        if deleted < batch_size:
            return


def _run_retention_cleanup_cycle(
    factory: sessionmaker[ORMSession], batch_size: int = DEFAULT_RETENTION_CLEANUP_BATCH_SIZE
) -> None:
    repository = AnalysisRepository(factory)
    auth_repository = AuthenticationRetentionRepository(factory)
    _run_bounded_retention_operation(
        repository.delete_expired_analyses, "expired analyses", batch_size
    )
    _run_bounded_retention_operation(
        repository.delete_expired_ai_usage_calls, "expired AI usage records", batch_size
    )
    _run_bounded_retention_operation(
        auth_repository.delete_expired_sessions, "expired authentication sessions", batch_size
    )
    _run_bounded_retention_operation(
        auth_repository.delete_expired_oidc_transactions,
        "expired OIDC transactions",
        batch_size,
    )


async def _run_retention_cleanup_in_thread(
    factory: sessionmaker[ORMSession], batch_size: int
) -> None:
    operation = asyncio.create_task(
        asyncio.to_thread(_run_retention_cleanup_cycle, factory, batch_size)
    )
    try:
        await asyncio.shield(operation)
    except asyncio.CancelledError:
        # Cancelling to_thread does not stop its worker. Wait before lifespan disposes the engine.
        await _wait_for_cleanup_task(operation)
        raise


async def _wait_for_cleanup_task(task: asyncio.Task[None]) -> None:
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            continue
        except Exception:
            logger.warning("Retention cleanup loop stopped safely during shutdown.")
            return
    try:
        task.result()
    except asyncio.CancelledError:
        pass
    except Exception:
        logger.warning("Retention cleanup loop stopped safely during shutdown.")


async def _retention_cleanup_loop(
    factory: sessionmaker[ORMSession],
    interval_seconds: int,
    stop_event: asyncio.Event,
    batch_size: int = DEFAULT_RETENTION_CLEANUP_BATCH_SIZE,
    profiles: SessionProfiles | None = None,
) -> None:
    while not stop_event.is_set():
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval_seconds)
            return
        except TimeoutError:
            pass

        try:
            if profiles is not None:
                profiles.purge_expired()
            await _run_retention_cleanup_in_thread(factory, batch_size)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("Retention cleanup cycle failed; it will retry next cycle.")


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
        cleanup_stop_event: asyncio.Event | None = None
        cleanup_task: asyncio.Task[None] | None = None
        try:
            runtime_settings = settings if settings is not None else settings_loader()
            runtime_settings.require_auth_runtime()
            if runtime_settings.environment.casefold() in {"prod", "production"}:
                validate_production_worker()
            application.state.worker_admission = Admission()
            application.state.local_python = runtime_settings.environment == "development"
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
                frontend_origins=runtime_settings.frontend_origins,
                oidc_transactions=OIDCTransactionService(
                    factory, PKCEVerifierCipher(runtime_settings.pkce_encryption_keys)
                ),
                google_oidc=provider,
                identities=IdentityService(factory),
                sessions=SessionService(factory, csrf_tokens),
                csrf=CSRFService(factory, csrf_tokens),
            )
            cleanup_stop_event = asyncio.Event()
            cleanup_task = asyncio.create_task(
                _retention_cleanup_loop(
                    factory,
                    runtime_settings.retention_cleanup_interval_seconds,
                    cleanup_stop_event,
                    runtime_settings.retention_cleanup_batch_size,
                    application.state.auth_runtime.profiles,
                ),
                name="prooftest-retention-cleanup",
            )
            application.state.retention_cleanup_task = cleanup_task
            yield
        finally:
            if cleanup_stop_event is not None:
                cleanup_stop_event.set()
            if cleanup_task is not None:
                await _wait_for_cleanup_task(cleanup_task)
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

    # Add the body limiter first so exact-origin CORS wraps its early 413 response.
    from backend.sandbox_queue import RequestCapacity

    application.add_middleware(RequestCapacity)
    application.add_middleware(AnalysisBodyLimitMiddleware)
    application.add_middleware(
        RuntimeCORSMiddleware,
        origins_provider=lambda: (
            runtime.frontend_origins
            if (runtime := getattr(application.state, "auth_runtime", None)) is not None
            else ()
        ),
    )

    @application.exception_handler(SessionAuthenticationRequired)
    async def session_authentication_required_handler(
        _request: Request, _exception: SessionAuthenticationRequired
    ) -> JSONResponse:
        return _authentication_error_response(401, "unauthenticated", "Authentication is required.")

    @application.exception_handler(AuthenticationRuntimeUnavailable)
    async def authentication_unavailable_handler(
        _request: Request, _exception: AuthenticationRuntimeUnavailable
    ) -> JSONResponse:
        return _authentication_error_response(
            503,
            "authentication_unavailable",
            "Authentication is temporarily unavailable.",
        )

    @application.exception_handler(FrontendOriginNotAllowed)
    async def frontend_origin_not_allowed_handler(
        _request: Request, _exception: FrontendOriginNotAllowed
    ) -> JSONResponse:
        return _authentication_error_response(
            403, "origin_not_allowed", "Request origin is not allowed."
        )

    application.include_router(auth_router)
    application.include_router(analyses_router)
    application.include_router(python_tests_router)
    application.include_router(reports_router)

    @application.get("/health")
    def health() -> dict[str, str]:
        """Return a non-sensitive liveness response."""
        return {"status": "ok"}

    @application.get("/ready")
    def readiness() -> JSONResponse:
        """Report readiness only when the application can reach its database."""
        runtime = getattr(application.state, "auth_runtime", None)
        if runtime is None:
            return JSONResponse(status_code=503, content={"status": "not_ready"})
        try:
            check_database_connection(runtime.database_engine)
        except DatabaseConnectionError:
            return JSONResponse(status_code=503, content={"status": "not_ready"})
        return JSONResponse(status_code=200, content={"status": "ready"})

    return application


app = create_app()
