"""Single-origin Render preview. TLS terminates at Render's HTTPS edge."""

import base64
import hashlib
import json
import os
import re
from pathlib import Path

import uvicorn
from sqlalchemy.engine import make_url
from starlette.responses import FileResponse, PlainTextResponse
from starlette.staticfiles import StaticFiles

from backend.api.app import create_app
from backend.core.config import Settings, is_neon_host


def preview_settings(env, *, full=False):
    host = env.get("PROOFTEST_PUBLIC_HOST", "")
    if len(host) > 253 or not re.fullmatch(
        r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host
    ):
        raise ValueError("Expected a plain public DNS hostname")
    if env.get("PROOFTEST_ENVIRONMENT") != "production":
        raise ValueError("Production settings required")
    if full:
        if (
            env.get("PROOFTEST_ISOLATED_WORKER") != "1"
            or env.get("PROOFTEST_MODAL_BATCH") != "1"
            or env.get("PROOFTEST_GEMINI_ENABLED") != "true"
            or not env.get("GEMINI_API_KEY", "").strip()
            or not env.get("PROOFTEST_WORKER_HOST")
        ):
            raise ValueError("Missing production integration settings")
        from backend.sandbox_client import worker_host

        worker_host(env)
    elif env.get("PROOFTEST_ISOLATED_WORKER", "0") != "0":
        raise ValueError("No worker transport configured for this preview")
    elif env.get("PROOFTEST_GEMINI_ENABLED") == "true" or env.get("GEMINI_API_KEY"):
        raise ValueError("Cloud repair disabled on this preview")
    origin = "https://" + host
    pkce, csrf = [
        base64.b64decode(env[key], validate=True)
        for key in ("PROOFTEST_RENDER_PKCE", "PROOFTEST_RENDER_CSRF")
    ]
    if pkce == csrf or len(pkce) != 32 or len(csrf) != 32:
        raise ValueError("Expected independent 256-bit keys")
    config = dict(
        env,
        PROOFTEST_FRONTEND_ORIGINS=origin,
        GOOGLE_OIDC_REDIRECT_URI=origin + "/auth/callback",
        PROOFTEST_PKCE_FERNET_KEYS=base64.urlsafe_b64encode(pkce).decode(),
        PROOFTEST_CSRF_CURRENT_KEY_ID="v1",
        PROOFTEST_CSRF_KEYS_JSON=json.dumps(
            {"v1": base64.urlsafe_b64encode(csrf).decode().rstrip("=")}
        ),
    )
    settings = Settings.from_mapping(config)
    settings.require_auth_runtime()
    db = make_url(settings.database_url)
    if not is_neon_host(db.host) or not db.host.split(".")[0].endswith("-pooler"):
        raise ValueError("Pooled Neon runtime required")
    return settings


class Edge:
    def __init__(self, app, origin, policy):
        self.app = app
        self.origin = origin.encode()
        self.policy = policy

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = dict(scope["headers"])
        path = scope["path"]
        if (
            path not in ("/ready", "/health")
            and b"https://" + headers.get(b"host", b"") != self.origin
        ):
            return await PlainTextResponse("Unknown host", status_code=400)(scope, receive, send)
        # Browsers can omit Origin on a same-origin CSRF bootstrap GET.
        if (
            path == "/auth/csrf"
            and scope["method"] == "GET"
            and b"origin" not in headers
            and headers.get(b"sec-fetch-site") == b"same-origin"
            and headers.get(b"sec-fetch-mode") in (b"cors", b"same-origin")
        ):
            scope = dict(scope, headers=[*scope["headers"], (b"origin", self.origin)])

        async def secure(message):
            if message["type"] == "http.response.start":
                out = message["headers"]
                out.extend(
                    [
                        (b"strict-transport-security", b"max-age=86400"),
                        (b"x-content-type-options", b"nosniff"),
                        (b"referrer-policy", b"no-referrer"),
                        (b"x-frame-options", b"DENY"),
                    ]
                )
                if not path.startswith(("/auth/", "/api/")):
                    out.append((b"content-security-policy", self.policy))
            await send(message)

        await self.app(scope, receive, secure)


def make_preview(settings, directory):
    app = create_app(settings=settings)
    index = directory / "index.html"
    script = re.findall(rb"<script>(.*?)</script>", index.read_bytes(), re.S)
    if len(script) != 1:
        raise ValueError("Unexpected UI bootstrap")
    digest = base64.b64encode(hashlib.sha256(script[0].replace(b"\r\n", b"\n")).digest())
    policy = (
        b"default-src 'self'; script-src 'self' 'sha256-"
        + digest
        + b"'; style-src 'self' 'unsafe-inline'; font-src 'self' data:; img-src 'self' data: blob:; "
        b"worker-src 'self' blob:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    )
    app.add_middleware(Edge, origin=settings.frontend_origins[0], policy=policy)
    app.mount("/assets", StaticFiles(directory=directory / "assets"))

    @app.get("/favicon.svg", include_in_schema=False)
    def icon():
        return FileResponse(directory / "favicon.svg")

    @app.get("/privacy", include_in_schema=False)
    def privacy():
        return FileResponse(directory / "privacy.html")

    @app.get("/terms", include_in_schema=False)
    def terms():
        return FileResponse(directory / "terms.html")

    @app.get("/", include_in_schema=False)
    @app.get("/login", include_in_schema=False)
    @app.get("/how-it-works", include_in_schema=False)
    @app.get("/app", include_in_schema=False)
    @app.get("/app/{rest:path}", include_in_schema=False)
    def shell():
        return FileResponse(index, headers={"Cache-Control": "no-store"})

    return app


if __name__ == "__main__":
    try:
        application = make_preview(preview_settings(os.environ), Path("/app/ui"))
    except Exception:
        raise SystemExit("Invalid preview configuration. Check service settings.") from None
    uvicorn.run(
        application,
        host="0.0.0.0",
        port=int(os.getenv("PORT", "10000")),
        proxy_headers=False,
        access_log=False,
        limit_concurrency=4,
        timeout_keep_alive=2,
    )
