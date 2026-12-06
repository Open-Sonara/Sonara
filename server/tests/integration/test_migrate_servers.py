"""Sonara Migration (Phase 38) server and streaming sources with a database (builder MS), against recorded responses:
a Subsonic migration end to end through the engine with stand-ins for the other builders' writers (records reach the
right categories, nothing secret lands in a row, an event or an answer), source accounts and the reachability check at
approval, Plex history imported, paused and resumed without importing twice and synced from its checkpoint, Jellyfin's
accounts mapped to Sonara accounts with one key, Plex's PIN sign-in, and Spotify's and TIDAL's incremental consent with
what each serves (non-owned playlists, cursor paging)."""

from __future__ import annotations

import json
import time
import uuid
from collections import defaultdict
from collections.abc import Iterator
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.crypto import encrypt_secret
from sonara.core.errors import Conflict
from sonara.models import (
    AuditLog,
    MigrationCheckpoint,
    MigrationJob,
    MigrationSource,
    MigrationSourceCredential,
    ProviderAccount,
    User,
)
from sonara.providers import spotify as spotify_provider
from sonara.providers.catalog import http as catalog_http
from sonara.providers.catalog import tidal as tidal_provider
from sonara.services import spotify as spotify_service
from sonara.services import tidal_account
from sonara.services.migrate import credentials, engine, plans, sources
from sonara.services.migrate.adapters import server_common, spotify_api, subsonic, tidal_api
from sonara.services.migrate.adapters.module import InvalidRecord
from tests.helpers import ApiClient, complete_setup, login
from tests.migrate_fakes import (
    ALICE,
    API_KEY,
    BOB,
    JELLYFIN_KEY,
    PLEX_TOKEN,
    fixture,
    jellyfin_server,
    navidrome,
    plex_server,
    query,
    records,
)

pytestmark = pytest.mark.integration
API = "/api/v1"
CATEGORIES = ("playlists", "smart_playlists", "favorites", "ratings", "play_counts", "history", "follows")
SPOTIFY_CLIENT = "0123456789abcdef0123456789abcdef"
PLEX_SIGNED_IN = "plex-auth-token-Qw7Er9Ty"


def _user(db: Session, username: str = "admin") -> User:
    user = db.scalar(select(User).where(User.username == username))
    assert user is not None
    return user


def _person(admin: ApiClient, name: str, role: str = "user") -> None:
    r = admin.post(f"{API}/users", json={"username": name, "password": f"{name}-password-1", "display_name": name,
                                         "roles": [role]})  # fmt: skip
    assert r.status_code == 201, r.text


@pytest.fixture
def server_routes(app: Any) -> None:
    """The MS router (the lead registers it in ``api/v1/__init__.py`` at merge)."""
    from sonara.api.v1 import migrate_servers

    app.include_router(migrate_servers.router, prefix=API)


@pytest.fixture
def writers() -> Iterator[dict[str, list[tuple[str, Any, Any]]]]:
    """Stand-ins for the other builders' category handlers (ML, MH, MC): they record what reached them
    ``(source user, Sonara user, record)`` and count it imported. ``writers["pause"]`` pauses the job once."""
    engine.handlers()  # load the builders' modules first so they don't replace these later
    saved = {c: engine._HANDLERS.get(c) for c in CATEGORIES}
    seen: dict[str, list[tuple[str, Any, Any]]] = defaultdict(list)

    def make(category: str) -> tuple[Any, Any]:
        def estimate(pctx: engine.PreviewContext) -> Any:
            return pctx.adapter.estimate(pctx.adapter_ctx, pctx.category, pctx.options)

        def apply(sctx: engine.StageContext, batch: list[Any]) -> engine.BatchResult:
            result = engine.BatchResult()
            for record in batch:
                seen[category].append((sctx.scope.source_user_id, sctx.scope.user_id, record))
                result.imported += 1
            if seen.get("pause") == [] and len(seen[category]) == len(batch):
                seen.pop("pause")
                sctx.db.execute(
                    update(MigrationJob).where(MigrationJob.id == sctx.job.id).values(state="pausing")
                )
            return result

        return estimate, apply

    for category in CATEGORIES:
        estimate, apply = make(category)
        engine.register_category(category, estimate=estimate, apply=apply)
    try:
        yield seen
    finally:
        for category, handler in saved.items():
            if handler is not None:
                engine._HANDLERS[category] = handler
            else:
                engine.unregister_category(category)


