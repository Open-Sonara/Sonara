"""Sonara Migration (Phase 38): connecting every kind of source the way the Migration center's connection step does
(each adapter's ``auth_methods``): what each needs, which credentials are refused and who may connect what; correcting
a source in place (its account until a migration from it was approved, its credential at any time, which also
reconnects it); the wizard's accounts step only for servers that have accounts; finishing the wizard without undoing
the synchronization it set; a template's draft getting its source at the connection step; and Spotify and TIDAL
sign-ins that come back to the Migration center page they were started from."""

from __future__ import annotations

import io
import json
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import parse_qs

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.crypto import encrypt_secret
from sonara.core.net import same_site_path
from sonara.core.timeutil import utcnow
from sonara.models import (
    LibraryRoot,
    MigrationJob,
    MigrationPlan,
    MigrationSource,
    ProviderAccount,
    StorageLocation,
    StorageProvider,
    User,
)
from sonara.services import library_roots, tidal_account
from sonara.services import spotify as spotify_service
from sonara.services.migrate import credentials, plans, sources, templates, uploads, wizard
from sonara.services.migrate.adapters import registry
from sonara.services.migrate.adapters.base import (
    AdapterContext,
    BaseAdapter,
    CapabilityReport,
    ConnectionResult,
    Scope,
    Support,
)
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration
API = "/api/v1"
M3U = b"#EXTM3U\n#EXTINF:200,Artist - First\n/music/first.flac\n"
LB_TOKEN = "listenbrainz-token-0f1e2d3c"
PASSWORD = "subsonic-password-Hq81"
NEW_KEY = "replaced-api-key-7Zx3"
MODULE_SECRET = "module-secret-Lp20"
SPOTIFY_CLIENT = "0123456789abcdef0123456789abcdef"


class _Module(BaseAdapter):
    """A module's source type (``auth_methods`` ``module``) that never contacts anything."""

    id: ClassVar[str] = "module:test.connect:library"
    name: ClassVar[str] = "Module library"
    scopes: ClassVar[tuple[Scope, ...]] = ("server",)
    auth_methods: ClassVar[tuple[str, ...]] = ("module",)
    categories: ClassVar[dict[str, Support]] = {"playlists": Support("full")}
    config_schema: ClassVar[dict[str, Any]] = {
        "url": {"type": "string", "title": "Address", "required": True},
        "api_key": {"type": "string", "title": "API key", "secret": True},
    }


class _Accounts(BaseAdapter):
    """A server with accounts whose playlists can be read incrementally."""

    id: ClassVar[str] = "connect_accounts"
    name: ClassVar[str] = "Server with accounts"
    scopes: ClassVar[tuple[Scope, ...]] = ("server",)
    auth_methods: ClassVar[tuple[str, ...]] = ("api_key",)
    categories: ClassVar[dict[str, Support]] = {
        "users": Support("full"),
        "playlists": Support("full", None, True),
    }

    def test(self, ctx: AdapterContext) -> ConnectionResult:
        return ConnectionResult(ok=True, version="1.0")


@pytest.fixture(autouse=True)
def fakes() -> Any:
    registry.register(_Module())
    registry.register(_Accounts())
    try:
        yield
    finally:
        registry.unregister(_Module.id)
        registry.unregister(_Accounts.id)


def _user(db: Session, username: str = "admin") -> User:
    user = db.scalar(select(User).where(User.username == username))
    assert user is not None
    return user


def _person(admin: ApiClient, name: str) -> None:
    r = admin.post(f"{API}/users", json={"username": name, "password": f"{name}-password-1", "display_name": name,
                                         "roles": ["user"]})  # fmt: skip
    assert r.status_code == 201, r.text


def _as(app: Any, name: str) -> ApiClient:
    raw = TestClient(app, base_url="http://testserver")
    raw.__enter__()
    return login(raw, name, f"{name}-password-1")


def _fields(response: Any) -> dict[str, Any]:
    return dict(response.json()["error"]["details"].get("fields") or {})


def _certificate() -> str:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "plex.lan")])
    now = datetime.now(UTC)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=30)).sign(key, hashes.SHA256()))  # fmt: skip
    return cert.public_bytes(serialization.Encoding.PEM).decode("ascii")


