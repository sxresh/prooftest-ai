"""Optional GitHub OAuth sign-in. No repository permissions."""

import os
from dataclasses import dataclass, field
from urllib.parse import urlencode, urlsplit

import httpx


class GitHubError(Exception):
    pass


@dataclass(frozen=True)
class GitHubIdentity:
    subject: str
    name: str
    issuer: str = "https://github.com"
    email: str = ""


@dataclass(frozen=True)
class GitHubOAuth:
    client_id: str
    secret: str = field(repr=False)
    callback: str

    @classmethod
    def configured(cls):
        client, secret, callback = (
            os.getenv("PROOFTEST_GITHUB_" + key, "").strip()
            for key in ("CLIENT_ID", "CLIENT_SECRET", "CALLBACK_URL")
        )
        try:
            url = urlsplit(callback)
            if (
                client
                and secret
                and url.scheme == "https"
                and url.hostname
                and not url.username
                and not url.query
                and not url.fragment
                and url.path == "/auth/github/callback"
            ):
                return cls(client, secret, callback)
        except ValueError:
            pass
        return None

    def authorize(self, state: str, challenge: str) -> str:
        return "https://github.com/login/oauth/authorize?" + urlencode(
            {
                "client_id": self.client_id,
                "redirect_uri": self.callback,
                "state": state,
                "scope": "read:user",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )

    def exchange(self, code: str, verifier: str, *, transport=None) -> GitHubIdentity:
        try:
            with httpx.Client(
                transport=transport,
                timeout=8,
                trust_env=False,
                headers={"Accept": "application/json"},
            ) as client:
                data = (
                    client.post(
                        "https://github.com/login/oauth/access_token",
                        data={
                            "client_id": self.client_id,
                            "client_secret": self.secret,
                            "redirect_uri": self.callback,
                            "code": code,
                            "code_verifier": verifier,
                        },
                    )
                    .raise_for_status()
                    .json()
                )
                token = data["access_token"]
                if (
                    not isinstance(token, str)
                    or not token.isascii()
                    or not token.isprintable()
                    or not token.strip()
                    or data.get("scope") != "read:user"
                ):
                    raise GitHubError
                user = (
                    client.get(
                        "https://api.github.com/user",
                        headers={"Authorization": f"Bearer {token}"},
                    )
                    .raise_for_status()
                    .json()
                )
                uid, login = user["id"], user["login"]
                if type(uid) is not int or uid <= 0 or not isinstance(login, str) or not login:
                    raise GitHubError
                return GitHubIdentity(str(uid), login)
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            raise GitHubError from None
