"""Phase 39 foundation (Subsonic apps): sign-in on ``/rest`` in every style and every refusal (10, 40, 41, 43, 44, 50,
the throttle, Subsonic apps off, maintenance, inactive accounts, demo guests, cookies ignored), the envelope in XML,
JSON and JSONP, the route (``.view``, any case, form bodies, HEAD, CORS, unknown methods), the system methods, the
credential management routes, ids and music folders, the visibility helpers, the mappers' shapes in both formats,
two pre-existing fixes (failed sign-ins audited for real; virtual tracks under folder restrictions) and migration
0082 both ways."""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from sonara import __version__
from sonara.core import totp
from sonara.core.config import get_settings
from sonara.db.migrations import alembic_config, upgrade_to_head
from sonara.db.session import get_engine
from sonara.models import (
    Album,
    Artist,
    AudioFile,
    AuditLog,
    Favorite,
    LibraryRoot,
    PlaylistMember,
    StorageLocation,
    StorageProvider,
    SubsonicBookmark,
    SubsonicCredential,
    Track,
    User,
    UserRating,
    UserTrackStatistics,
)
from sonara.services import demo, playlists
from sonara.services.storage import media
from sonara.services.subsonic import envelope, mappers, visibility
from sonara.services.subsonic.errors import SubsonicError
from tests.helpers import ADMIN, ApiClient, complete_setup, login
from tests.integration.subsonic_helpers import (
    ACCOUNT_PASSWORD,
    Account,
    Library,
    Subsonic,
    assert_xml_matches,
    find,
    find_all,
    make_account,
    make_ctx,
    parse_json,
    parse_xml,
    token_params,
)

pytestmark = pytest.mark.integration

ENVELOPE = {
    "status": "ok",
    "version": "1.16.1",
    "type": "sonara",
    "serverVersion": __version__,
    "openSubsonic": True,
}


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


@pytest.fixture
def listener(admin: ApiClient, db: Session) -> Account:
    return make_account(db)


def _settings(admin: ApiClient, **values: bool) -> None:
    current = admin.get("/api/v1/settings/subsonic").json()
    r = admin.put("/api/v1/settings/subsonic", json={**current, **values})
    assert r.status_code == 200, r.text


def _failures(db: Session) -> list[AuditLog]:
    db.expire_all()
    return list(
        db.scalars(select(AuditLog).where(AuditLog.action == "subsonic.auth_failed").order_by(AuditLog.id))
    )


# --- sign-in ------------------------------------------------------------------------------------------------------


def test_every_sign_in_style_and_the_envelope(client: TestClient, listener: Account, db: Session) -> None:
    s = Subsonic(client, listener)
    for auth in ("token", "plain", "hex", "apikey"):
        assert s.ok("ping", auth=auth) == ENVELOPE
        root = s.xml("ping", auth=auth)
        assert root.attrib == {k: str(v).lower() if isinstance(v, bool) else v for k, v in ENVELOPE.items()}
        assert list(root) == []
    # the XML declaration and the namespace are written exactly
    raw = s.request("ping", fmt=None)
    assert raw.status_code == 200 and raw.headers["content-type"] == "text/xml; charset=utf-8"
    assert raw.content.startswith(
        b'<?xml version="1.0" encoding="UTF-8"?><subsonic-response xmlns="http://subsonic.org/restapi" '
    )
    assert raw.headers["cache-control"] == "no-store"
    # the credential remembers its last use (app name and address), the API key's too
    db.expire_all()
    used = db.get(SubsonicCredential, listener.password_credential_id)
    assert used is not None and used.last_used_at is not None and used.last_client == "pytest"
    assert used.last_ip is None  # the test client's address ("testclient") isn't an IP address
    key = db.get(SubsonicCredential, listener.api_key_credential_id)
    assert key is not None and key.last_used_at is not None
    assert _failures(db) == []


def test_sign_in_refusals(client: TestClient, admin: ApiClient, listener: Account, db: Session) -> None:
    s = Subsonic(client, listener)
    bare = Subsonic(client)
    # no credentials (the admin's session cookie goes along and is ignored)
    assert "sonara_session" in client.cookies
    assert bare.error("ping")[0] == 10
    assert bare.error("ping", {"u": listener.username})[0] == 10  # no p, no t/s
    assert bare.error("ping", {"u": listener.username, "t": "abc"}) == (
        10,
        "Required parameter is missing: s",
    )
    assert bare.error("ping", {"p": "x"}) == (10, "Required parameter is missing: u")
    # conflicting mechanisms
    assert bare.error("ping", {"apiKey": listener.api_key, "u": listener.username})[0] == 43
    assert (
        bare.error("ping", {"u": listener.username, "p": listener.app_password, "t": "a", "s": "abcdef"})[0]
        == 43
    )
    # a short salt works (some apps send them); an overlong credential is a malformed parameter
    assert Subsonic(client, extra=token_params(listener.username, listener.app_password, salt="abc")).ok(
        "ping"
    )
    assert bare.error("ping", token_params(listener.username, listener.app_password, salt="s" * 257)) == (
        10, "Parameter s is longer than 256 characters.")  # fmt: skip
    # wrong credentials: 40 for passwords and tokens, 44 for keys
    wrong = Subsonic(client, extra={"u": listener.username, "p": "nope-nope-nope"})
    code, message = wrong.error("ping")
    assert code == 40 and message.startswith("Wrong username or password.") and "app password" in message
    assert bare.error("ping", {"u": "nobody", "p": listener.app_password})[0] == 40
    assert (
        bare.error("ping", {"u": listener.username, "p": ACCOUNT_PASSWORD})[0] == 40
    )  # the account password
    assert bare.error("ping", token_params(listener.username, "wrong-password"))[0] == 40
    assert bare.error("ping", {"u": listener.username, "p": "enc:zz"})[0] == 40  # malformed hex
    assert Subsonic(client, extra={"u": listener.username.upper(), "p": listener.app_password}).ok(
        "ping"
    )  # any case
    code, message = bare.error("ping", {"apiKey": "sns_unknown"})
    assert code == 44 and "Subsonic API key" in message
    sonara_key = admin.post("/api/v1/me/api-keys", json={"name": "k", "scopes": ["library:read"]}).json()[
        "token"
    ]
    code, message = bare.error("ping", {"apiKey": sonara_key})
    assert code == 44 and "Sonara API keys don't work" in message
    # token sign-in turned off → 41; passwords and keys keep working
    _settings(admin, token_auth=False)
    code, message = s.error("ping", auth="token")
    assert code == 41 and "app password" in message
    assert s.ok("ping", auth="plain") and s.ok("ping", auth="apikey")
    _settings(admin, token_auth=True)
    # every failure above that checked a credential was audited, in its own transaction
    failures = _failures(db)
    assert len(failures) >= 6
    assert {f.details["method"] for f in failures} == {"password", "token", "api_key"}
    assert all("p" not in f.details and "t" not in f.details for f in failures)
    by_listener = [f for f in failures if f.target_id == str(listener.user_id)]
    assert by_listener and by_listener[0].details["username"] == listener.username
    assert by_listener[0].details["client"] == "pytest"