def _root(db: Session, name: str, folder: Path) -> LibraryRoot:
    root = library_roots.create_root(db, actor=_user(db), name=name, path=str(folder), read_only=True, managed=False,
                                     enabled=True, excluded_patterns=[], create=False, ip_address=None)  # fmt: skip
    db.commit()
    return root


def _spotify_account(db: Session, user: User) -> ProviderAccount:
    payload = {"access_token": "access-1", "refresh_token": "refresh-1", "expires_at": time.time() + 3600,
               "scope": "playlist-read-private"}  # fmt: skip
    row = ProviderAccount(provider="spotify", user_id=user.id, external_user_id=f"sp-{user.username}",
                          display_name=user.username, credentials_encrypted=encrypt_secret(json.dumps(payload)),
                          scopes=["playlist-read-private"], status="connected")  # fmt: skip
    db.add(row)
    db.flush()
    return row


# --- every auth method ----------------------------------------------------------------------------------------------


def test_every_way_of_connecting_creates_the_source_with_what_it_needs(
    client: TestClient, app: Any, db: Session, music_dir: Path
) -> None:
    admin_api = complete_setup(client)
    _person(admin_api, "listener")
    listener = _as(app, "listener")
    sources_url = f"{API}/migration/sources"

    # upload: the source is the person's uploads, with no credential
    up = listener.post(f"{API}/migration/uploads", files={"file": ("mix.m3u", M3U, "audio/x-mpegurl")}).json()
    files = listener.post(sources_url, json={"adapter": "files", "upload_ids": [up["id"]],
                                             "settings": {"playlist_folder": "/home/ana/Music/Playlists"}})  # fmt: skip
    assert files.status_code == 201, files.text
    assert files.json()["credential"] is None and files.json()["upload_ids"] == [up["id"]]
    assert files.json()["scope"] == "personal" and files.json()["settings"]["playlist_folder"]
    refused = listener.post(sources_url, json={"adapter": "files", "upload_ids": [up["id"]],
                                               "credential": {"kind": "token", "secret": "x" * 16}})  # fmt: skip
    assert refused.status_code == 422 and "credential" in _fields(refused)

    # username: the account's name at the service, no credential (Last.fm reads with the server's own key)
    fm = listener.post(sources_url, json={"adapter": "lastfm", "account_ref": "ana-listens"})
    assert (
        fm.status_code == 201
        and fm.json()["account_ref"] == "ana-listens"
        and fm.json()["credential"] is None
    )
    keyed = listener.post(sources_url, json={"adapter": "lastfm", "account_ref": "ana",
                                             "credential": {"kind": "token", "secret": LB_TOKEN}})  # fmt: skip
    assert keyed.status_code == 422 and "credential" in _fields(keyed)
    # ListenBrainz: a name, its optional token
    lb = listener.post(sources_url, json={"adapter": "listenbrainz", "account_ref": "ana",
                                          "credential": {"kind": "token", "secret": LB_TOKEN}})  # fmt: skip
    assert lb.status_code == 201 and lb.json()["credential"]["kind"] == "token" and LB_TOKEN not in lb.text
    wrong = listener.post(sources_url, json={"adapter": "listenbrainz", "account_ref": "ana",
                                             "credential": {"kind": "password", "secret": "pw-123456789"}})  # fmt: skip
    assert wrong.status_code == 422 and "credential.kind" in _fields(wrong)

    # oauth: the person's own streaming connection, never someone else's, never a credential
    mine = _spotify_account(db, _user(db, "listener"))
    theirs = _spotify_account(db, _user(db))
    db.commit()
    spotify = listener.post(sources_url, json={"adapter": "spotify_api", "provider_account_id": str(mine.id)})
    assert spotify.status_code == 201 and spotify.json()["provider_account_id"] == str(mine.id)
    assert (
        listener.post(
            sources_url, json={"adapter": "spotify_api", "provider_account_id": str(theirs.id)}
        ).status_code
        == 422
    )
    assert (
        listener.post(
            sources_url, json={"adapter": "spotify_api", "credential": {"kind": "oauth_ref"}}
        ).status_code
        == 422
    )

    # api_key, token, password: server sources, administrators only, in the kinds each server signs in with
    server = {"adapter": "subsonic", "base_url": "http://music.lan:4533"}
    assert (
        listener.post(
            sources_url, json={**server, "credential": {"kind": "api_key", "secret": NEW_KEY}}
        ).status_code
        == 403
    )
    sub = admin_api.post(sources_url, json={**server, "settings": {"tls_verify": False},
                                            "credential": {"kind": "password", "secret": PASSWORD,
                                                           "extra": {"username": "ana"}}})  # fmt: skip
    assert sub.status_code == 201, sub.text
    assert sub.json()["credential"]["kind"] == "password" and sub.json()["credential"]["has_extra"] is True
    assert sub.json()["settings"]["tls_verify"] is False and PASSWORD not in sub.text
    stored = db.get(MigrationSource, uuid.UUID(sub.json()["id"]))
    assert stored is not None
    resolved = credentials.resolve(db, stored)
    assert resolved is not None and resolved.secret == PASSWORD and resolved.extra == {"username": "ana"}
    token = admin_api.post(sources_url, json={**server, "credential": {"kind": "token", "secret": "t" * 16}})
    assert token.status_code == 422 and "subsonic" in json.dumps(_fields(token)).lower()
    no_password = admin_api.post(sources_url, json={**server, "credential": {"kind": "password",
                                                                             "extra": {"username": "ana"}}})  # fmt: skip
    assert no_password.status_code == 422
    jellyfin = {"adapter": "jellyfin", "base_url": "http://jellyfin.lan:8096"}
    assert admin_api.post(sources_url, json={**jellyfin, "credential": {"kind": "api_key", "secret": NEW_KEY}}).status_code == 201  # fmt: skip
    assert admin_api.post(sources_url, json={**jellyfin, "credential": {"kind": "password", "secret": PASSWORD}}).status_code == 422  # fmt: skip

    # plex_pin: created without a secret (the sign-in stores the token); a certificate can wait for the sign-in
    plex = admin_api.post(sources_url, json={"adapter": "plex", "base_url": "http://plex.lan:32400"})
    assert plex.status_code == 201 and plex.json()["credential"] is None
    with_ca = admin_api.post(sources_url, json={"adapter": "plex", "base_url": "https://plex.lan:32400",
                                                "credential": {"kind": "token", "ca_pem": _certificate()}})  # fmt: skip
    assert with_ca.status_code == 201, with_ca.text
    assert with_ca.json()["credential"]["has_ca"] is True and with_ca.json()["credential"]["key_hint"] is None
    pasted = admin_api.post(sources_url, json={"adapter": "plex", "base_url": "http://plex.lan:32400",
                                               "credential": {"kind": "token", "secret": "plex-token-0123456"}})  # fmt: skip
    assert pasted.status_code == 201 and pasted.json()["credential"]["kind"] == "token"

    # path: a folder inside the library bases, or an existing library (administrators)
    folder = music_dir / "shared"
    folder.mkdir()
    fs = admin_api.post(sources_url, json={"adapter": "filesystem", "settings": {"path": str(folder)}})
    assert fs.status_code == 201 and fs.json()["settings"]["path"] == str(folder)
    assert admin_api.post(f"{sources_url}/{fs.json()['id']}/test").json()["ok"] is True
    root = _root(db, "Shared", folder)
    library = admin_api.post(sources_url, json={"adapter": "filesystem", "library_root_id": str(root.id)})
    assert library.status_code == 201 and library.json()["library_root_id"] == str(root.id)
    assert listener.post(sources_url, json={"adapter": "filesystem", "settings": {"path": str(folder)}}).status_code == 403  # fmt: skip
    folder_key = admin_api.post(sources_url, json={"adapter": "filesystem", "settings": {"path": str(folder)},
                                                   "credential": {"kind": "api_key", "secret": NEW_KEY}})  # fmt: skip
    assert folder_key.status_code == 422 and "credential" in _fields(folder_key)

    # storage_location: a Sonara Storage location (administrators)
    cloud = StorageProvider(name="Cloud", kind="s3", flavor="aws")
    db.add(cloud)
    db.flush()
    bucket = StorageLocation(provider_id=cloud.id, name="Bucket", bucket="music", enabled=True)
    db.add(bucket)
    db.commit()
    s3 = admin_api.post(sources_url, json={"adapter": "s3", "storage_location_id": str(bucket.id)})
    assert s3.status_code == 201 and s3.json()["storage_location_id"] == str(bucket.id)
    assert admin_api.post(sources_url, json={"adapter": "s3", "storage_location_id": str(uuid.uuid4())}).status_code == 422  # fmt: skip

    # module: plain settings under settings.config, secret ones in the credential's extra alone
    module = admin_api.post(sources_url, json={"adapter": _Module.id, "settings": {"config": {"url": "https://lib.example"}},
                                               "credential": {"kind": "token", "extra": {"api_key": MODULE_SECRET}}})  # fmt: skip
    assert module.status_code == 201, module.text
    assert (
        module.json()["settings"] == {"config": {"url": "https://lib.example"}}
        and MODULE_SECRET not in module.text
    )
    stored_module = db.get(MigrationSource, uuid.UUID(module.json()["id"]))
    assert stored_module is not None
    module_credential = credentials.resolve(db, stored_module)
    assert module_credential is not None and module_credential.extra == {"api_key": MODULE_SECRET}
    in_settings = admin_api.post(
        sources_url, json={"adapter": _Module.id, "settings": {"config": {"api_key": "x"}}}
    )
    assert in_settings.status_code == 422

    # the kinds each declared method allows, as the connection step reads them
    assert sources.credential_kinds(registry.get("files")) == ()
    assert sources.credential_kinds(registry.get("plex")) == ("token",)
    assert sources.credential_kinds(registry.get("subsonic")) == ("api_key", "password")
    assert sources.credential_kinds(registry.get(_Module.id, db)) == ("api_key", "token", "password")
    for adapter_id in registry.builtin_ids():
        assert set(registry.get(adapter_id).auth_methods) <= set(sources.AUTH_METHODS), adapter_id


