"""Authentication routes."""

from __future__ import annotations

from hashlib import sha256
from uuid import uuid4

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import JSONResponse, RedirectResponse, Response
from sqlalchemy.exc import SQLAlchemyError

from backend.api.dependencies import (
    SESSION_COOKIE_NAME,
    AuthenticatedPrincipal,
    AuthenticationRuntimeUnavailable,
    get_authenticated_principal,
    get_csrf_bootstrap_token,
    require_frontend_origin,
)
from backend.api.schemas import APIErrorResponse, CSRFTokenResponse
from backend.security.github_oauth import GitHubError, GitHubOAuth
from backend.security.google_oidc import GoogleOIDCError
from backend.security.oidc_transactions import (
    OIDCTransactionError,
    browser_binding_cookie_name_from_state,
)
from backend.security.sessions import ABSOLUTE_LIFETIME

router = APIRouter(prefix="/auth", tags=["authentication"])


@router.get("/providers")
def providers() -> Response:
    return JSONResponse(
        {"github": GitHubOAuth.configured() is not None},
        headers={"Cache-Control": "no-store"},
    )


@router.get("/github/login")
def github_login(request: Request) -> Response:
    provider = GitHubOAuth.configured()
    if not provider:
        return Response(status_code=404)
    return _start(request, provider)


@router.get(
    "/login",
    status_code=status.HTTP_302_FOUND,
    response_class=RedirectResponse,
    responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": APIErrorResponse}},
)
def login(request: Request) -> Response:
    """Start Google OIDC using one persisted transaction and its binding cookie."""
    return _start(request, None)


def _start(request: Request, github: GitHubOAuth | None) -> Response:
    runtime = request.app.state.auth_runtime
    try:
        credentials = runtime.oidc_transactions.create_transaction()
        authorization_url = (
            github.authorize(credentials.state, credentials.pkce_challenge)
            if github
            else runtime.google_oidc.build_authorization_url(credentials)
        )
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
        key=credentials.browser_binding_cookie_name + ("_github" if github else ""),
        value=credentials.browser_binding_value,
        expires=credentials.expires_at,
        path="/",
        secure=True,
        httponly=True,
        samesite="lax",
    )
    return response


def _callback_error(
    request_id: str,
    code: str,
    message: str,
    response_status: int,
    cookie_name: str | None,
) -> Response:
    error = APIErrorResponse(error={"code": code, "message": message, "request_id": request_id})
    response = JSONResponse(
        status_code=response_status,
        content=error.model_dump(mode="json"),
    )
    if cookie_name is not None:
        response.delete_cookie(
            key=cookie_name,
            path="/",
            secure=True,
            httponly=True,
            samesite="lax",
        )
    return response


def _clear_transaction_cookie(response: Response, cookie_name: str) -> Response:
    response.delete_cookie(
        key=cookie_name,
        path="/",
        secure=True,
        httponly=True,
        samesite="lax",
    )
    return response


@router.get(
    "/callback",
    responses={
        status.HTTP_400_BAD_REQUEST: {"model": APIErrorResponse},
        status.HTTP_502_BAD_GATEWAY: {"model": APIErrorResponse},
        status.HTTP_503_SERVICE_UNAVAILABLE: {"model": APIErrorResponse},
    },
)
def callback(request: Request) -> Response:
    return _finish(request, None)


@router.get("/github/callback")
def github_callback(request: Request) -> Response:
    provider = GitHubOAuth.configured()
    if not provider:
        return Response(status_code=404)
    return _finish(request, provider)


def _finish(request: Request, github: GitHubOAuth | None) -> Response:
    request_id = str(uuid4())
    state_values = request.query_params.getlist("state")
    state = state_values[0] if len(state_values) == 1 else ""
    cookie_name = browser_binding_cookie_name_from_state(state)
    if cookie_name is None:
        return _callback_error(
            request_id,
            "invalid_authentication_request",
            "Authentication request is invalid.",
            status.HTTP_400_BAD_REQUEST,
            None,
        )

    if github:
        cookie_name += "_github"
    binding_value = request.cookies.get(cookie_name, "")
    runtime = request.app.state.auth_runtime
    try:
        transaction = runtime.oidc_transactions.consume_transaction(state, binding_value)
    except OIDCTransactionError:
        return _callback_error(
            request_id,
            "invalid_authentication_request",
            "Authentication request is invalid.",
            status.HTTP_400_BAD_REQUEST,
            cookie_name,
        )
    except SQLAlchemyError:
        return _callback_error(
            request_id,
            "authentication_unavailable",
            "Authentication is temporarily unavailable.",
            status.HTTP_503_SERVICE_UNAVAILABLE,
            cookie_name,
        )

    if transaction is None:
        return _callback_error(
            request_id,
            "invalid_authentication_request",
            "Authentication request is invalid.",
            status.HTTP_400_BAD_REQUEST,
            cookie_name,
        )

    error_values = request.query_params.getlist("error")
    if error_values:
        if len(error_values) != 1 or not error_values[0]:
            return _callback_error(
                request_id,
                "invalid_authentication_request",
                "Authentication request is invalid.",
                status.HTTP_400_BAD_REQUEST,
                cookie_name,
            )
        origin = runtime.frontend_origin
        return _clear_transaction_cookie(
            RedirectResponse(f"{origin}/?auth=failed", status_code=status.HTTP_302_FOUND),
            cookie_name,
        )

    code_values = request.query_params.getlist("code")
    if len(code_values) != 1 or not code_values[0]:
        return _callback_error(
            request_id,
            "invalid_authentication_request",
            "Authentication request is invalid.",
            status.HTTP_400_BAD_REQUEST,
            cookie_name,
        )

    try:
        identity = (
            github.exchange(code_values[0], transaction.pkce_verifier)
            if github
            else runtime.google_oidc.exchange_code_and_verify_identity(code_values[0], transaction)
        )
    except (GitHubError, GoogleOIDCError):
        return _callback_error(
            request_id,
            "authentication_provider_failed",
            "Authentication could not be completed.",
            status.HTTP_502_BAD_GATEWAY,
            cookie_name,
        )

    try:
        user_id = runtime.identities.get_or_create_user_id(identity.issuer, identity.subject)
        session = runtime.sessions.create_session(user_id)
        runtime.profiles.put(session.session_token, identity.name, identity.email)
    except SQLAlchemyError:
        return _callback_error(
            request_id,
            "authentication_unavailable",
            "Authentication is temporarily unavailable.",
            status.HTTP_503_SERVICE_UNAVAILABLE,
            cookie_name,
        )

    origin = runtime.frontend_origin
    response = RedirectResponse(f"{origin}/app", status_code=status.HTTP_302_FOUND)
    response.set_cookie(
        key="__Host-pt_session",
        value=session.session_token,
        expires=session.created_at + ABSOLUTE_LIFETIME,
        path="/",
        secure=True,
        httponly=True,
        samesite="lax",
    )
    return _clear_transaction_cookie(response, cookie_name)