def test_revoked_inactive_demo_unpermitted_and_maintenance(
    client: TestClient, admin: ApiClient, listener: Account, db: Session
) -> None:
    s = Subsonic(client, listener)
    # a revoked app password stops at once
    assert admin.post("/api/v1/auth/logout").status_code in (200, 204)
    me = login(client, listener.username, ACCOUNT_PASSWORD)
    assert me.delete(f"/api/v1/me/subsonic/credentials/{listener.password_credential_id}").status_code == 204
    assert s.error("ping", auth="plain")[0] == 40
    assert s.ok("ping", auth="apikey")
    # an inactive account: 40 with a password (no probing), 44 with a key
    other = make_account(db, "other")
    db.execute(update(User).where(User.id == other.user_id).values(is_active=False))
    db.commit()
    assert Subsonic(client, other).error("ping", auth="plain")[0] == 40
    assert Subsonic(client, other).error("ping", auth="apikey")[0] == 44
    # without subsonic.use (the restricted role) → 50
    kid = make_account(db, "kid", roles=("restricted",))
    code, message = Subsonic(client, kid).error("ping")
    assert code == 50 and "Subsonic apps" in message
    # a demo guest (not a person) can't sign in even with a credential
    guest = make_account(db, "guest-1")
    db.execute(update(User).where(User.id == guest.user_id).values(kind=demo.GUEST_KIND))
    db.commit()
    assert Subsonic(client, guest).error("ping")[0] == 40
    # maintenance mode: code 0 with the message, administrators still get in
    root = login(client, ADMIN["username"], ADMIN["password"])
    r = root.put("/api/v1/settings/maintenance", json={"maintenance_mode": True, "message": "Back at noon.",
                                                         "check_for_updates": False})  # fmt: skip
    assert r.status_code == 200, r.text
    assert s.error("ping", auth="apikey") == (0, "Back at noon.")
    boss = make_account(db, "boss", roles=("admin",))
    assert Subsonic(client, boss).ok("ping")
    root.put(
        "/api/v1/settings/maintenance",
        json={"maintenance_mode": False, "message": "", "check_for_updates": False},
    )
    # Subsonic apps turned off: every method, getOpenSubsonicExtensions included
    _settings(root, enabled=False)
    assert s.error("ping", auth="apikey") == (0, "Subsonic apps are turned off on this server.")
    assert Subsonic(client).error("getOpenSubsonicExtensions")[0] == 0
    _settings(root, enabled=True)
    assert s.ok("ping", auth="apikey")


def test_failed_sign_ins_are_throttled(
    app: Any, listener: Account, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "login_rate_limit_per_user", 3)
    monkeypatch.setattr(get_settings(), "login_rate_limit_per_ip", 5)
    with TestClient(app, base_url="http://testserver", client=("203.0.113.7", 4000)) as c:
        s = Subsonic(c, listener)
        for _ in range(5):
            assert s.ok("ping", auth="plain")  # successes never count
        db.expire_all()
        used = db.get(SubsonicCredential, listener.password_credential_id)
        assert used is not None and str(used.last_ip) == "203.0.113.7"
        wrong = Subsonic(c, extra={"u": listener.username, "p": "wrong-wrong-wrong"})
        for _ in range(3):
            assert wrong.json("ping")["error"]["code"] == 40
        r = wrong.request("ping")
        doc = parse_json(r)
        assert doc["error"]["code"] == 0 and doc["error"]["message"].startswith(
            "Too many failed sign-ins. Try again in "
        )
        assert int(r.headers["retry-after"]) > 0
        # the right password is refused too while the limit holds (per username and address)
        assert s.json("ping", auth="plain")["error"]["code"] == 0
        # another name from the same address still gets its tries, until the address runs out
        assert Subsonic(c, extra={"u": "someone", "p": "x"}).json("ping")["error"]["code"] == 40
        bad_key = Subsonic(c, extra={"apiKey": "sns_nope"})
        assert bad_key.json("ping")["error"]["code"] == 44
        assert bad_key.json("ping")["error"]["code"] == 0  # 5 failures from this address
        assert s.json("ping", auth="apikey")["error"]["code"] == 0
    # another address isn't affected
    with TestClient(app, base_url="http://testserver", client=("203.0.113.8", 4000)) as other:
        assert Subsonic(other, listener).ok("ping", auth="plain")
    assert len(_failures(db)) == 5  # throttled requests aren't attempts


# --- route, formats, CORS -----------------------------------------------------------------------------------------