# --- correcting a source --------------------------------------------------------------------------------------------


def test_a_source_is_corrected_in_place_and_its_credential_replaced(
    client: TestClient, app: Any, db: Session, music_dir: Path
) -> None:
    admin_api = complete_setup(client)
    _person(admin_api, "listener")
    listener = _as(app, "listener")

    # a mistyped account name is corrected (what the wizard does after a failed test)
    lb = listener.post(
        f"{API}/migration/sources", json={"adapter": "listenbrainz", "account_ref": "anna"}
    ).json()
    url = f"{API}/migration/sources/{lb['id']}"
    fixed = listener.patch(
        url, json={"account_ref": "ana", "credential": {"kind": "token", "secret": LB_TOKEN}}
    )
    assert fixed.status_code == 200, fixed.text
    assert fixed.json()["account_ref"] == "ana" and fixed.json()["credential"]["kind"] == "token"
    assert (
        listener.patch(url, json={"credential": {"kind": "api_key", "secret": LB_TOKEN}}).status_code == 422
    )

    # once a migration from it was approved, what it imported belongs to that account
    owner = _user(db, "listener")
    db.add(MigrationJob(source_id=uuid.UUID(lb["id"]), owner_id=owner.id, kind="import", state="completed",
                        approved_at=utcnow(), approved_by_id=owner.id))  # fmt: skip
    db.commit()
    moved = listener.patch(url, json={"account_ref": "someone-else"})
    assert moved.status_code == 409 and moved.json()["error"]["details"]["reason"] == "account_in_use"
    assert (
        listener.patch(url, json={"account_ref": "ana", "name": "My listens"}).status_code == 200
    )  # unchanged

    # a server whose password was removed after its job gets a new credential; replacing reconnects a disconnected one
    sub = admin_api.post(f"{API}/migration/sources", json={"adapter": "subsonic", "base_url": "http://music.lan:4533",
                                                           "credential": {"kind": "password", "secret": PASSWORD,
                                                                          "extra": {"username": "ana"}}}).json()  # fmt: skip
    sub_url = f"{API}/migration/sources/{sub['id']}"
    assert credentials.remove_after_completion(db, uuid.UUID(sub["id"]))
    db.commit()
    assert admin_api.get(sub_url).json()["credential"] is None
    replaced = admin_api.patch(sub_url, json={"credential": {"kind": "api_key", "secret": NEW_KEY}})
    assert replaced.status_code == 200 and NEW_KEY not in replaced.text
    assert (
        replaced.json()["credential"]["kind"] == "api_key"
        and replaced.json()["credential"]["key_hint"] == NEW_KEY[-4:]
    )
    assert (
        admin_api.patch(sub_url, json={"credential": {"kind": "token", "secret": NEW_KEY}}).status_code == 422
    )
    assert admin_api.delete(sub_url).json()["state"] == "disconnected"
    again = admin_api.patch(sub_url, json={"credential": {"kind": "api_key", "secret": NEW_KEY + "-2"}})
    assert again.json()["state"] == "active" and again.json()["credential"] is not None

    # a folder source points at another folder, an existing library or another storage location
    folder = music_dir / "other"
    folder.mkdir()
    root = _root(db, "Other", folder)
    fs = admin_api.post(
        f"{API}/migration/sources", json={"adapter": "filesystem", "settings": {"path": "/nowhere"}}
    ).json()
    moved_root = admin_api.patch(
        f"{API}/migration/sources/{fs['id']}", json={"library_root_id": str(root.id)}
    )
    assert moved_root.status_code == 200 and moved_root.json()["library_root_id"] == str(root.id)
    assert listener.patch(f"{API}/migration/sources/{lb['id']}", json={"library_root_id": str(root.id)}).status_code == 422  # fmt: skip


