"""Authentication initiation routes."""

from __future__ import annotations

from uuid import uuid4

from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse, RedirectResponse, Response
from sqlalchemy.exc import SQLAlchemyError

from backend.api.schemas import APIErrorResponse
from backend.security.google_oidc import GoogleOIDCError

router = APIRouter(prefix="/auth", tags=["authentication"])


@router.get(
    "/login",
    status_code=status.HTTP_302_FOUND,
    response_class=RedirectResponse,
    responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": APIErrorResponse}},
)
def login(request: Request) -> Response:
    """Start Google OIDC using one persisted transaction and its binding cookie."""
    runtime = request.app.state.auth_runtime
    try:
        credentials = runtime.oidc_transactions.create_transaction()
        authorization_url = runtime.google_oidc.build_authorization_url(credentials)
    except (SQLAlchemyError, GoogleOIDCError):
        error = APIErrorResponse(
            error={
                "code": "authentication_unavailable",
                "message": "Authentication is temporarily unavailable.",
                "request_id": str(uuid4()),
            }
        )
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content=error.model_dump(mode="json"),
        )

    response = RedirectResponse(
        url=authorization_url,
        status_code=status.HTTP_302_FOUND,
    )
    response.set_cookie(
        key=credentials.browser_binding_cookie_name,
        value=credentials.browser_binding_value,
        expires=credentials.expires_at,
        path="/",
        secure=True,
        httponly=True,
        samesite="lax",
    )
    return response