def test_formats_route_and_cors(client: TestClient, listener: Account, db: Session) -> None:
    s = Subsonic(client, listener)
    # JSONP
    r = s.request("getLicense", {"callback": "app.cb_1"}, fmt="jsonp")
    assert r.headers["content-type"].startswith("text/javascript")
    assert r.text.startswith('app.cb_1({"subsonic-response":') and r.text.endswith("});")
    for bad in ("alert(1)", "1abc", "a b", "x" * 65, ""):
        r = s.request("getLicense", {"callback": bad}, fmt="jsonp")
        doc = parse_json(r)  # no callback to wrap it in: plain JSON
        assert doc["error"]["code"] == 10 and "callback" in doc["error"]["message"]
    # an unknown format falls back to XML
    assert parse_xml(s.request("getLicense", fmt="yaml")).get("status") == "ok"
    # .view, any case, unknown methods (404 in the asked format)
    assert parse_json(s.request("ping.view"))["status"] == "ok"
    assert parse_json(s.request("PING"))["status"] == "ok"
    assert parse_json(s.request("getlicense"))["license"] == {"valid": True}
    r = s.request("noSuchMethod")
    assert r.status_code == 404 and parse_json(r)["error"] == {"code": 0, "message": "Unknown method"}
    r = s.request("noSuchMethod.view", fmt="xml")
    assert r.status_code == 404 and find(parse_xml(r), "error") is not None
    assert s.request("bad-name!").status_code == 404
    # POST with a form body (formPost); the body wins over the query string
    r = s.request("getLicense", fmt="json", form=True)
    assert parse_json(r)["license"] == {"valid": True}
    r = client.post("/rest/ping", params={"f": "xml", "c": "x", "u": listener.username, "p": "wrong"},
                    data={"f": "json", "p": listener.app_password})  # fmt: skip
    assert parse_json(r)["status"] == "ok"
    r = client.post("/rest/ping", files={"f": (None, "json"), "c": (None, "x"), "u": (None, listener.username),
                                         "p": (None, listener.app_password)})  # fmt: skip
    assert parse_json(r)["status"] == "ok"
    r = client.post("/rest/ping", params={"f": "json"}, content=b"p=" + b"x" * (3 * 1024 * 1024),
                    headers={"content-type": "application/x-www-form-urlencoded"})  # fmt: skip
    assert parse_json(r)["error"] == {"code": 0, "message": "The request body is too large."}
    # HEAD: headers only
    r = s.request("getLicense", http="HEAD")
    assert r.status_code == 200 and r.content == b"" and int(r.headers["content-length"]) > 0
    # CORS: any origin, no credentials; preflights answered without signing in
    r = s.request("ping", headers={"Origin": "https://app.example"})
    assert r.headers["access-control-allow-origin"] == "*"
    assert "access-control-allow-credentials" not in r.headers
    assert "Content-Range" in r.headers["access-control-expose-headers"]
    r = client.options(
        "/rest/getAlbum", headers={"Origin": "https://app.example", "Access-Control-Request-Method": "GET"}
    )
    assert r.status_code == 204 and r.headers["access-control-allow-origin"] == "*"
    assert (
        "POST" in r.headers["access-control-allow-methods"]
        and "Range" in r.headers["access-control-allow-headers"]
    )
    # credentials in the URL are never logged by the request log, and no session cookie is ever set here
    assert "set-cookie" not in s.request("ping").headers


def test_cors_origins_setting_leaves_rest_alone(db_clean: None, monkeypatch: pytest.MonkeyPatch) -> None:
    from sonara.main import create_app

    monkeypatch.setattr(get_settings(), "cors_origins", ["https://sonara.example"])
    with TestClient(create_app(), base_url="http://testserver") as c:
        r = c.options("/rest/ping", headers={"Origin": "https://subsonic-app.example",
                                             "Access-Control-Request-Method": "GET"})  # fmt: skip
        assert r.status_code == 204 and r.headers["access-control-allow-origin"] == "*"
        r = c.options("/api/v1/system/info", headers={"Origin": "https://subsonic-app.example",
                                                      "Access-Control-Request-Method": "GET"})  # fmt: skip
        assert r.status_code == 400  # Sonara's own API keeps its origin list


def test_system_methods(client: TestClient, listener: Account) -> None:
    s = Subsonic(client, listener)
    doc, root = s.both("getLicense")
    assert doc["license"] == {"valid": True}
    # getOpenSubsonicExtensions: no sign-in needed, wrong credentials don't matter
    for caller in (Subsonic(client), Subsonic(client, extra={"u": "x", "p": "y"}), s):
        doc, root = caller.both(
            "getOpenSubsonicExtensions", signed=caller.account is not None or bool(caller.extra)
        )
        names = {e["name"]: e["versions"] for e in doc["openSubsonicExtensions"]}
        assert names == {"apiKeyAuthentication": [1], "formPost": [1], "songLyrics": [1, 2], "transcodeOffset": [1],
                         "indexBasedQueue": [1], "playbackReport": [1], "topSongsByArtistId": [1]}  # fmt: skip
        assert [
            int(v.text or 0) for v in find_all(find_all(root, "openSubsonicExtensions")[2], "versions")
        ] == [1, 2]
    # tokenInfo: API keys only
    doc, _ = s.both("tokenInfo", auth="apikey")
    assert doc["tokenInfo"] == {"username": listener.username}
    assert s.error("tokenInfo", auth="plain")[0] == 0