# --- the wizard -------------------------------------------------------------------------------------------------------


def _steps(api: ApiClient, plan_id: str) -> dict[str, dict[str, Any]]:
    return {s["key"]: s for s in api.get(f"{API}/migration/plans/{plan_id}/wizard").json()["steps"]}


def test_the_accounts_step_applies_only_to_servers_that_have_accounts(
    client: TestClient, db: Session, music_dir: Path
) -> None:
    admin_api = complete_setup(client)

    def plan_for(body: dict[str, Any]) -> tuple[str, str]:
        source = admin_api.post(f"{API}/migration/sources", json=body)
        assert source.status_code == 201, source.text
        plan = admin_api.post(f"{API}/migration/plans", json={"source_id": source.json()["id"]})
        assert plan.status_code == 201, plan.text
        return source.json()["id"], plan.json()["id"]

    _, lidarr = plan_for({"adapter": "lidarr", "base_url": "http://lidarr.lan:8686",
                          "credential": {"kind": "api_key", "secret": NEW_KEY}})  # fmt: skip
    users = _steps(admin_api, lidarr)["users"]
    assert users["applies"] is False and users["reason"] == "This source has no accounts."
    folder = music_dir / "adopt"
    folder.mkdir()
    _, fs = plan_for({"adapter": "filesystem", "settings": {"path": str(folder)}})
    assert _steps(admin_api, fs)["users"]["applies"] is False
    _, jelly = plan_for({"adapter": "jellyfin", "base_url": "http://jellyfin.lan:8096",
                         "credential": {"kind": "api_key", "secret": NEW_KEY}})  # fmt: skip
    assert _steps(admin_api, jelly)["users"]["applies"] is True  # declared, not checked yet
    source_id, accounts = plan_for({"adapter": _Accounts.id, "base_url": "http://accounts.lan",
                                    "credential": {"kind": "api_key", "secret": NEW_KEY}})  # fmt: skip
    assert _steps(admin_api, accounts)["users"]["applies"] is True

    # the live report decides once there is one
    source = db.get(MigrationSource, uuid.UUID(source_id))
    assert source is not None
    report = CapabilityReport(adapter=_Accounts.id, categories={"users": Support("unsupported", "No accounts here."),
                                                                "playlists": Support("full")})  # fmt: skip
    source.capabilities, source.capabilities_checked_at = report.to_json(), utcnow()
    db.commit()
    assert _steps(admin_api, accounts)["users"]["applies"] is False
    assert wizard.has_accounts(db, source) is False