@router.get(
    "/csrf",
    response_model=CSRFTokenResponse,
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": APIErrorResponse},
        status.HTTP_403_FORBIDDEN: {"model": APIErrorResponse},
        status.HTTP_503_SERVICE_UNAVAILABLE: {"model": APIErrorResponse},
    },
)
def csrf_bootstrap(
    _origin: None = Depends(require_frontend_origin),
    csrf_token: str = Depends(get_csrf_bootstrap_token),
) -> Response:
    """Return the current session-bound CSRF token without extending the session."""
    response = JSONResponse(
        status_code=status.HTTP_200_OK,
        content=CSRFTokenResponse(csrf_token=csrf_token).model_dump(mode="json"),
    )
    response.headers["Cache-Control"] = "no-store, private"
    response.headers["Pragma"] = "no-cache"
    response.headers["Vary"] = "Cookie"
    return response


def _logout_error(status_code: int, code: str, message: str, *, clear_cookie: bool) -> Response:
    error = APIErrorResponse(error={"code": code, "message": message, "request_id": str(uuid4())})
    response = JSONResponse(status_code=status_code, content=error.model_dump(mode="json"))
    if clear_cookie:
        response.delete_cookie(
            key=SESSION_COOKIE_NAME,
            path="/",
            secure=True,
            httponly=True,
            samesite="lax",
        )
    return response


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": APIErrorResponse},
        status.HTTP_403_FORBIDDEN: {"model": APIErrorResponse},
        status.HTTP_503_SERVICE_UNAVAILABLE: {"model": APIErrorResponse},
    },
)
def logout(
    request: Request,
    _origin: None = Depends(require_frontend_origin),
) -> Response:
    """Verify the browser's CSRF proof, revoke its session, and clear the cookie."""
    runtime = request.app.state.auth_runtime
    raw_session_token = request.cookies.get(SESSION_COOKIE_NAME, "")
    try:
        session = runtime.sessions.validate_session(raw_session_token, touch=False)
    except SQLAlchemyError:
        raise AuthenticationRuntimeUnavailable from None
    if session is None:
        return _logout_error(
            status.HTTP_401_UNAUTHORIZED,
            "unauthenticated",
            "Authentication is required.",
            clear_cookie=True,
        )

    csrf_token = request.headers.get("x-csrf-token", "")
    try:
        verification = runtime.csrf.verify(raw_session_token, csrf_token)
    except SQLAlchemyError:
        raise AuthenticationRuntimeUnavailable from None
    if not verification.valid:
        return _logout_error(
            status.HTTP_403_FORBIDDEN,
            "csrf_invalid",
            "CSRF validation failed.",
            clear_cookie=False,
        )

    try:
        # A false result after validation represents an already-revoked or removed row;
        # the request has already proved possession of the session-bound CSRF token.
        runtime.sessions.revoke_session(raw_session_token)
        runtime.profiles.remove(raw_session_token)
    except SQLAlchemyError:
        raise AuthenticationRuntimeUnavailable from None

    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        secure=True,
        httponly=True,
        samesite="lax",
    )
    return response


@router.get("/profile-key")
def profile_key(
    request: Request,
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
) -> JSONResponse:
    """Return optional display claims for the current validated session."""
    key = sha256(b"prooftest.device-profile.v1:" + principal.user_id.bytes).hexdigest()
    return JSONResponse(
        {
            "key": key,
            "google": request.app.state.auth_runtime.profiles.get(
                request.cookies[SESSION_COOKIE_NAME]
            ),
        },
        headers={"Cache-Control": "no-store, private", "Vary": "Cookie"},
    )