def test_errors_from_services_and_unexpected_ones(
    client: TestClient, listener: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara.api.subsonic import registry, system
    from sonara.core.errors import Conflict, Forbidden, NotFound, RateLimited

    s = Subsonic(client, listener)
    cases: list[tuple[Exception, int]] = [(NotFound("Nope."), 70), (Forbidden("No."), 50),
                                          (demo.DemoRestricted("Demo."), 50), (Conflict("Busy."), 0),
                                          (RateLimited(7), 0), (SubsonicError(10, "Bad index."), 10)]  # fmt: skip
    for exc, code in cases:

        def handler(ctx: Any, exc: Exception = exc) -> dict[str, Any]:
            raise exc

        monkeypatch.setitem(registry.METHODS, "getLicense", registry.Method("getLicense", handler, False))
        r = s.request("getLicense")
        doc = parse_json(r)
        assert doc["error"]["code"] == code, (exc, doc)
        if isinstance(exc, RateLimited):
            assert r.headers["retry-after"] == "7"

    def broken(ctx: Any) -> dict[str, Any]:
        raise RuntimeError("secret detail")

    monkeypatch.setitem(registry.METHODS, "getLicense", registry.Method("getLicense", broken, False))
    doc = s.json("getLicense")
    assert doc["error"] == {"code": 0, "message": "Something went wrong on the server."}
    del system


def test_a_failed_handler_rolls_back_and_a_successful_one_commits(
    client: TestClient, listener: Account, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara.api.subsonic import registry

    def writes(ctx: Any, fail: bool) -> dict[str, Any]:
        ctx.db.add(Favorite(user_id=ctx.user.id, entity_type="artist", entity_id=uuid.uuid4()))
        ctx.db.flush()
        if fail:
            raise SubsonicError(70, "Gone.")
        return {}

    s = Subsonic(client, listener)
    monkeypatch.setitem(
        registry.METHODS, "getLicense", registry.Method("getLicense", lambda c: writes(c, True), False)
    )
    assert s.json("getLicense")["error"]["code"] == 70
    monkeypatch.setitem(
        registry.METHODS, "getLicense", registry.Method("getLicense", lambda c: writes(c, False), False)
    )
    assert s.json("getLicense")["status"] == "ok"
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(Favorite)) == 1


# --- credential management ----------------------------------------------------------------------------------------


def test_credential_management_routes(client: TestClient, admin: ApiClient, db: Session) -> None:
    mine = admin.get("/api/v1/me/subsonic").json()
    assert mine == {
        "enabled": True,
        "token_auth": True,
        "username": "admin",
        "server_url": None,
        "credentials": [],
    }
    r = admin.post("/api/v1/me/subsonic/credentials", json={"name": "Phone", "kind": "password"})
    assert r.status_code == 201, r.text
    created = r.json()
    secret = created["secret"]
    assert re.fullmatch(r"[a-hjkmnp-z2-9]{4}(-[a-hjkmnp-z2-9]{4}){5}", secret)
    assert created["credential"]["hint"] == secret[-4:] and created["credential"]["kind"] == "password"
    key = admin.post("/api/v1/me/subsonic/credentials", json={"name": "Desktop", "kind": "api_key"}).json()
    assert key["secret"].startswith("sns_") and len(key["secret"]) == 47
    listed = admin.get("/api/v1/me/subsonic").json()["credentials"]
    assert [c["name"] for c in listed] == ["Desktop", "Phone"]
    assert secret not in str(listed) and key["secret"] not in str(listed)
    assert set(listed[0]) == {
        "id",
        "kind",
        "name",
        "hint",
        "created_at",
        "last_used_at",
        "last_client",
        "revoked_at",
    }
    # the stored rows never hold the secrets in the clear
    row = db.get(SubsonicCredential, uuid.UUID(created["credential"]["id"]))
    assert (
        row is not None and row.secret_encrypted is not None and secret.encode() not in row.secret_encrypted
    )
    s = Subsonic(client, extra={"u": "admin", "p": secret})
    assert s.ok("ping")
    assert Subsonic(client, extra={"apiKey": key["secret"]}).ok("ping")
    # validation
    assert (
        admin.post("/api/v1/me/subsonic/credentials", json={"name": "", "kind": "password"}).status_code
        == 422
    )
    assert (
        admin.post("/api/v1/me/subsonic/credentials", json={"name": "x", "kind": "token"}).status_code == 422
    )
    # revoke, then delete
    cid = created["credential"]["id"]
    assert admin.delete(f"/api/v1/me/subsonic/credentials/{cid}").status_code == 204
    assert admin.get("/api/v1/me/subsonic").json()["credentials"][1]["revoked_at"] is not None
    assert s.json("ping")["error"]["code"] == 40
    assert admin.delete(f"/api/v1/me/subsonic/credentials/{cid}").status_code == 204
    assert len(admin.get("/api/v1/me/subsonic").json()["credentials"]) == 1
    assert admin.delete(f"/api/v1/me/subsonic/credentials/{cid}").status_code == 404
    actions = [a.action for a in db.scalars(select(AuditLog).where(AuditLog.action.like("subsonic.credential%"))
                                            .order_by(AuditLog.id))]  # fmt: skip
    assert actions == ["subsonic.credential_create", "subsonic.credential_create", "subsonic.credential_revoke",
                       "subsonic.credential_delete"]  # fmt: skip
    # at most 20 live credentials
    for n in range(19):
        assert (
            admin.post(
                "/api/v1/me/subsonic/credentials", json={"name": f"n{n}", "kind": "password"}
            ).status_code
            == 201
        )
    r = admin.post("/api/v1/me/subsonic/credentials", json={"name": "one too many", "kind": "api_key"})
    assert r.status_code == 409 and r.json()["error"]["details"]["limit"] == 20
    # server_url follows SONARA_PUBLIC_URL
    get_settings().public_url = "https://music.example"
    try:
        assert admin.get("/api/v1/me/subsonic").json()["server_url"] == "https://music.example"
    finally:
        get_settings().public_url = None


def test_management_refusals_and_administrators(app: Any, client: TestClient, admin: ApiClient, db: Session,
                                                monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    listener = make_account(db)
    # Sonara API keys never reach these routes, whatever their scopes
    token = admin.post(
        "/api/v1/me/api-keys", json={"name": "k", "scopes": ["library:read", "library:write"]}
    ).json()["token"]
    with TestClient(app, base_url="http://testserver") as c:
        for method, url in (("GET", "/api/v1/me/subsonic"), ("POST", "/api/v1/me/subsonic/credentials"),
                            ("GET", "/api/v1/subsonic/credentials")):  # fmt: skip
            r = c.request(
                method,
                url,
                headers={"Authorization": f"Bearer {token}"},
                json={"name": "x", "kind": "password"},
            )
            assert r.status_code == 403, (url, r.text)
        # without subsonic.use
        kid = make_account(db, "kid", roles=("restricted",))
        k = login(c, kid.username, ACCOUNT_PASSWORD)
        assert k.get("/api/v1/me/subsonic").status_code == 403
        assert k.get("/api/v1/subsonic/credentials").status_code == 403
        # a person sees and revokes only their own
        mine = login(c, listener.username, ACCOUNT_PASSWORD)
        boss_cred = admin.post(
            "/api/v1/me/subsonic/credentials", json={"name": "Boss", "kind": "password"}
        ).json()
        assert (
            mine.delete(f"/api/v1/me/subsonic/credentials/{boss_cred['credential']['id']}").status_code == 404
        )
        assert mine.get("/api/v1/subsonic/credentials").status_code == 403
    # administrators (users.manage): everyone's, with owners and the last address, never secrets
    Subsonic(client, listener).ok("ping")
    page = admin.get("/api/v1/subsonic/credentials", params={"limit": 2}).json()
    assert len(page["items"]) == 2 and page["next_cursor"]
    rest = admin.get("/api/v1/subsonic/credentials", params={"cursor": page["next_cursor"]}).json()
    everyone = page["items"] + rest["items"]
    assert sorted(i["username"] for i in everyone) == ["admin", "kid", "kid", "listener", "listener"]
    assert {"user_id", "username", "display_name", "last_ip", "hint"} <= set(everyone[0])
    used = next(i for i in everyone if i["username"] == "listener" and i["kind"] == "password")
    assert used["last_client"] == "pytest"
    only = admin.get("/api/v1/subsonic/credentials", params={"user_id": str(listener.user_id)}).json()[
        "items"
    ]
    assert {i["username"] for i in only} == {"listener"}
    assert admin.delete(f"/api/v1/subsonic/credentials/{listener.password_credential_id}").status_code == 204
    assert Subsonic(client, listener).json("ping", auth="plain")["error"]["code"] == 40
    assert admin.get("/api/v1/subsonic/credentials", params={"cursor": "garbage"}).status_code == 400


def test_demo_guests_are_refused_management(
    app: Any, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "demo_mode", True)
    complete_setup(client)
    with TestClient(app, base_url="https://testserver", client=("203.0.113.20", 4000)) as c:
        guest = ApiClient(c)
        assert guest.post("/api/v1/auth/demo").status_code == 201
        r = guest.get("/api/v1/me/subsonic")
        assert r.status_code == 403 and r.json()["error"]["code"] == "demo_restricted"
        r = guest.post("/api/v1/me/subsonic/credentials", json={"name": "x", "kind": "password"})
        assert r.status_code == 403 and r.json()["error"]["code"] == "demo_restricted"


def test_permission_and_settings_group(admin: ApiClient, db: Session) -> None:
    roles = {r["code"]: r["permissions"] for r in admin.get("/api/v1/roles").json()["items"]}
    assert "subsonic.use" in roles["admin"] and "subsonic.use" in roles["library_manager"]
    assert "subsonic.use" in roles["user"] and "subsonic.use" not in roles["restricted"]
    assert admin.get("/api/v1/settings/subsonic").json() == {"enabled": True, "token_auth": True}
    assert admin.put("/api/v1/settings/subsonic", json={"enabled": "maybe"}).status_code == 422


# --- ids, folders, visibility ---------------------------------------------------------------------------------------


def test_folders_and_folder_filter(subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    main, kids = lib.roots["Main"], lib.roots["Kids"]
    assert (main.folder_number, kids.folder_number) == (1, 2)  # creation order
    everyone = make_account(db, "everyone")
    limited = make_account(db, "limited", restrictions_={"library_root_ids": [str(main.id)]})
    user = db.get(User, everyone.user_id)
    assert user is not None
    ctx = make_ctx(db, user)
    assert [r.name for r in visibility.visible_folders(ctx)] == ["Main", "Kids"]
    titles = lambda stmt: sorted(t.title for t in db.scalars(stmt))  # noqa: E731
    in_main = visibility.visible_tracks_query(ctx, root_id=main.id)
    assert titles(in_main) == [
        "Alpha",
        "Bravo",
        "Charlie",
        "Charlie (part)",
    ]  # the virtual track follows its source
    assert titles(visibility.visible_tracks_query(ctx, root_id=kids.id)) == ["Delta"]
    assert visibility.folder_root(ctx, 2).id == kids.id
    for bad in (3, 99):
        with pytest.raises(SubsonicError) as err:
            visibility.folder_root(ctx, bad)
        assert err.value.code == 70
    ctx_param = make_ctx(db, user, {"musicFolderId": "abc"})
    with pytest.raises(SubsonicError) as err:
        visibility.folder_clause(ctx_param)
    assert err.value.code == 10
    assert visibility.folder_clause(make_ctx(db, user)) is None
    db.execute(update(LibraryRoot).where(LibraryRoot.id == kids.id).values(enabled=False))
    db.flush()
    assert [r.name for r in visibility.visible_folders(ctx)] == ["Main"]
    with pytest.raises(SubsonicError):
        visibility.folder_root(ctx, 2)  # disabled
    db.rollback()
    limited_user = db.get(User, limited.user_id)
    assert limited_user is not None
    lctx = make_ctx(db, limited_user)
    assert [r.name for r in visibility.visible_folders(lctx)] == ["Main"]
    with pytest.raises(SubsonicError) as err:
        visibility.folder_root(lctx, kids.folder_number)  # not allowed
    assert err.value.code == 70
    assert titles(visibility.visible_tracks_query(lctx)) == ["Alpha", "Bravo", "Charlie", "Charlie (part)"]


def test_visibility_helpers_hide_what_restrictions_hide(subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    clean = make_account(db, "clean", restrictions_={"hide_explicit": True})
    user = db.get(User, clean.user_id)
    assert user is not None
    ctx = make_ctx(db, user)
    assert visibility.get_visible_track(ctx, str(lib.tracks["Alpha"])).title == "Alpha"
    for value in (str(lib.tracks["Bravo"]), str(uuid.uuid4()), "not-a-uuid", None, ""):
        with pytest.raises(SubsonicError) as err:
            visibility.get_visible_track(ctx, value)
        assert err.value.code == 70 and err.value.message == "Song not found."
    assert [t.title for t in visibility.get_visible_tracks(ctx, [str(lib.tracks["Delta"]), str(lib.tracks["Alpha"]),
                                                                 str(lib.tracks["Delta"])])] == ["Delta", "Alpha", "Delta"]  # fmt: skip
    with pytest.raises(SubsonicError):
        visibility.get_visible_tracks(ctx, [str(lib.tracks["Alpha"]), str(lib.tracks["Bravo"])])
    assert visibility.get_visible_album(ctx, str(lib.albums["First"])).title == "First"  # Alpha is visible
    assert visibility.get_visible_artist(ctx, str(lib.artists["Artist A"])).name == "Artist A"
    with pytest.raises(SubsonicError) as err:
        visibility.get_visible_artist(ctx, str(lib.artists["Guest"]))  # only on the explicit Bravo
    assert err.value.code == 70
    # unavailable tracks: hidden from everything, and an album with nothing available is hidden too
    db.execute(update(Track).where(Track.id == lib.tracks["Delta"]).values(available=False))
    db.flush()
    with pytest.raises(SubsonicError):
        visibility.get_visible_track(ctx, str(lib.tracks["Delta"]))
    with pytest.raises(SubsonicError):
        visibility.get_visible_album(ctx, str(lib.albums["Third"]))
    with pytest.raises(SubsonicError):
        visibility.get_visible_artist(ctx, str(lib.artists["Artist C"]))
    # Core statements: the clause written out
    tracks = Track.__table__
    rows = db.execute(select(tracks.c.title).where(visibility.core_track_clause(ctx, tracks))).scalars().all()
    assert sorted(rows) == ["Alpha", "Charlie", "Charlie (part)"]
    # playlists: someone else's private playlist is 70
    owner = db.get(User, make_account(db, "owner").user_id)
    assert owner is not None
    private = playlists.create_playlist(db, owner, name="Mine", description="", visibility="private")
    db.flush()
    with pytest.raises(SubsonicError) as err:
        visibility.get_visible_playlist(ctx, str(private.id))
    assert err.value.code == 70


def test_virtual_tracks_are_visible_under_folder_restrictions(
    app: Any, subsonic_library: Library, db: Session
) -> None:
    """Pre-existing fix: a folder restriction tested only a track's own file, which a virtual track hasn't got."""
    lib = subsonic_library
    lib.admin.post(
        "/api/v1/users", json={"username": "mainonly", "password": "mainonly-password-1", "roles": ["user"]}
    )
    uid = db.scalar(select(User.id).where(User.username == "mainonly"))
    r = lib.admin.patch(
        f"/api/v1/users/{uid}", json={"restrictions": {"library_root_ids": [str(lib.roots["Main"].id)]}}
    )
    assert r.status_code == 200, r.text
    lib.admin.post(
        "/api/v1/users", json={"username": "kidsonly", "password": "kidsonly-password-1", "roles": ["user"]}
    )
    kid_id = db.scalar(select(User.id).where(User.username == "kidsonly"))
    lib.admin.patch(
        f"/api/v1/users/{kid_id}", json={"restrictions": {"library_root_ids": [str(lib.roots["Kids"].id)]}}
    )
    with TestClient(app, base_url="http://testserver") as c:
        main = login(c, "mainonly", "mainonly-password-1")
        titles = sorted(t["title"] for t in main.get("/api/v1/tracks", params={"limit": 50}).json()["items"])
        assert titles == ["Alpha", "Bravo", "Charlie", "Charlie (part)"]
        assert main.get(f"/api/v1/tracks/{lib.virtual}").status_code == 200
        assert main.get(f"/api/v1/albums/{lib.albums['Second Parts']}").status_code == 200
        kids = login(c, "kidsonly", "kidsonly-password-1")
        assert [t["title"] for t in kids.get("/api/v1/tracks").json()["items"]] == ["Delta"]
        assert kids.get(f"/api/v1/tracks/{lib.virtual}").status_code == 404
        assert kids.get(f"/api/v1/albums/{lib.albums['Second Parts']}").status_code == 404


# --- mappers --------------------------------------------------------------------------------------------------------

CHILD_ALWAYS = {"id", "isDir", "title", "isVideo", "playCount", "created", "type", "mediaType", "bpm", "comment",
                "sortName", "musicBrainzId", "isrc", "genres", "artists", "displayArtist", "albumArtists",
                "displayAlbumArtist", "contributors", "displayComposer", "moods", "replayGain", "explicitStatus",
                "works", "movements", "groupings"}  # fmt: skip
ALBUM_ALWAYS = {"id", "name", "version", "artist", "artistId", "songCount", "duration", "playCount", "created",
                "recordLabels", "musicBrainzId", "genres", "artists", "displayArtist", "releaseTypes", "moods",
                "sortName", "originalReleaseDate", "releaseDate", "isCompilation", "explicitStatus", "discTitles"}  # fmt: skip
ARTIST_ALWAYS = {"id", "name", "albumCount", "musicBrainzId", "sortName", "disambiguation", "roles"}
PLAYLIST_ALWAYS = {"id", "name", "comment", "owner", "public", "songCount", "duration", "created", "changed",
                   "readonly", "allowedUser"}  # fmt: skip


def _both_formats(key: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The items through the real serializer in JSON and XML, checked to agree; returns the JSON items."""
    doc = envelope.document({"list": {key: items}})
    import json
    import xml.etree.ElementTree as ET

    parsed = json.loads(envelope.to_json(doc))["subsonic-response"]
    root = ET.fromstring(envelope.to_xml(doc))  # noqa: S314
    assert_xml_matches(parsed, root, "subsonic-response")
    items_out: list[dict[str, Any]] = parsed["list"][key]
    return items_out


def test_song_shapes(subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    account = make_account(db, "fan")
    user = db.get(User, account.user_id)
    assert user is not None
    alpha = db.get(Track, lib.tracks["Alpha"])
    assert alpha is not None and alpha.primary_audio_file is not None
    # the person's facts on Alpha: favorite, rating, plays, bookmark; ReplayGain known in part
    db.add(Favorite(user_id=user.id, entity_type="track", entity_id=alpha.id))
    db.add(UserRating(user_id=user.id, track_id=alpha.id, rating=4))
    db.add(
        UserTrackStatistics(user_id=user.id, track_id=alpha.id, play_count=3, last_played_at=alpha.added_at)
    )
    db.add(SubsonicBookmark(user_id=user.id, track_id=alpha.id, position_ms=61000))
    alpha.primary_audio_file.replaygain_track_db = -6.5
    db.commit()
    ctx = make_ctx(db, user)
    titles = ["Alpha", "Bravo", "Charlie", "Charlie (part)", "Delta"]
    tracks = [
        t
        for title in titles
        for t in db.scalars(visibility.visible_tracks_query(ctx).where(Track.title == title))
    ]
    queries: list[str] = []
    from sqlalchemy import event

    listener = lambda *args: queries.append(str(args[2]))  # noqa: E731
    event.listen(get_engine(), "before_cursor_execute", listener)
    try:
        items = mappers.songs(ctx, tracks)
    finally:
        event.remove(get_engine(), "before_cursor_execute", listener)
    assert len(queries) <= 9  # one per kind of fact, whatever the number of tracks
    songs = {s["title"]: s for s in _both_formats("song", items)}
    for song in songs.values():
        assert set(song) >= CHILD_ALWAYS, CHILD_ALWAYS - set(song)
        assert song["isDir"] is False and song["type"] == "music" and song["mediaType"] == "song"
        assert not song.get("path", "x").startswith("/")
        assert song["created"].endswith("Z")
    a = songs["Alpha"]
    assert a["album"] == "First" and a["artist"] == "Artist A" and a["track"] == 1 and a["year"] == 2001
    assert a["genre"] == "Rock" and a["genres"] == [{"name": "Rock"}] and a["isrc"] == ["USAAA0100001"]
    assert a["coverArt"] == f"al-{lib.albums['First']}" and a["parent"] == a["albumId"] == str(
        lib.albums["First"]
    )
    assert a["contentType"] == "audio/mpeg" and a["suffix"] == "mp3" and a["size"] > 0 and a["duration"] == 3
    assert a["path"] == "Artist A/First/01 Alpha.mp3"
    assert (
        a["userRating"] == 4
        and a["playCount"] == 3
        and a["played"].endswith("Z")
        and a["starred"].endswith("Z")
    )
    assert a["bookmarkPosition"] == 61000
    assert a["replayGain"] == {"trackGain": -6.5} and a["explicitStatus"] == "clean"
    assert a["artistId"] == str(lib.artists["Artist A"]) and a["albumArtists"] == [
        {"id": str(lib.artists["Artist A"]), "name": "Artist A"}
    ]
    b = songs["Bravo"]
    assert b["explicitStatus"] == "explicit" and b["displayArtist"] == "Artist A, Guest"
    assert [x["name"] for x in b["artists"]] == ["Artist A", "Guest"]
    assert "userRating" not in b and "starred" not in b and "played" not in b and "bookmarkPosition" not in b
    assert b["playCount"] == 0 and b["bpm"] == 0 and b["comment"] == "" and b["musicBrainzId"] == ""
    c = songs["Charlie"]
    assert "coverArt" not in c and c["explicitStatus"] == "" and c["replayGain"] == {} and c["isrc"] == []
    part = songs["Charlie (part)"]
    assert part["contentType"] == "audio/mpeg" and part["suffix"] == "mp3" and "size" not in part
    assert part["path"] == "Artist B/Second Parts/01 - Charlie (part).mp3" and part["duration"] == 1
    assert part["replayGain"] == {} and part["album"] == "Second Parts"
    assert songs["Delta"]["genres"] == [] and "genre" not in songs["Delta"]


def test_song_on_remote_storage(subsonic_library: Library, db: Session) -> None:
    """A file on a remote location: same shape, a relative path, never the storage address."""
    provider = StorageProvider(name="Cloud", kind="s3", flavor="aws")
    db.add(provider)
    db.flush()
    location = StorageLocation(
        provider_id=provider.id, name="Cloud bucket", bucket="music", purpose="library"
    )
    db.add(location)
    db.flush()
    root = LibraryRoot(
        name="Cloud", path=media.remote_root_path(location.id), storage_location_id=location.id
    )
    db.add(root)
    db.flush()
    track = db.get(Track, subsonic_library.tracks["Charlie"])
    assert track is not None and track.primary_audio_file is not None
    remote = AudioFile(library_root_id=root.id, relative_path="lossless/Charlie.flac", size_bytes=1234,
                       mtime=track.added_at, codec="flac", container="flac", bitrate_kbps=900, sample_rate_hz=48000,
                       bit_depth=24, channels=2, lossless=True, track_id=track.id)  # fmt: skip
    db.add(remote)
    db.flush()
    track.primary_audio_file_id = remote.id
    db.commit()
    assert root.folder_number == 3
    user = db.get(User, make_account(db, "cloudy").user_id)
    assert user is not None
    ctx = make_ctx(db, user)
    db.expire_all()
    fresh = db.scalar(visibility.visible_tracks_query(ctx).where(Track.id == track.id))
    assert fresh is not None
    (song,) = _both_formats("song", mappers.songs(ctx, [fresh]))
    assert song["path"] == "Artist B/Second/Charlie.flac" and "storage://" not in str(song)
    assert (song["contentType"], song["suffix"], song["size"], song["bitDepth"], song["samplingRate"]) == (
        "audio/flac", "flac", 1234, 24, 48000)  # fmt: skip
    in_cloud = db.scalars(visibility.visible_tracks_query(ctx, root_id=root.id))
    assert sorted(t.title for t in in_cloud) == [
        "Charlie",
        "Charlie (part)",
    ]  # the virtual track follows its source


def test_album_artist_and_playlist_shapes(subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    fan = db.get(User, make_account(db, "fan").user_id)
    friend = db.get(User, make_account(db, "friend").user_id)
    assert fan is not None and friend is not None
    db.add(Favorite(user_id=fan.id, entity_type="album", entity_id=lib.albums["First"]))
    db.add(Favorite(user_id=fan.id, entity_type="artist", entity_id=lib.artists["Artist A"]))
    db.add(UserTrackStatistics(user_id=fan.id, track_id=lib.tracks["Alpha"], play_count=2))
    db.add(UserTrackStatistics(user_id=fan.id, track_id=lib.tracks["Bravo"], play_count=5))
    first = db.get(Album, lib.albums["First"])
    assert first is not None
    first.label, first.edition_label, first.original_year = "Indie", "Deluxe", 1999
    db.commit()
    ctx = make_ctx(db, fan)
    albums = [db.get(Album, lib.albums[t]) for t in ("First", "Second", "Second Parts", "Third")]
    items = {a["name"]: a for a in _both_formats("album", mappers.albums(ctx, [a for a in albums if a]))}
    for album in items.values():
        assert set(album) >= ALBUM_ALWAYS, ALBUM_ALWAYS - set(album)
    f = items["First"]
    assert (f["songCount"], f["duration"], f["playCount"], f["year"]) == (2, 6, 7, 2001)
    assert f["coverArt"] == f"al-{lib.albums['First']}" and f["starred"].endswith("Z")
    assert (
        f["explicitStatus"] == "explicit"
        and f["version"] == "Deluxe"
        and f["recordLabels"] == [{"name": "Indie"}]
    )
    assert f["originalReleaseDate"] == {"year": 1999} and f["releaseDate"] == {"year": 2001}
    assert f["releaseTypes"] == ["Album"] and f["genres"] == [{"name": "Rock"}] and f["genre"] == "Rock"
    assert (
        f["artists"] == [{"id": str(lib.artists["Artist A"]), "name": "Artist A"}]
        and f["isCompilation"] is False
    )
    assert items["Second"]["explicitStatus"] == "" and "coverArt" not in items["Second"]
    assert items["Second Parts"]["songCount"] == 1 and items["Third"]["releaseDate"] == {"year": 2015}
    dirs = {d["title"]: d for d in _both_formats("child", mappers.album_dirs(ctx, [a for a in albums if a]))}
    assert dirs["First"]["isDir"] is True and dirs["First"]["parent"] == str(lib.artists["Artist A"])
    assert set(dirs["First"]) == {"id", "parent", "isDir", "title", "album", "artist", "year", "genre", "coverArt",
                                  "created", "starred", "playCount", "duration", "songCount"}  # fmt: skip
    artists = [db.get(Artist, lib.artists[n]) for n in ("Artist A", "Artist B", "Guest")]
    people = {a["name"]: a for a in _both_formats("artist", mappers.artists(ctx, [a for a in artists if a]))}
    for person in people.values():
        assert set(person) >= ARTIST_ALWAYS
    assert people["Artist A"]["albumCount"] == 1 and people["Artist A"]["roles"] == ["albumartist", "artist"]
    assert people["Artist A"]["coverArt"] == f"ar-{lib.artists['Artist A']}" and people["Artist A"]["starred"]
    assert people["Artist B"]["albumCount"] == 2 and "coverArt" not in people["Artist B"]
    assert people["Guest"]["albumCount"] == 0 and people["Guest"]["roles"] == ["artist"]
    # playlists: the owner's view and a collaborator's and a viewer's
    mix = playlists.create_playlist(db, fan, name="Mix", description="Road trip", visibility="shared")
    playlists.add_tracks(
        db, mix, fan, track_ids=[lib.tracks["Alpha"], lib.tracks["Charlie"], lib.tracks["Alpha"]]
    )
    db.add(PlaylistMember(playlist_id=mix.id, user_id=friend.id, role="viewer"))
    smart = playlists.create_playlist(db, fan, name="Rules", description="", visibility="private")
    smart.kind = "smart"
    db.commit()
    lists = {p["name"]: p for p in _both_formats("playlist", mappers.playlists(ctx, [mix, smart]))}
    for item in lists.values():
        assert set(item) >= PLAYLIST_ALWAYS
    m = lists["Mix"]
    assert (m["songCount"], m["duration"], m["comment"], m["owner"], m["public"]) == (
        3,
        9,
        "Road trip",
        "fan",
        True,
    )
    assert m["readonly"] is False and m["allowedUser"] == ["friend"] and m["coverArt"] == f"pl-{mix.id}"
    assert (
        lists["Rules"]["readonly"] is True
        and lists["Rules"]["public"] is False
        and "coverArt" not in lists["Rules"]
    )
    as_friend = mappers.playlists(make_ctx(db, friend), [mix])[0]
    assert as_friend["readonly"] is True and as_friend["allowedUser"] == []


def test_mappers_respect_restrictions(subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    clean = db.get(User, make_account(db, "clean", restrictions_={"hide_explicit": True}).user_id)
    assert clean is not None
    ctx = make_ctx(db, clean)
    first = db.get(Album, lib.albums["First"])
    assert first is not None
    (album,) = mappers.albums(ctx, [first])
    assert album["songCount"] == 1 and album["explicitStatus"] == "clean"  # Bravo is hidden
    assert db.get(Artist, lib.artists["Guest"]) is None  # only on the hidden Bravo
    artist_a = db.get(Artist, lib.artists["Artist A"])
    assert artist_a is not None
    assert mappers.artists(ctx, [artist_a])[0]["albumCount"] == 1


# --- the two failed sign-in audits (pre-existing fix) ---------------------------------------------------------------


def test_failed_website_sign_ins_and_two_factor_codes_are_audited(
    app: Any, client: TestClient, db: Session
) -> None:
    admin = complete_setup(client)
    with TestClient(app, base_url="http://testserver") as c:
        assert (
            c.post("/api/v1/auth/login", json={"username": "admin", "password": "wrong-password"}).status_code
            == 401
        )
    db.expire_all()
    failed = db.scalars(select(AuditLog).where(AuditLog.action == "auth.login_failed")).all()
    assert len(failed) == 1 and failed[0].details == {"login": "admin"} and failed[0].actor_id is not None
    setup = admin.post("/api/v1/auth/2fa/setup", json={"password": ADMIN["password"]}).json()
    code = totp.code_at(setup["secret"], totp.current_step())
    assert admin.post("/api/v1/auth/2fa/enable", json={"code": code}).status_code == 200
    with TestClient(app, base_url="http://testserver") as c:
        r = c.post("/api/v1/auth/login", json={"username": "admin", "password": ADMIN["password"]})
        challenge = r.json()["error"]["details"]["challenge"]
        r = c.post("/api/v1/auth/login/2fa", json={"challenge": challenge, "code": "000000"})
        assert r.status_code == 401 and r.json()["error"]["code"] == "invalid_code"
    db.expire_all()
    codes = db.scalars(select(AuditLog).where(AuditLog.action == "auth.2fa_failed")).all()
    assert len(codes) == 1 and codes[0].target_type == "user"


# --- migration 0082 -------------------------------------------------------------------------------------------------


def _migrate(target: str) -> None:
    with get_engine().begin() as conn:
        cfg = alembic_config()
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, target)


@pytest.fixture
def at_0081(migrated_db: str, db_clean: None) -> Iterator[None]:
    _migrate("0081")
    try:
        yield
    finally:
        upgrade_to_head()


def test_migration_numbers_folders_in_creation_order_both_ways(at_0081: None) -> None:
    engine = get_engine()
    with engine.begin() as conn:
        assert (
            conn.execute(text("SELECT count(*) FROM permissions WHERE code = 'subsonic.use'")).scalar() == 0
        )
        provider = uuid.uuid4()
        conn.execute(text("INSERT INTO storage_providers (id, name, kind, flavor) VALUES (:id, 'p', 's3', 'aws')"),
                     {"id": provider})  # fmt: skip
        # inserted out of creation order on purpose
        for name, created in (("B", "2026-01-02"), ("C", "2026-01-03"), ("A", "2026-01-01")):
            location = uuid.uuid4()
            conn.execute(text("INSERT INTO storage_locations (id, provider_id, name) VALUES (:id, :p, :n)"),
                         {"id": location, "p": provider, "n": f"loc {name}"})  # fmt: skip
            conn.execute(text("INSERT INTO library_roots (id, name, path, storage_location_id, created_at) "
                              "VALUES (:id, :n, :path, :loc, :c)"),
                         {"id": uuid.uuid4(), "n": name, "path": f"/music/{name}", "loc": location, "c": created})  # fmt: skip
    upgrade_to_head()
    with engine.begin() as conn:
        rows = conn.execute(
            text("SELECT name, folder_number FROM library_roots ORDER BY folder_number")
        ).all()
        assert [tuple(r) for r in rows] == [("A", 1), ("B", 2), ("C", 3)]
        location = uuid.uuid4()
        conn.execute(text("INSERT INTO storage_locations (id, provider_id, name) VALUES (:id, :p, 'loc D')"),
                     {"id": location, "p": provider})  # fmt: skip
        number = conn.execute(text("INSERT INTO library_roots (id, name, path, storage_location_id) "
                                   "VALUES (:id, 'D', '/music/D', :loc) RETURNING folder_number"),
                              {"id": uuid.uuid4(), "loc": location}).scalar()  # fmt: skip
        assert number == 4  # the sequence continues after the highest number
        granted = conn.execute(text("SELECT r.code FROM role_permissions rp JOIN roles r ON r.id = rp.role_id "
                                    "WHERE rp.permission_code = 'subsonic.use' ORDER BY r.code")).scalars().all()  # fmt: skip
        assert granted == ["admin", "library_manager", "user"]
        assert conn.execute(text("SELECT changed_by FROM playback_queues LIMIT 1")).all() == []
    _migrate("0081")
    with engine.begin() as conn:
        columns = conn.execute(text("SELECT column_name FROM information_schema.columns WHERE table_name = "
                                    "'library_roots' AND column_name = 'folder_number'")).all()  # fmt: skip
        assert columns == []
        assert conn.execute(text("SELECT to_regclass('subsonic_credentials')")).scalar() is None
        assert conn.execute(text("SELECT count(*) FROM library_roots")).scalar() == 4  # nothing else removed


# --- merge check ----------------------------------------------------------------------------------------------------


def test_every_advertised_extension_has_its_methods() -> None:
    from sonara.api.subsonic import registry
    from sonara.services.subsonic import extensions

    missing = {name: [m for m in methods if registry.lookup(m) is None]
               for name, methods in extensions.required_methods().items()}  # fmt: skip
    assert not any(missing.values()), missing
