"""API middleware configured from the validated application runtime."""

from __future__ import annotations

from collections.abc import Callable

from starlette.middleware.cors import CORSMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

OriginProvider = Callable[[], tuple[str, ...]]


class RuntimeCORSMiddleware:
    """Apply Starlette CORS policy using the app-lifespan frontend allowlist."""

    def __init__(self, app: ASGIApp, *, origins_provider: OriginProvider) -> None:
        self.app = app
        self._origins_provider = origins_provider
        self._cors_by_policy: dict[tuple[tuple[str, ...], tuple[str, ...]], CORSMiddleware] = {}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        origins = self._origins_provider()
        if not origins:
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        methods = (
            ("GET", "POST", "DELETE")
            if path == "/api/v1/analyses" or path.startswith("/api/v1/analyses/")
            else ("GET", "POST")
        )
        policy = (origins, methods)
        cors = self._cors_by_policy.get(policy)
        if cors is None:
            cors = CORSMiddleware(
                self.app,
                allow_origins=list(origins),
                allow_credentials=True,
                allow_methods=list(methods),
                allow_headers=["X-CSRF-Token"],
            )
            self._cors_by_policy[policy] = cors
        await cors(scope, receive, send)