def test_finishing_the_wizard_keeps_the_synchronization_it_set(client: TestClient, db: Session) -> None:
    complete_setup(client)
    admin = _user(db)
    source = sources.create(db, admin, adapter=_Accounts.id, base_url="http://accounts.lan",
                            credential=sources.CredentialInput(kind="api_key", secret=NEW_KEY))  # fmt: skip
    sources.capabilities(db, admin, source, refresh=True)
    plan = plans.create(db, admin, source_id=source.id, categories={"playlists": {"enabled": True}})
    plan.sync = {"mode": "scheduled", "interval_hours": 24}
    plan.wizard_step = "review"
    db.commit()
    assert wizard.applicable(db, admin, plan)["sync"] is None

    wizard.advance(db, admin, plan, "sync", {})
    assert plan.wizard_step == "sync" and plan.sync == {"mode": "scheduled", "interval_hours": 24}
    wizard.advance(db, admin, plan, "sync", {"sync": {"mode": "manual"}})
    assert plan.sync["mode"] == "manual"


PRESET = {
    "format": "sonara-migration-plan", "format_version": 1, "name": "Playlists from files", "version": "1.0.0",
    "plan": {"adapters": ["files"], "mode": "simple",
             "categories": {"playlists": {"enabled": True}, "users": {"enabled": True}},
             "automation_policy": {"mode": "suppress"}, "sync": {"mode": "manual"}},
}  # fmt: skip