def _run(db: Session, job: MigrationJob, admin: User, *, expect: str = "completed") -> MigrationJob:
    """Preview, approve the preview as shown, run."""
    db.commit()
    assert engine.run(job.id, worker_id="w1") == "ready"
    db.expire_all()
    fresh = db.get(MigrationJob, job.id)
    assert fresh is not None
    engine.approve(db, fresh, admin, preview_fingerprint=fresh.preview_fingerprint)
    db.commit()
    assert engine.run(job.id, worker_id="w1") == expect
    db.expire_all()
    done = db.get(MigrationJob, job.id)
    assert done is not None
    return done


def _rows_text(db: Session) -> str:
    """Every stored row a secret could leak into (the encrypted credential aside), as text."""
    tables = ("migration_sources", "migration_plans", "migration_jobs", "migration_job_stages", "migration_checkpoints",
              "migration_journal", "migration_review_items", "migration_source_mappings", "migration_user_mappings",
              "migration_deferred_events", "audit_logs", "notifications", "flow_events")  # fmt: skip
    out = []
    for table in tables:
        out += [str(row[0]) for row in db.execute(text(f"SELECT CAST(t AS text) FROM {table} t"))]  # noqa: S608
    return "\n".join(out)


# --- Subsonic through the engine ------------------------------------------------------------------------------------


