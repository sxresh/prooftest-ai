from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from backend.security.github_oauth import GitHubError, GitHubOAuth

provider = GitHubOAuth("client", "dummy", "https://example.org/auth/github/callback")


def test_disabled(monkeypatch):
    monkeypatch.delenv("PROOFTEST_GITHUB_CLIENT_SECRET", raising=False)
    assert GitHubOAuth.configured() is None


def test_sign_in():
    args = parse_qs(urlsplit(provider.authorize("state", "challenge")).query)
    assert args["scope"] == ["read:user"]
    assert args["state"] == ["state"]
    assert args["code_challenge_method"] == ["S256"]
    assert args["code_challenge"] == ["challenge"]

    def respond(request):
        if request.method == "POST":
            assert b"code_verifier=proof" in request.content
            return httpx.Response(200, json={"access_token": "mock", "scope": "read:user"})
        assert request.headers["authorization"] == "Bearer mock"
        return httpx.Response(200, json={"login": "sample", "id": 123, "email": "ignored"})

    identity = provider.exchange("code", "proof", transport=httpx.MockTransport(respond))
    assert (identity.issuer, identity.subject, identity.email) == (
        "https://github.com",
        "123",
        "",
    )


@pytest.mark.parametrize(
    "data", [{}, {"access_token": "mock", "scope": "repo"}, {"error": "denied"}]
)
def test_invalid_exchange(data):
    with pytest.raises(GitHubError):
        provider.exchange(
            "code",
            "proof",
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json=data)),
        )