def test_a_template_draft_gets_its_source_at_the_connection_step(
    client: TestClient, app: Any, db: Session
) -> None:
    admin_api = complete_setup(client)
    _person(admin_api, "listener")
    listener = _as(app, "listener")
    person = _user(db, "listener")
    ref = "io.github.open-sonara.plan.playlists-from-files@1.0.0"
    draft = templates.create_draft(db, person, PRESET, name="From a template", ref=ref)
    db.commit()
    assert draft.source_id is None and draft.wizard_step == "source"
    url = f"{API}/migration/plans/{draft.id}/wizard"
    state = listener.get(url).json()
    assert state["next"] == "connection"

    upload = uploads.receive(db, person, "mix.m3u", io.BytesIO(M3U))
    db.commit()
    source = listener.post(
        f"{API}/migration/sources", json={"adapter": "files", "upload_ids": [str(upload.id)]}
    ).json()
    connected = listener.post(url, json={"step": "connection", "data": {"source_id": source["id"]}})
    assert connected.status_code == 200, connected.text
    body = connected.json()
    assert (
        body["source_id"] == source["id"]
        and body["template_ref"] == ref
        and body["wizard_step"] == "connection"
    )
    assert body["categories"]["playlists"]["enabled"] is True
    assert (body["categories"].get("users") or {}).get(
        "enabled"
    ) is not True  # a listener's plan stays personal
    assert listener.get(url).json()["next"] not in ("source", "connection")
    assert (
        db.scalar(select(MigrationPlan.id).where(MigrationPlan.owner_id == person.id)) == draft.id
    )  # no new plan


# --- OAuth sign-ins that come back to the wizard -------------------------------------------------------------------


def _state(url: str) -> str:
    return parse_qs(httpx.URL(url).query.decode())["state"][0]