def test_a_subsonic_migration_reaches_the_writers_and_keeps_its_key_secret(
    client: TestClient, db: Session, writers: dict[str, list[Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    admin_api = complete_setup(client)
    fake = navidrome(monkeypatch)
    r = admin_api.post(f"{API}/migration/sources", json={"adapter": "subsonic", "base_url": "http://music.lan:4533",
                                                         "credential": {"kind": "api_key", "secret": API_KEY}})  # fmt: skip
    assert r.status_code == 201, r.text
    source_id = r.json()["id"]
    answers = [r.text]
    test = admin_api.post(f"{API}/migration/sources/{source_id}/test")
    assert test.status_code == 200 and test.json()["ok"] is True and test.json()["account_ref"] == "alice"
    caps = admin_api.get(f"{API}/migration/sources/{source_id}/capabilities", params={"refresh": True})
    assert caps.json()["categories"]["media"]["level"] == "needs_setup"
    users = admin_api.get(f"{API}/migration/sources/{source_id}/users")
    assert users.status_code == 200, users.text
    readable = {u["source_user_id"]: u["readable"] for u in users.json()["items"]}
    assert readable["alice"]["favorites"] == "full" and readable["bob"]["favorites"] == "needs_permission"
    assert readable["bob"]["playlists"] == "partial" and readable["alice"]["history"] == "unsupported"
    libraries = admin_api.get(f"{API}/migration/sources/{source_id}/libraries")
    assert [lib["name"] for lib in libraries.json()["items"]] == ["Music Library"]
    answers += [test.text, caps.text, users.text, libraries.text]

    admin = _user(db)
    source = db.get(MigrationSource, uuid.UUID(source_id))
    assert source is not None and source.account_ref == "alice"
    plan = plans.create(db, admin, source_id=source.id,
                        categories={c: {"enabled": True} for c in ("playlists", "favorites", "ratings", "play_counts")})  # fmt: skip
    job = _run(db, engine.create_job(db, plan, admin), admin)
    assert job.state == "completed", job.report
    playlist = writers["playlists"][0][2]
    assert [i.track.source_id for i in playlist.items] == ["tr-1", "tr-2", "tr-1"]
    assert [r[2].kind for r in writers["favorites"]] == ["track", "album", "artist"]
    assert {r[2].value for r in writers["ratings"]} == {4.0}
    assert all(r[2].play_count == 12 for r in writers["play_counts"]) and len(writers["play_counts"]) == 3
    assert {r[1] for rows in writers.values() for r in rows} == {admin.id}

    called = {p.removeprefix("rest/").removesuffix(".view") for p in fake.paths()}
    assert called <= subsonic.READ_METHODS and fake.methods() == {"GET"}
    for answer in answers:
        assert API_KEY not in answer
    assert API_KEY not in _rows_text(db)
    stored = db.scalar(
        select(MigrationSourceCredential).where(MigrationSourceCredential.source_id == source.id)
    )
    assert stored is not None and API_KEY.encode() not in stored.secret_encrypted


def test_approval_refuses_a_source_that_no_longer_answers(
    client: TestClient, db: Session, writers: dict[str, list[Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    complete_setup(client)
    admin = _user(db)
    fake = navidrome(monkeypatch)
    source = sources.create(db, admin, adapter="subsonic", base_url="http://music.lan:4533", account_ref="alice",
                            credential=sources.CredentialInput(kind="api_key", secret=API_KEY))  # fmt: skip
    plan = plans.create(db, admin, source_id=source.id, categories={"favorites": {"enabled": True}})
    job = engine.create_job(db, plan, admin)
    db.commit()
    assert engine.run(job.id, worker_id="w1") == "ready"
    db.expire_all()
    job = db.get(MigrationJob, job.id)  # type: ignore[assignment]
    fake.route("rest/ping.view", {"subsonic-response": {"status": "failed", "version": "1.16.1",
                                                        "error": {"code": 44, "message": "Invalid API key"}}})  # fmt: skip
    with pytest.raises(Conflict) as caught:
        engine.approve(db, job, admin, preview_fingerprint=job.preview_fingerprint)
    problems = caught.value.details["problems"]
    assert any("can't reach" in p and "API key" in p for p in problems) and API_KEY not in str(problems)


# --- Plex history: pause, resume, sync ----------------------------------------------------------------------------


def _plays(count: int, start: int = 1764000000, account: int = 1) -> list[dict[str, Any]]:
    return [{"historyKey": f"/status/sessions/history/{start + n}", "ratingKey": str(1001 + n % 3),
             "librarySectionID": "3", "title": f"Song {n % 3}", "grandparentTitle": "Aurora Lane",
             "parentTitle": "Dawn", "type": "track", "viewedAt": start + n * 60, "accountID": account}
            for n in range(count)]  # fmt: skip


def test_plex_history_resumes_after_a_pause_and_syncs_from_its_checkpoint(
    client: TestClient, db: Session, writers: dict[str, list[Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    complete_setup(client)
    admin = _user(db)
    plays = _plays(server_common.PAGE_SIZE + 5)
    fake = plex_server(monkeypatch, history=plays)
    source = sources.create(db, admin, adapter="plex", base_url="http://plex.lan:32400", settings_={"account_id": "1"},
                            credential=sources.CredentialInput(kind="token", secret=PLEX_TOKEN))  # fmt: skip
    plan = plans.create(db, admin, source_id=source.id, categories={"history": {"enabled": True}})
    writers["pause"] = []  # the person pauses after the first batch
    job = _run(db, engine.create_job(db, plan, admin), admin, expect="paused")
    imported = len(writers["history"])
    assert 0 < imported <= server_common.PAGE_SIZE

    # restarted (another worker), it continues from its checkpoint: every play once
    engine.resume(db, job, admin)
    db.commit()
    assert engine.run(job.id, worker_id="w2") == "completed"
    keys = [r[2].source_event_id for r in writers["history"]]
    assert len(keys) == len(set(keys)) == len(plays)
    starts = [r.headers["X-Plex-Container-Start"] for r in fake.seen
              if r.url.path == "/status/sessions/history/all" and query(r).get("sort") == "viewedAt:asc"]  # fmt: skip
    assert str(server_common.PAGE_SIZE) in starts
    checkpoint = db.scalar(select(MigrationCheckpoint).where(MigrationCheckpoint.source_id == source.id,
                                                             MigrationCheckpoint.category == "history"))  # fmt: skip
    assert checkpoint is not None and checkpoint.cursor == {"viewed_at": plays[-1]["viewedAt"]}

    # a sync asks only for plays from the checkpoint on (viewedAt>=): the play at the checkpoint comes again with the
    # same source_event_id, which the history writer already holds
    since = checkpoint.cursor["viewed_at"]
    plays += _plays(2, start=plays[-1]["viewedAt"] + 600)
    sync = _run(db, engine.create_job(db, plan, admin, kind="sync"), admin)
    assert sync.state == "completed"
    asked = [query(r) for r in fake.seen if r.url.path == "/status/sessions/history/all"][-1]
    assert asked["viewedAt>"] == str(since)
    synced = [r[2].source_event_id for r in writers["history"][len(keys) :]]
    assert synced == [keys[-1], *(p["historyKey"] for p in plays[-2:])]
    db.expire_all()
    later = db.scalar(select(MigrationCheckpoint).where(MigrationCheckpoint.source_id == source.id,
                                                        MigrationCheckpoint.category == "history"))  # fmt: skip
    assert later is not None and later.cursor == {"viewed_at": plays[-1]["viewedAt"]}
    assert PLEX_TOKEN not in _rows_text(db)


# --- Jellyfin accounts -------------------------------------------------------------------------------------------------


def test_jellyfin_accounts_go_to_the_mapped_sonara_accounts_with_one_key(
    client: TestClient, db: Session, writers: dict[str, list[Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    admin_api = complete_setup(client)
    _person(admin_api, "robert")
    admin, robert = _user(db), _user(db, "robert")
    fake = jellyfin_server(monkeypatch)
    source = sources.create(db, admin, adapter="jellyfin", base_url="http://jellyfin.lan:8096",
                            credential=sources.CredentialInput(kind="api_key", secret=JELLYFIN_KEY))  # fmt: skip
    plan = plans.create(db, admin, source_id=source.id, categories={"favorites": {"enabled": True},
                                                                     "play_counts": {"enabled": True}})  # fmt: skip
    plans.set_user_mapping(db, admin, plan, source_user_id=ALICE, action="existing", user_id=admin.id)
    plans.set_user_mapping(db, admin, plan, source_user_id=BOB, action="existing", user_id=robert.id)
    job = _run(db, engine.create_job(db, plan, admin), admin)
    assert job.state == "completed", job.report
    by_account = {(s, u) for s, u, _r in writers["favorites"]}
    assert by_account == {(ALICE, admin.id), (BOB, robert.id)}
    assert {q["userId"] for q in fake.queries("Items") if "userId" in q} == {ALICE, BOB}
    assert {r.headers["Authorization"] for r in fake.seen} == {f'MediaBrowser Token="{JELLYFIN_KEY}"'}
    saved = db.scalars(select(MigrationCheckpoint).where(MigrationCheckpoint.source_id == source.id)).all()
    assert {(c.source_user_id, c.category) for c in saved} == {(ALICE, "favorites"), (BOB, "favorites"),
                                                                (ALICE, "play_counts"), (BOB, "play_counts")}  # fmt: skip
    assert all("saved_since" in c.cursor for c in saved)


# --- Plex sign-in --------------------------------------------------------------------------------------------------


def test_plex_sign_in_stores_the_token_without_showing_it(
    client: TestClient, app: Any, db: Session, server_routes: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin_api = complete_setup(client)
    fake = plex_server(monkeypatch)
    fake.hosts["plex.tv"] = "52.4.10.20"  # plex.tv is on the internet: reached over https only
    pin = fixture("plex", "pin")
    approved = {"done": False}
    fake.route("api/v2/pins", lambda r: httpx.Response(201, json=pin))
    fake.route(
        f"api/v2/pins/{pin['id']}",
        lambda r: dict(pin, authToken=PLEX_SIGNED_IN if approved["done"] else None),
    )
    created = admin_api.post(f"{API}/migration/sources", json={"adapter": "plex", "base_url": "http://plex.lan:32400",
                                                               "settings": {"account_id": "1"}})  # fmt: skip
    assert created.status_code == 201, created.text
    source_id = created.json()["id"]

    started = admin_api.post(f"{API}/migration/sources/{source_id}/plex/pin")
    assert started.status_code == 200, started.text
    body = started.json()
    assert body["pin_id"] == str(pin["id"]) and body["code"] == pin["code"]
    assert (
        body["auth_url"].startswith("https://app.plex.tv/auth#?")
        and f"code={pin['code']}" in body["auth_url"]
    )
    asked = next(r for r in fake.seen if r.url.path == "/api/v2/pins")
    assert asked.method == "POST" and asked.url.scheme == "https" and asked.headers["host"] == "plex.tv"
    assert query(asked)["strong"] == "true" and asked.headers["X-Plex-Product"] == "Sonara"
    assert asked.headers["X-Plex-Client-Identifier"] in body["auth_url"]

    check = f"{API}/migration/sources/{source_id}/plex/pin/{body['pin_id']}"
    assert admin_api.post(check).json() == {"state": "waiting"}
    approved["done"] = True
    done = admin_api.post(check)
    assert done.json() == {"state": "connected"} and PLEX_SIGNED_IN not in done.text
    assert PLEX_SIGNED_IN not in admin_api.get(f"{API}/migration/sources/{source_id}").text
    assert admin_api.post(check).status_code == 404  # used once
    again = admin_api.post(f"{API}/migration/sources/{source_id}/plex/pin").json()
    fake.route(
        f"api/v2/pins/{again['pin_id']}", lambda r: httpx.Response(404, json={"errors": [{"code": 1020}]})
    )
    assert admin_api.post(check).json() == {"state": "expired"}  # plex.tv forgot the PIN: start again
    assert admin_api.post(check).status_code == 404
    source = db.get(MigrationSource, uuid.UUID(source_id))
    assert source is not None
    resolved = credentials.resolve(db, source)
    assert resolved is not None and resolved.kind == "token" and resolved.secret == PLEX_SIGNED_IN
    entry = db.scalar(select(AuditLog).where(AuditLog.action == "migration.plex_signed_in"))
    assert entry is not None and PLEX_SIGNED_IN not in str(entry.details)
    tested = admin_api.post(f"{API}/migration/sources/{source_id}/test")
    assert tested.json()["ok"] is True
    assert fake.seen[-1].headers["X-Plex-Token"] == PLEX_SIGNED_IN

    _person(admin_api, "listener")
    raw = TestClient(app, base_url="http://testserver")
    raw.__enter__()
    listener = login(raw, "listener", "listener-password-1")
    assert listener.post(f"{API}/migration/sources/{source_id}/plex/pin").status_code == 403
    db.commit()
    assert PLEX_SIGNED_IN not in _rows_text(db)


# --- Spotify ---------------------------------------------------------------------------------------------------------


class FakeSpotify:
    """api.spotify.com and accounts.spotify.com from recorded responses; every API request is kept."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.token_scope: str | None = None
        self.rate_limited = False

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "accounts.spotify.com":
            body: dict[str, Any] = {"access_token": "fresh-access", "refresh_token": "fresh-refresh",
                                    "expires_in": 3600}  # fmt: skip
            if self.token_scope is not None:
                body["scope"] = self.token_scope
            return httpx.Response(200, json=body)
        assert request.url.host == "api.spotify.com"
        self.requests.append(request)
        if self.rate_limited:
            return httpx.Response(429, headers={"Retry-After": "7"}, json={"error": {"status": 429}})
        path = request.url.path.removeprefix("/v1")
        routes = {"/me": "me", "/me/tracks": "saved_tracks", "/me/albums": "saved_albums", "/me/following": "following",
                  "/me/playlists": "playlists", "/me/player/recently-played": "recently_played",
                  "/playlists/5RoadTripPlaylistAAAAAA/items": "playlist_items"}  # fmt: skip
        if path in routes:
            return httpx.Response(200, json=fixture("spotify", routes[path]))
        if path == "/playlists/7SharedWithFriendsBBBBB/items":
            items = fixture("spotify", "playlist_items")
            return httpx.Response(200, json=dict(items, items=items["items"][:1], total=1))
        return httpx.Response(403, json={"error": {"status": 403, "message": "Forbidden"}})

    def paths(self) -> list[str]:
        return [r.url.path.removeprefix("/v1") for r in self.requests]


def _spotify_account(db: Session, user: User, scopes: tuple[str, ...]) -> ProviderAccount:
    payload = {"access_token": "access-1", "refresh_token": "refresh-1", "expires_at": time.time() + 3600,
               "scope": " ".join(scopes)}  # fmt: skip
    row = ProviderAccount(provider="spotify", user_id=user.id, external_user_id="listener42", display_name="Listener",
                          credentials_encrypted=encrypt_secret(json.dumps(payload)), scopes=list(scopes),
                          status="connected")  # fmt: skip
    db.add(row)
    db.flush()
    return row


def test_spotify_asks_for_library_access_only_for_a_migration_and_reads_what_spotify_serves(
    client: TestClient, db: Session, server_routes: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin_api = complete_setup(client)
    assert (
        admin_api.put(f"{API}/settings/integrations", json={"spotify_client_id": SPOTIFY_CLIENT}).status_code
        == 200
    )
    fake = FakeSpotify()
    monkeypatch.setattr(spotify_provider, "transport", httpx.MockTransport(fake.handle))
    admin = _user(db)
    row = _spotify_account(db, admin, spotify_provider.SCOPES)
    db.commit()

    connections = admin_api.get(f"{API}/migration/connections").json()["spotify"]
    assert connections["connected"] is True and connections["library_access"] is False
    assert connections["missing_scopes"] == list(spotify_provider.LIBRARY_SCOPES)
    url = admin_api.post(f"{API}/migration/connections/spotify/authorize").json()["authorize_url"]
    asked = parse_qs(httpx.URL(url).query.decode())["scope"][0].split()
    assert asked == [*spotify_provider.SCOPES, *spotify_provider.LIBRARY_SCOPES]

    source = sources.create(db, admin, adapter="spotify_api", provider_account_id=row.id)
    adapter = spotify_api.SpotifyApiAdapter()
    ctx = sources.context(db, source, user_id=admin.id)
    report = adapter.capabilities(ctx)
    assert report.get("favorites").level == "needs_permission" and "Reconnect" in (
        report.get("favorites").reason or ""
    )
    assert report.get("playlists").level == "partial" and any("5 people" in n for n in report.notes)
    blocked = records(adapter.iter_records(ctx, "favorites", None))
    assert len(blocked) == 1 and isinstance(blocked[0], InvalidRecord) and not fake.requests
    assert adapter.estimate(ctx, "history", {}).unavailable

    # the person allowed library access (Spotify sent no scope list back: what was asked is kept)
    state = parse_qs(httpx.URL(url).query.decode())["state"][0]
    spotify_service.complete_authorization(db, admin, code="the-code", state=state, error=None, ip=None)
    db.refresh(row)
    assert set(row.scopes) == {*spotify_provider.SCOPES, *spotify_provider.LIBRARY_SCOPES}
    db.commit()
    assert admin_api.get(f"{API}/migration/connections").json()["spotify"]["library_access"] is True

    ctx = sources.context(db, source, user_id=admin.id)
    favorites = records(adapter.iter_records(ctx, "favorites", None))
    assert [(f.kind, f.source_id) for f in favorites] == [
        ("track", "track:4uLU6hMCjMI75M1A2tKUQC"), ("track", "track:2takcwOaAZWiXQijPHIx7B"),
        ("album", "album:6akEvsycLGftJxYudPjmqK")]  # fmt: skip
    first = favorites[0].track
    assert first.provider_ids == {"spotify": "4uLU6hMCjMI75M1A2tKUQC"} and first.isrc == "GBAYE2100001"
    assert favorites[0].created_at is not None and favorites[2].artist == "Aurora Lane"
    follows = records(adapter.iter_records(ctx, "follows", None))
    assert [(f.name, f.provider_ids) for f in follows] == [
        ("Aurora Lane", {"spotify": "0OdUWJ0sBjDrqHygGUXeCF"})
    ]

    playlists = {p.name: p for p in records(adapter.iter_records(ctx, "playlists", None))}
    followed = playlists["Today's Top Hits"]
    assert (
        followed.items == []
        and followed.extra["items_available"] is False
        and followed.visibility == "public"
    )
    road = playlists["Road Trip"]
    assert [i.track.title for i in road.items] == [
        "First Light",
        "Second Wind",
        "First Light",
        "Home Recording",
    ]
    assert road.items[3].track.extra["local_file"] is True and road.items[3].track.provider_ids == {}
    assert road.visibility == "private" and road.description == "For the long drive"
    assert playlists["Shared"].collaborative is True and len(playlists["Shared"].items) == 1
    assert (
        "/playlists/37i9dQZF1DXcBWIGoYBM5M/items" not in fake.paths()
    )  # never asked for what Spotify won't serve
    warnings = adapter.estimate(ctx, "playlists", {}).warnings
    assert warnings and "1 playlist(s)" in warnings[0]

    pages = list(adapter.iter_records(ctx, "history", None))
    listens = records(pages)
    assert [lst.track.title for lst in listens] == ["First Light", "Second Wind"]
    assert all(lst.counted is True and lst.played_ms is None for lst in listens)
    newest = 1796504400123  # 2026-12-05T21:00:00.123Z, the newest play (not Spotify's cursor)
    assert pages[-1].checkpoint == {"after": newest}
    list(adapter.changes_since(ctx, "history", pages[-1].checkpoint))
    assert query(fake.requests[-1])["after"] == str(newest)
    assert {r.method for r in fake.requests} == {"GET"}

    fake.rate_limited = True
    with pytest.raises(engine.WaitFor) as waiting:
        list(adapter.iter_records(ctx, "follows", None))
    assert waiting.value.reason == "source" and waiting.value.retry_at is not None


# --- TIDAL -----------------------------------------------------------------------------------------------------------


class FakeTidal:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "auth.tidal.com":
            return httpx.Response(200, json={"access_token": "app-token", "expires_in": 3600})
        assert request.url.host == "openapi.tidal.com"
        self.requests.append(request)
        path = request.url.path.removeprefix("/v2")
        q = parse_qs(request.url.query.decode())
        if path == "/userCollectionTracks/me/relationships/items":
            page = "collection_tracks_2" if q.get("page[cursor]") == ["c2Vjb25k"] else "collection_tracks_1"
            return httpx.Response(200, json=fixture("tidal", page))
        routes = {"/users/me": "users_me", "/tracks": "tracks", "/userCollectionAlbums/me/relationships/items":
                  "collection_albums", "/albums": "albums", "/userCollectionArtists/me/relationships/items":
                  "collection_artists", "/artists": "artists", "/playlists": "playlists",
                  "/playlists/550e8400-e29b-41d4-a716-446655440000/relationships/items": "playlist_items"}  # fmt: skip
        if path in routes:
            return httpx.Response(200, json=fixture("tidal", routes[path]))
        return httpx.Response(404, json={"errors": [{"status": "404"}]})


def test_tidal_favorites_need_collection_access_and_follow_cursor_pages(
    client: TestClient, db: Session, server_routes: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin_api = complete_setup(client)
    cfg = get_settings()
    monkeypatch.setattr(cfg, "tidal_client_id", "tidal-id")
    monkeypatch.setattr(cfg, "tidal_client_secret", SecretStr("tidal-secret"))
    fake = FakeTidal()
    monkeypatch.setattr(catalog_http, "transport", httpx.MockTransport(fake.handle))
    monkeypatch.setattr(catalog_http.time, "sleep", lambda _s: None)
    tidal_provider.forget_token()
    admin = _user(db)
    payload = {"access_token": "user-token", "refresh_token": "user-refresh", "expires_at": time.time() + 3600,
               "scope": "playlists.read user.read"}  # fmt: skip
    row = ProviderAccount(provider="tidal", user_id=admin.id, external_user_id="123456", display_name="listener",
                          credentials_encrypted=encrypt_secret(json.dumps(payload)),
                          scopes=list(tidal_provider.USER_SCOPES), status="connected")  # fmt: skip
    db.add(row)
    db.commit()

    assert admin_api.get(f"{API}/migration/connections").json()["tidal"]["missing_scopes"] == [
        "collection.read"
    ]
    url = admin_api.post(f"{API}/migration/connections/tidal/authorize").json()["authorize_url"]
    assert parse_qs(httpx.URL(url).query.decode())["scope"] == ["playlists.read user.read collection.read"]
    assert parse_qs(httpx.URL(tidal_account.start_authorization(db, admin)).query.decode())["scope"] == [
        "playlists.read user.read"]  # a regular connection asks for what it always did  # fmt: skip

    source = sources.create(db, admin, adapter="tidal_api", provider_account_id=row.id)
    adapter = tidal_api.TidalApiAdapter()
    ctx = sources.context(db, source, user_id=admin.id)
    assert adapter.capabilities(ctx).get("favorites").level == "needs_permission"
    assert adapter.test(ctx).account_ref == "123456"

    row.scopes = [*tidal_provider.USER_SCOPES, "collection.read"]
    db.flush()
    pages = list(adapter.iter_records(ctx, "favorites", None))
    assert pages[0].cursor == {"phase": "tracks", "cursor": "c2Vjb25k"} and pages[-1].cursor is None
    favorites = records(pages)
    assert [(f.kind, f.source_id) for f in favorites] == [
        ("track", "track:251380837"), ("track", "track:251380838"), ("track", "track:99999999"),
        ("album", "album:251380836")]  # fmt: skip
    assert favorites[0].track.title == "First Light" and favorites[0].track.isrc == "GBAYE2100001"
    assert favorites[0].track.duration_ms == 241000 and favorites[0].created_at is not None
    assert favorites[2].track.extra == {"unavailable": True}  # TIDAL no longer serves it: kept, not guessed
    assert (favorites[3].name, favorites[3].artist) == ("Dawn", "Aurora Lane")
    cursors = [parse_qs(r.url.query.decode()).get("page[cursor]") for r in fake.requests
               if r.url.path.endswith("/userCollectionTracks/me/relationships/items")]  # fmt: skip
    assert cursors == [None, ["c2Vjb25k"]]

    # a run stopped after the first page resumes on the page its cursor names
    fake.requests.clear()
    resumed = records(adapter.iter_records(ctx, "favorites", pages[0].cursor))
    assert [f.source_id for f in resumed] == ["track:99999999", "album:251380836"]
    assert parse_qs(fake.requests[0].url.query.decode())["page[cursor]"] == ["c2Vjb25k"]

    follows = records(adapter.iter_records(ctx, "follows", None))
    assert [(f.name, f.provider_ids, f.followed_at is not None) for f in follows] == [
        ("Aurora Lane", {"tidal": "7804"}, True)]  # fmt: skip
    playlist = records(adapter.iter_records(ctx, "playlists", None))[0]
    assert playlist.name == "Road Trip" and playlist.visibility == "private"
    assert [(i.track.source_id, i.track.extra.get("playlist_item_id")) for i in playlist.items] == [
        ("251380837", "a1"), ("251380838", "a2"), ("251380837", "a4"), ("424242", "a5")]  # the video is skipped  # fmt: skip
    assert playlist.items[3].track.extra["unavailable"] is True
    assert {r.method for r in fake.requests} == {"GET"}
    with pytest.raises(Exception, match="history"):
        list(adapter.iter_records(ctx, "history", None))
