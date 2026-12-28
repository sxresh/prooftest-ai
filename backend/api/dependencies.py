"""Reusable authentication dependencies for protected API routes."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from uuid import UUID

from fastapi import Depends, Request, Response
from fastapi.routing import APIRoute
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

SESSION_COOKIE_NAME = "__Host-pt_session"


class SessionActivityRoute(APIRoute):
    """Renew only after authorization, request checks and response validation succeed."""

    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            response = await handler(request)
            if 200 <= response.status_code < 300:
                try:
                    await run_in_threadpool(
                        request.app.state.auth_runtime.sessions.validate_session,
                        request.cookies.get(SESSION_COOKIE_NAME, ""),
                        touch=True,
                    )
                except SQLAlchemyError:
                    # A completed write must not appear to have failed and invite a retry.
                    logging.getLogger(__name__).warning("Session idle renewal failed")
            return response

        return handle


@dataclass(frozen=True)
class AuthenticatedPrincipal:
    """Minimal authenticated identity exposed to route handlers."""

    user_id: UUID


class SessionAuthenticationRequired(Exception):
    """Raised when a request has no valid application session."""


class AuthenticationRuntimeUnavailable(Exception):
    """Raised when session storage is unavailable."""


class FrontendOriginNotAllowed(Exception):
    """Raised when a request Origin is missing or outside the configured allowlist."""


def get_authenticated_principal(request: Request) -> AuthenticatedPrincipal:
    """Validate the session cookie without exposing its raw token or touching idle expiry."""
    raw_session_token = request.cookies.get(SESSION_COOKIE_NAME, "")
    try:
        session = request.app.state.auth_runtime.sessions.validate_session(
            raw_session_token,
            touch=False,
        )
    except SQLAlchemyError:
        raise AuthenticationRuntimeUnavailable from None
    if session is None:
        raise SessionAuthenticationRequired
    return AuthenticatedPrincipal(user_id=session.user_id)


def require_frontend_origin(request: Request) -> None:
    """Require an exact match with one configured frontend Origin."""
    origin = request.headers.get("origin")
    if origin not in request.app.state.auth_runtime.frontend_origins:
        raise FrontendOriginNotAllowed


def get_csrf_bootstrap_token(
    request: Request,
    _principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
) -> str:
    """Retrieve the CSRF token without returning the raw session token to the route."""
    raw_session_token = request.cookies.get(SESSION_COOKIE_NAME, "")
    try:
        token = request.app.state.auth_runtime.csrf.get_token(raw_session_token)
    except SQLAlchemyError:
        raise AuthenticationRuntimeUnavailable from None
    if token is None:
        raise SessionAuthenticationRequired
    return token