def test_spotify_and_tidal_sign_ins_come_back_to_the_migration_center(
    client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin_api = complete_setup(client)
    assert (
        admin_api.put(f"{API}/settings/integrations", json={"spotify_client_id": SPOTIFY_CLIENT}).status_code
        == 200
    )
    back = f"/migration/new?plan={uuid.uuid4()}&source=spotify_api"
    authorize = f"{API}/migration/connections/spotify/authorize"
    url = admin_api.post(authorize, json={"return_to": back}).json()["authorize_url"]
    state = _state(url)
    assert spotify_service.pending_return_to(state) == back
    callback = f"{API}/integrations/spotify/callback"
    cancelled = admin_api.get(
        callback, params={"state": state, "error": "access_denied"}, follow_redirects=False
    )
    assert cancelled.status_code == 303
    assert cancelled.headers["location"].startswith(f"{back}&spotify=error&message=")

    # without return_to: the Integrations page, as before
    plain = admin_api.post(authorize).json()["authorize_url"]
    assert spotify_service.pending_return_to(_state(plain)) is None
    old = admin_api.get(
        callback, params={"state": _state(plain), "error": "access_denied"}, follow_redirects=False
    )
    assert old.headers["location"].startswith("/settings/integrations?spotify=error")

    # connected: back to the page with the outcome
    source_page = f"/migration/sources/{uuid.uuid4()}"
    monkeypatch.setattr(spotify_service, "complete_authorization", lambda *_a, **_k: None)
    done_url = admin_api.post(authorize, json={"return_to": source_page}).json()["authorize_url"]
    done = admin_api.get(callback, params={"state": _state(done_url), "code": "abc"}, follow_redirects=False)
    assert done.headers["location"] == f"{source_page}?spotify=connected"

    # only Migration center pages: never another site, another page or a path with dots or backslashes
    for bad in ("https://evil.example/", "//evil.example/x", "/settings/integrations", "/migration/../admin",
                "/migration\\x", "/migrationx"):  # fmt: skip
        assert admin_api.post(authorize, json={"return_to": bad}).status_code == 422, bad
    assert same_site_path("//evil.example", "/migration") is None
    assert same_site_path("/migration?plan=1", "/migration") == "/migration?plan=1"

    # TIDAL the same way
    cfg = get_settings()
    monkeypatch.setattr(cfg, "tidal_client_id", "tidal-id")
    monkeypatch.setattr(cfg, "tidal_client_secret", SecretStr("tidal-secret"))
    tidal_url = admin_api.post(
        f"{API}/migration/connections/tidal/authorize", json={"return_to": back}
    ).json()
    tidal_state = _state(tidal_url["authorize_url"])
    assert tidal_account.pending_return_to(tidal_state) == back
    tidal_back = admin_api.get(f"{API}/integrations/tidal/callback", params={"state": tidal_state, "error": "access_denied"},
                               follow_redirects=False)  # fmt: skip
    assert tidal_back.headers["location"].startswith(f"{back}&tidal=error&message=")


def test_a_source_whose_credential_was_deleted_isnt_synchronized_until_it_gets_a_new_one(
    client: TestClient, db: Session
) -> None:
    admin_api = complete_setup(client)
    admin = _user(db)
    source = sources.create(db, admin, adapter=_Accounts.id, base_url="http://accounts.lan",
                            credential=sources.CredentialInput(kind="api_key", secret=NEW_KEY,
                                                               remove_after="completion"))  # fmt: skip
    plan = plans.create(db, admin, source_id=source.id, categories={"playlists": {"enabled": True}})
    db.commit()
    url = f"{API}/migration/sources/{source.id}"
    assert admin_api.get(url).json()["credential_missing"] is False

    assert credentials.remove_after_completion(db, source.id)  # the migration that used it finished
    db.commit()
    assert admin_api.get(url).json()["credential_missing"] is True
    now = admin_api.post(f"{API}/migration/plans/{plan.id}/sync")
    assert now.status_code == 409 and now.json()["error"]["details"]["reason"] == "no_credential"
    scheduled = admin_api.put(
        f"{API}/migration/plans/{plan.id}/sync", json={"mode": "scheduled", "interval_hours": 24}
    )
    assert scheduled.status_code == 409 and scheduled.json()["error"]["details"]["reason"] == "no_credential"
    assert admin_api.put(f"{API}/migration/plans/{plan.id}/sync", json={"mode": "manual"}).status_code == 200

    replaced = admin_api.patch(url, json={"credential": {"kind": "api_key", "secret": NEW_KEY}})
    assert replaced.json()["credential_missing"] is False
    assert admin_api.post(f"{API}/migration/plans/{plan.id}/sync").status_code == 202

    # sources read without a credential never miss one; a Plex source with only its certificate does
    upload = uploads.receive(db, admin, "mix.m3u", io.BytesIO(M3U))
    db.commit()
    files = admin_api.post(
        f"{API}/migration/sources", json={"adapter": "files", "upload_ids": [str(upload.id)]}
    )
    assert files.json()["credential_missing"] is False
    plex = admin_api.post(f"{API}/migration/sources", json={"adapter": "plex", "base_url": "https://plex.lan:32400",
                                                            "credential": {"kind": "token", "ca_pem": _certificate()}})  # fmt: skip
    assert plex.json()["credential_missing"] is True
