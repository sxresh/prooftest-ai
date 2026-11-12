"""FastAPI application entry point."""

from __future__ import annotations

from fastapi import FastAPI

from backend.core.config import get_settings


def create_app() -> FastAPI:
    """Create the minimal API application."""
    settings = get_settings()
    application = FastAPI(title=settings.app_name)

    @application.get("/health")
    def health() -> dict[str, str]:
        """Return a non-sensitive liveness response."""
        return {"status": "ok"}

    return application


app = create_app()
