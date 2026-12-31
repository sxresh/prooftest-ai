import base64
import secrets

import pytest
from fastapi.testclient import TestClient

from backend.preview import make_preview, preview_settings


def config():
    return dict(
        PROOFTEST_ENVIRONMENT="production",
        PROOFTEST_PUBLIC_HOST="app.example.org",
        GOOGLE_OIDC_CLIENT_ID="test.apps.googleusercontent.com",
        GOOGLE_OIDC_CLIENT_SECRET="test-only",
        DATABASE_URL="postgresql+psycopg://fixture:test@ep-example-pooler.ap-southeast-1.aws.neon.tech/test",
        PROOFTEST_RENDER_PKCE=base64.b64encode(secrets.token_bytes(32)).decode(),
        PROOFTEST_RENDER_CSRF=base64.b64encode(secrets.token_bytes(32)).decode(),
    )


@pytest.mark.parametrize(
    "host", ["localhost", "evil.org:443", "user@example.org", "http://bad.org", "valid.org/app", ""]
)
def test_bad_host(host):
    with pytest.raises(ValueError):
        preview_settings(dict(config(), PROOFTEST_PUBLIC_HOST=host))


def test_independent_secrets():
    env = config()
    env["PROOFTEST_RENDER_CSRF"] = env["PROOFTEST_RENDER_PKCE"]
    with pytest.raises(ValueError):
        preview_settings(env)


def test_preview_routes(tmp_path):
    settings = preview_settings(config())
    assert settings.google_oidc_redirect_uri == "https://app.example.org/auth/callback"
    assert settings.frontend_origins == ("https://app.example.org",)
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<script>void 0</script>")
    app = make_preview(settings, tmp_path)
    client = TestClient(app, base_url="https://app.example.org")
    for path in ("/", "/app/history/id", "/login", "/how-it-works"):
        response = client.get(path)
        assert response.status_code == 200
        assert "sha256-" in response.headers["content-security-policy"]
        assert "max-age=" in response.headers["strict-transport-security"]
    assert client.get("/api/bogus").status_code == 404
    assert client.get("/login", headers={"Host": "attacker.example.org"}).status_code == 400


def test_oauth_and_csrf(tmp_path, monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    from sqlalchemy import create_engine
    from sqlalchemy.pool import StaticPool

    from backend import preview
    from backend.api.app import create_app
    from backend.persistence.models import Base

    db = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(db)
    monkeypatch.setattr(
        preview,
        "create_app",
        lambda settings: create_app(settings=settings, database_engine_factory=lambda _: db),
    )
    settings = preview_settings(config())
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<script>void 0</script>")
    with TestClient(
        make_preview(settings, tmp_path), base_url=settings.frontend_origins[0]
    ) as client:
        res = client.get("/auth/login", follow_redirects=False)
        assert res.status_code == 302
        url = urlsplit(res.headers["location"])
        assert url.hostname == "accounts.google.com"
        query = parse_qs(url.query)
        assert query["redirect_uri"] == ["https://app.example.org/auth/callback"]
        assert query["code_challenge_method"] == ["S256"]
        assert "secure" in res.headers["set-cookie"].lower()
        assert "httponly" in res.headers["set-cookie"].lower()
        for site, expected in [("same-origin", 401), ("cross-site", 403)]:
            assert (
                client.get(
                    "/auth/csrf", headers={"Sec-Fetch-Site": site, "Sec-Fetch-Mode": "cors"}
                ).status_code
                == expected
            )
