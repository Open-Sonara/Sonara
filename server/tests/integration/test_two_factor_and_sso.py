"""Two-factor sign-in with an authenticator app, and single sign-on with OpenID Connect."""

from __future__ import annotations

import json
import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from sonara.core import totp
from sonara.services import oidc
from tests.helpers import ADMIN, ApiClient, complete_setup, login

pytestmark = pytest.mark.integration

ISSUER = "https://idp.example.com/app/sonara"


def test_totp_matches_rfc_6238() -> None:
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # "12345678901234567890"
    assert totp.code_at(secret, 59 // 30) == "287082"
    assert totp.code_at(secret, 1111111109 // 30) == "081804"
    step = totp.verify(secret, "287 082", now=59)
    assert step == 1
    assert totp.verify(secret, "287082", now=59, last_step=1) is None  # no reuse
    assert totp.verify(secret, "000000", now=59) is None


# --- two-factor ----------------------------------------------------------------------------------------------


def _enable(admin: ApiClient) -> tuple[str, list[str]]:
    assert admin.post("/api/v1/auth/2fa/setup", json={"password": "wrong-password"}).status_code == 422
    setup = admin.post("/api/v1/auth/2fa/setup", json={"password": ADMIN["password"]}).json()
    assert setup["otpauth_url"].startswith("otpauth://totp/Sonara%3Aadmin?secret=")
    assert setup["qr_svg"].lstrip().startswith("<svg")
    assert admin.post("/api/v1/auth/2fa/enable", json={"code": "123456"}).status_code == 422
    code = totp.code_at(setup["secret"], totp.current_step())
    r = admin.post("/api/v1/auth/2fa/enable", json={"code": code})
    assert r.status_code == 200, r.text
    return setup["secret"], r.json()["recovery_codes"]


def test_two_factor_sign_in(app: Any, client: TestClient) -> None:
    admin = complete_setup(client)
    with TestClient(app, base_url="http://testserver") as other:
        second = login(other, "admin", ADMIN["password"])
        secret, recovery = _enable(admin)
        assert len(recovery) == 10 and len(set(recovery)) == 10
        assert second.get("/api/v1/auth/me").status_code == 401  # other sessions were signed out
    status = admin.get("/api/v1/auth/2fa").json()
    assert status["enabled"] is True and status["recovery_codes_left"] == 10 and status["available"] is True
    assert admin.get("/api/v1/auth/me").json()["user"]["two_factor_enabled"] is True
    assert admin.post("/api/v1/auth/2fa/setup", json={"password": ADMIN["password"]}).status_code == 409

    with TestClient(app, base_url="http://testserver") as c:
        r = c.post("/api/v1/auth/login", json={"username": "admin", "password": ADMIN["password"]})
        assert r.status_code == 401 and r.json()["error"]["code"] == "two_factor_required"
        challenge = r.json()["error"]["details"]["challenge"]
        assert "sonara_session" not in c.cookies
        # The code that turned 2FA on can't be used again; the next one can.
        used = totp.code_at(secret, totp.current_step())
        reused = c.post("/api/v1/auth/login/2fa", json={"challenge": challenge, "code": used})
        assert reused.status_code == 401 and reused.json()["error"]["code"] == "invalid_code"
        nxt = totp.code_at(secret, totp.current_step() + 1)
        r = c.post("/api/v1/auth/login/2fa", json={"challenge": challenge, "code": nxt})
        assert r.status_code == 200, r.text
        assert r.json()["user"]["username"] == "admin" and "sonara_session" in c.cookies
        # The challenge is single-use.
        again = c.post("/api/v1/auth/login/2fa", json={"challenge": challenge, "code": nxt})
        assert again.status_code == 401 and again.json()["error"]["code"] == "challenge_expired"

    # A recovery code works once, and the user hears about it.
    with TestClient(app, base_url="http://testserver") as c:
        challenge = c.post("/api/v1/auth/login", json={"username": "admin", "password": ADMIN["password"]}).json()[
            "error"]["details"]["challenge"]  # fmt: skip
        r = c.post("/api/v1/auth/login/2fa", json={"challenge": challenge, "code": recovery[0].upper()})
        assert r.status_code == 200, r.text
        challenge = c.post("/api/v1/auth/login", json={"username": "admin", "password": ADMIN["password"]}).json()[
            "error"]["details"]["challenge"]  # fmt: skip
        assert (
            c.post("/api/v1/auth/login/2fa", json={"challenge": challenge, "code": recovery[0]}).status_code
            == 401
        )
        # Five wrong codes close the challenge.
        for _ in range(4):
            assert (
                c.post("/api/v1/auth/login/2fa", json={"challenge": challenge, "code": "999999"}).status_code
                == 401
            )
        r = c.post("/api/v1/auth/login/2fa", json={"challenge": challenge, "code": recovery[1]})
        assert r.status_code == 401 and r.json()["error"]["code"] == "challenge_expired"
    titles = [n["title"] for n in admin.get("/api/v1/notifications").json()["items"]]
    assert "A recovery code was used to sign in" in titles
    assert admin.get("/api/v1/auth/2fa").json()["recovery_codes_left"] == 9

    fresh = admin.post("/api/v1/auth/2fa/recovery-codes", json={"password": ADMIN["password"]}).json()[
        "recovery_codes"
    ]
    assert len(fresh) == 10 and recovery[1] not in fresh

    # Turning it off needs the password and a code.
    assert (
        admin.post(
            "/api/v1/auth/2fa/disable", json={"password": ADMIN["password"], "code": "000000"}
        ).status_code
        == 422
    )
    r = admin.post("/api/v1/auth/2fa/disable", json={"password": ADMIN["password"], "code": fresh[0]})
    assert r.status_code == 204
    assert admin.get("/api/v1/auth/2fa").json()["enabled"] is False
    with TestClient(app, base_url="http://testserver") as c:
        login(c, "admin", ADMIN["password"])  # plain password sign-in again


def test_admin_resets_two_factor(app: Any, client: TestClient) -> None:
    admin = complete_setup(client)
    user = admin.post(
        "/api/v1/users", json={"username": "lee", "password": "lee-password-1", "roles": ["user"]}
    ).json()
    with TestClient(app, base_url="http://testserver") as c:
        lee = login(c, "lee", "lee-password-1")
        setup = lee.post("/api/v1/auth/2fa/setup", json={"password": "lee-password-1"}).json()
        lee.post("/api/v1/auth/2fa/enable", json={"code": totp.code_at(setup["secret"], totp.current_step())})
        assert (
            lee.delete(f"/api/v1/users/{admin.get('/api/v1/auth/me').json()['user']['id']}/2fa").status_code
            == 403
        )
    assert admin.get(f"/api/v1/users/{user['id']}").json()["two_factor_enabled"] is True
    assert admin.delete(f"/api/v1/users/{user['id']}/2fa").status_code == 204
    assert admin.get(f"/api/v1/users/{user['id']}").json()["two_factor_enabled"] is False
    with TestClient(app, base_url="http://testserver") as c:
        lee = login(c, "lee", "lee-password-1")
        notes = lee.get("/api/v1/notifications").json()["items"]
        assert notes[0]["title"] == "Two-factor sign-in was turned off by an administrator"


# --- single sign-on ------------------------------------------------------------------------------------------


class FakeIdP:
    def __init__(self) -> None:
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key()))
        self.jwks = {"keys": [{**jwk, "kid": "k1", "alg": "RS256", "use": "sig"}]}
        self.nonce = ""
        self.claims: dict[str, Any] = {}
        self.token_overrides: dict[str, Any] = {}
        self.algorithm = "RS256"
        self.token_requests: list[httpx.Request] = []

    def id_token(self) -> str:
        now = int(time.time())
        claims = {"iss": ISSUER, "aud": "sonara", "iat": now, "exp": now + 300, "nonce": self.nonce,
                  **self.claims, **self.token_overrides}  # fmt: skip
        if self.algorithm == "HS256":
            return jwt.encode(claims, "shared-secret-that-should-never-work", algorithm="HS256")
        return jwt.encode(claims, self.key, algorithm="RS256", headers={"kid": "k1"})

    def handle(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == f"{ISSUER}/.well-known/openid-configuration":
            return httpx.Response(200, json={
                "issuer": ISSUER, "authorization_endpoint": "https://idp.example.com/authorize",
                "token_endpoint": "https://idp.example.com/token", "jwks_uri": "https://idp.example.com/jwks",
                "userinfo_endpoint": "https://idp.example.com/userinfo",
                "token_endpoint_auth_methods_supported": ["client_secret_basic"],
            })  # fmt: skip
        if url == "https://idp.example.com/jwks":
            return httpx.Response(200, json=self.jwks)
        if url == "https://idp.example.com/token":
            self.token_requests.append(request)
            return httpx.Response(
                200, json={"id_token": self.id_token(), "access_token": "at", "token_type": "Bearer"}
            )
        if url == "https://idp.example.com/userinfo":
            return httpx.Response(
                200, json={"sub": self.claims.get("sub"), "groups": self.claims.get("groups", [])}
            )
        return httpx.Response(404)


@pytest.fixture
def idp(monkeypatch: pytest.MonkeyPatch) -> FakeIdP:
    fake = FakeIdP()
    monkeypatch.setattr(oidc, "transport", httpx.MockTransport(fake.handle))
    return fake


def _configure(admin: ApiClient, **extra: Any) -> None:
    body = {"enabled": True, "provider_name": "Authentik", "issuer": ISSUER, "client_id": "sonara", **extra}
    r = admin.put("/api/v1/settings/oidc", json=body)
    assert r.status_code == 200, r.text


def _sign_in(c: TestClient, idp: FakeIdP, *, next_path: str | None = None, start: str | None = None,
             **claims: Any) -> httpx.Response:  # fmt: skip
    if start is None:
        r = c.get(
            "/api/v1/auth/oidc/start",
            params={"next": next_path} if next_path else None,
            follow_redirects=False,
        )
        assert r.status_code == 303, r.text
        start = r.headers["location"]
    query = parse_qs(urlsplit(start).query)
    assert query["code_challenge_method"] == ["S256"] and query["client_id"] == ["sonara"]
    assert query["redirect_uri"] == ["http://testserver/api/v1/auth/oidc/callback"]
    idp.nonce, idp.claims = query["nonce"][0], claims
    return c.get("/api/v1/auth/oidc/callback", params={"code": "the-code", "state": query["state"][0]},
                 follow_redirects=False)  # fmt: skip


def test_single_sign_on(app: Any, client: TestClient, idp: FakeIdP) -> None:
    admin = complete_setup(client)
    assert client.get("/api/v1/auth/oidc").json() == {"enabled": False, "provider_name": None}
    assert (
        admin.put("/api/v1/settings/oidc", json={"enabled": True}).status_code == 422
    )  # needs issuer and client
    assert admin.put("/api/v1/settings/oidc", json={"issuer": "http://idp.example.com"}).status_code == 422
    _configure(admin)
    assert client.get("/api/v1/auth/oidc").json() == {"enabled": True, "provider_name": "Authentik"}

    with TestClient(app, base_url="http://testserver") as c:
        # Nobody is linked and automatic registration is off.
        r = _sign_in(c, idp, sub="u-jamie", preferred_username="Jamie", email="jamie@example.com",
                     email_verified=True, name="Jamie Doe")  # fmt: skip
        assert r.headers["location"] == "/login?error=no_account"

    _configure(admin, auto_register=True)
    with TestClient(app, base_url="http://testserver") as c:
        r = _sign_in(c, idp, next_path="/stats", sub="u-jamie", preferred_username="Jamie",
                     email="jamie@example.com", email_verified=True, name="Jamie Doe")  # fmt: skip
        assert r.status_code == 303 and r.headers["location"] == "/stats", r.text
        me = c.get("/api/v1/auth/me").json()["user"]
        assert (me["username"], me["display_name"], me["email"], me["password_set"]) == (
            "jamie", "Jamie Doe", "jamie@example.com", False)  # fmt: skip
        assert me["roles"] == ["user"]
        csrf = c.cookies.get("sonara_csrf")
        identities = c.get("/api/v1/me/identities").json()["items"]
        assert [i["issuer"] for i in identities] == [ISSUER]
        # The only way in can't be removed until there's a password; setting the first needs no current one.
        assert (
            c.delete(
                f"/api/v1/me/identities/{identities[0]['id']}", headers={"X-CSRF-Token": csrf}
            ).status_code
            == 409
        )
        r = c.post(
            "/api/v1/auth/password", json={"new_password": "jamie-chose-this"}, headers={"X-CSRF-Token": csrf}
        )
        assert r.status_code == 204, r.text
    # The client secret is sent with HTTP Basic, and the PKCE verifier with the code.
    sent = parse_qs(idp.token_requests[-1].content.decode())
    assert sent["code_verifier"] and sent["code"] == ["the-code"] and "client_secret" not in sent

    with TestClient(app, base_url="http://testserver") as c:
        # Signing in again finds the same account; open redirects are refused.
        r = _sign_in(c, idp, next_path="//evil.example/", sub="u-jamie", preferred_username="Jamie")
        assert r.headers["location"] == "/"
        assert c.get("/api/v1/auth/me").json()["user"]["username"] == "jamie"

    with TestClient(app, base_url="http://testserver") as c:
        # Finishing in a browser that didn't start the sign-in fails.
        start = c.get("/api/v1/auth/oidc/start", follow_redirects=False).headers["location"]
    with TestClient(app, base_url="http://testserver") as other:
        assert _sign_in(other, idp, start=start, sub="u-jamie").headers["location"] == "/login?error=expired"

    for override, error in (({"nonce": "other"}, "invalid_token"), ({"exp": int(time.time()) - 3600}, "invalid_token"),
                            ({"aud": "someone-else"}, "invalid_token"), ({"iss": "https://evil.example"}, "invalid_token")):  # fmt: skip
        idp.token_overrides = override
        with TestClient(app, base_url="http://testserver") as c:
            assert _sign_in(c, idp, sub="u-jamie").headers["location"] == f"/login?error={error}"
    idp.token_overrides, idp.algorithm = {}, "HS256"
    with TestClient(app, base_url="http://testserver") as c:
        assert _sign_in(c, idp, sub="u-jamie").headers["location"] == "/login?error=invalid_token"
    idp.algorithm = "RS256"

    # Group restriction (groups come from the userinfo endpoint here).
    _configure(admin, auto_register=True, allowed_groups=["family"])
    with TestClient(app, base_url="http://testserver") as c:
        assert (
            _sign_in(c, idp, sub="u-out", groups=["music"]).headers["location"] == "/login?error=not_allowed"
        )
        assert (
            _sign_in(c, idp, sub="u-in", preferred_username="in", groups=["family"]).headers["location"]
            == "/"
        )


def test_link_and_email_matching(app: Any, client: TestClient, idp: FakeIdP) -> None:
    admin = complete_setup(client)
    admin.patch("/api/v1/me", json={"email": "admin@example.com"})
    _configure(admin, link_by_email=True)
    # An address an administrator set is trusted; one a user typed in themselves isn't.
    admin.post("/api/v1/users", json={"username": "robin", "password": "robin-password-1", "email": "robin@example.com",
                                      "roles": ["user"]})  # fmt: skip
    admin.post(
        "/api/v1/users", json={"username": "mallory", "password": "mallory-password", "roles": ["user"]}
    )
    with TestClient(app, base_url="http://testserver") as c:
        mallory = login(c, "mallory", "mallory-password")
        assert (
            mallory.patch("/api/v1/me", json={"email": "alice@example.com"}).json()["email"]
            == "alice@example.com"
        )

    with TestClient(app, base_url="http://testserver") as c:
        r = _sign_in(c, idp, sub="u-unverified", email="robin@example.com", email_verified=False)
        assert r.headers["location"] == "/login?error=no_account"
        r = _sign_in(c, idp, sub="u-robin", email="Robin@Example.com", email_verified=True)
        assert r.headers["location"] == "/"
        assert c.get("/api/v1/auth/me").json()["user"]["username"] == "robin"
        notes = c.get("/api/v1/notifications").json()["items"]
        assert notes[0]["title"] == "A single sign-on account was linked to yours"
    with TestClient(app, base_url="http://testserver") as c:
        # Pre-hijack: Alice signing in must not land in the account Mallory pointed at her address.
        assert _sign_in(c, idp, sub="u-alice", email="alice@example.com", email_verified=True).headers["location"] == (
            "/login?error=no_account")  # fmt: skip
        # Administrators (and accounts with two-factor sign-in) are never linked automatically.
        assert _sign_in(c, idp, sub="u-admin", email="admin@example.com", email_verified=True).headers["location"] == (
            "/login?error=no_account")  # fmt: skip

    # A signed-in user links another provider account from settings.
    r = admin.post("/api/v1/auth/oidc/link")
    assert r.status_code == 200, r.text
    r = _sign_in(admin.client, idp, start=r.json()["url"], sub="u-admin-2")
    assert r.headers["location"] == "/settings/account?linked=1"
    linked = admin.get("/api/v1/me/identities").json()["items"]
    assert len(linked) == 1
    # That provider account now signs in as the admin.
    with TestClient(app, base_url="http://testserver") as c:
        assert _sign_in(c, idp, sub="u-admin-2").headers["location"] == "/"
        assert c.get("/api/v1/auth/me").json()["user"]["username"] == "admin"
    assert admin.delete(f"/api/v1/me/identities/{linked[0]['id']}").status_code == 204
