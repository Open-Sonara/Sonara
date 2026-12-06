"""Sonara Migration (Phase 38) server sources without a database (builder MS): Subsonic/OpenSubsonic, Plex,
Jellyfin and Emby, Lidarr against recorded responses (``tests/migrate_fakes.py``). Connections valid and invalid (401,
wrong product, unsupported version, TLS failure, private network refused), version and capability detection
(Navidrome's made-up paths, OpenSubsonic against plain Subsonic), paging to the last page and resuming from a cursor,
playlists in order with duplicates, the records each category yields for the other builders' writers, Plex history
with ``viewedAt>=`` and account ids, Jellyfin's accounts with one key and incremental user data, Emby's headers,
Lidarr's records without credential endpoints, read-only access and redaction of every secret from errors and logs."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from sonara.core import outbound
from sonara.services.migrate import records as rec
from sonara.services.migrate.adapters import jellyfin, lidarr, plex, server_common, subsonic
from sonara.services.migrate.adapters.module import InvalidRecord
from sonara.services.migrate.base import NotSupported, SourceUnreachable
from sonara.services.migrate.categories import AREAS
from tests.migrate_fakes import (
    ALICE,
    API_KEY,
    BOB,
    BOB_KEY,
    JELLYFIN_KEY,
    LIDARR_KEY,
    PASSWORD,
    PLEX_TOKEN,
    FakeServer,
    captured_logs,
    context,
    fixture,
    jellyfin_server,
    lidarr_server,
    navidrome,
    plain_subsonic,
    plex_server,
    query,
    records,
    subsonic_failed,
)

# --- shared helpers ---------------------------------------------------------------------------------------------


def test_times_versions_and_ids_from_any_source_shape() -> None:
    parse = server_common.parse_time
    assert parse("2026-11-28T20:00:00.1234567Z") == datetime(2026, 11, 28, 20, 0, 0, 123456, tzinfo=UTC)
    assert parse("2026-11-28T20:00:00") == datetime(2026, 11, 28, 20, tzinfo=UTC)
    assert parse(1764300000) == parse("1764300000") == parse(1764300000000)
    assert parse("0001-01-01T00:00:00Z") is None and parse(0) is None and parse("never") is None
    assert parse("2999-01-01T00:00:00Z") is None  # a date in the future isn't a play time
    assert server_common.version_tuple("1.42.2.10156-f737b826c") == (1, 42, 2, 10156)
    assert server_common.version_tuple("10.10.3") == (10, 10, 3) and server_common.version_tuple("") == ()
    assert (
        server_common.mbid("8F3C2A1E-4B5D-4C6E-9F70-1A2B3C4D5E6F") == "8f3c2a1e-4b5d-4c6e-9f70-1a2b3c4d5e6f"
    )
    assert server_common.mbid("mbid://8f3c") is None
    assert server_common.isrc(["", "gb-aye-21-00001"]) == "GBAYE2100001"
    with pytest.raises(server_common.ReadOnlyViolation):
        server_common.allow("scrobble", subsonic.READ_METHODS)


# --- Subsonic / OpenSubsonic --------------------------------------------------------------------------------------


def test_subsonic_connects_with_an_api_key_and_finds_its_account(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = navidrome(monkeypatch)
    result = subsonic.SubsonicAdapter().test(context("subsonic", secret=API_KEY))
    assert result.ok and result.account_ref == "alice"
    assert result.version == "Navidrome 0.65.0 (a1b2c3d) (Subsonic API 1.16.1, OpenSubsonic)"
    ping = fake.queries("rest/ping.view")[0]
    assert ping["apiKey"] == API_KEY and not {"u", "t", "s", "p"} & set(
        ping
    )  # apiKey never goes with a user name
    assert (ping["f"], ping["v"], ping["c"]) == ("json", "1.13.0", "Sonara")
    assert (
        "apiKey" not in fake.queries("rest/getOpenSubsonicExtensions.view")[0]
    )  # documented as unauthenticated
    first = fake.seen[0]
    assert (
        first.url.host == "192.168.1.20" and first.headers["host"] == "music.lan:4533"
    )  # the checked address


def test_subsonic_capabilities_detect_navidromes_made_up_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    navidrome(monkeypatch)
    report = subsonic.SubsonicAdapter().capabilities(context("subsonic", secret=API_KEY, account_ref="alice"))
    assert report.version == "Navidrome 0.65.0 (a1b2c3d) (Subsonic API 1.16.1, OpenSubsonic)"
    media = report.get("media")
    assert media.level == "needs_setup" and "Report Real Path" in (media.reason or "")
    assert (
        report.get("history").level == "unsupported" and report.get("smart_playlists").level == "unsupported"
    )
    assert report.get("play_counts").level == "partial" and report.get("users").level == "partial"
    assert set(report.areas) == set(AREAS)
    assert API_KEY not in str(report.to_json())


def test_plain_subsonic_uses_salted_tokens_and_reports_less(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = plain_subsonic(monkeypatch)
    ctx = context("subsonic", secret=PASSWORD, kind="password", extra={"username": "carol"})
    adapter = subsonic.SubsonicAdapter()
    result = adapter.test(ctx)
    assert result.ok and result.version == "Subsonic API 1.15.0" and result.account_ref == "carol"
    ping = fake.queries("rest/ping.view")[0]
    assert ping["u"] == "carol" and "p" not in ping and "apiKey" not in ping
    assert ping["t"] == hashlib.md5((PASSWORD + ping["s"]).encode(), usedforsecurity=False).hexdigest()
    assert "rest/getOpenSubsonicExtensions.view" not in fake.paths()  # plain Subsonic has no extensions
    report = adapter.capabilities(ctx)
    assert "last played" in (report.get("play_counts").reason or "")
    assert report.get("media").level == "partial"  # real (absolute) paths: path mappings can translate them
    assert "connected account" in (report.get("users").reason or "")
    assert [u.name for u in adapter.discover_users(ctx)] == ["carol"]


def test_subsonic_falls_back_to_the_encoded_password_when_tokens_are_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def ping(request: httpx.Request) -> dict[str, Any]:
        return subsonic_failed(41, "Token authentication not supported for LDAP users.") if "t" in query(request) \
            else fixture("airsonic", "ping")  # fmt: skip

    fake = plain_subsonic(monkeypatch, ping=ping)
    ctx = context("subsonic", secret=PASSWORD, kind="password", extra={"username": "carol"})
    assert subsonic.SubsonicAdapter().test(ctx).ok
    first, second = fake.queries("rest/ping.view")[:2]
    assert "t" in first and second["p"] == "enc:" + PASSWORD.encode().hex() and "t" not in second


@pytest.mark.parametrize(("answer", "reason"), [
    (subsonic_failed(40, "Wrong username or password"), "unauthorized"),
    (subsonic_failed(44, "Invalid API key"), "unauthorized"),
    (subsonic_failed(30, "Incompatible Subsonic REST protocol version"), "unsupported_version"),
    (httpx.Response(200, text="<html><body>Welcome to nginx!</body></html>"), "wrong_product"),
    (httpx.Response(200, json={"status": "ok"}), "wrong_product"),
    (httpx.Response(401, text="Unauthorized"), "unauthorized"),
])  # fmt: skip
def test_subsonic_invalid_connections_say_why(
    monkeypatch: pytest.MonkeyPatch, answer: Any, reason: str
) -> None:
    FakeServer().route("rest/ping.view", answer).install(monkeypatch)
    with pytest.raises(SourceUnreachable) as caught:
        subsonic.SubsonicAdapter().test(context("subsonic", secret=API_KEY))
    assert caught.value.details["reason"] == reason
    assert API_KEY not in caught.value.message


def test_subsonic_older_than_1_13_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    FakeServer().route(
        "rest/ping.view", {"subsonic-response": {"status": "ok", "version": "1.12.0"}}
    ).install(monkeypatch)
    result = subsonic.SubsonicAdapter().test(context("subsonic", secret=PASSWORD, kind="password",
                                                     extra={"username": "carol"}))  # fmt: skip
    assert not result.ok and "1.13.0" in (result.detail or "")


def test_tls_failures_and_private_networks_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeServer()
    monkeypatch.setattr(outbound, "resolver", fake.resolve)

    def untrusted(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(
            "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: self-signed certificate"
        )

    monkeypatch.setattr(outbound, "transport", httpx.MockTransport(untrusted))
    with pytest.raises(SourceUnreachable) as caught:
        subsonic.SubsonicAdapter().test(context("subsonic", secret=API_KEY, base_url="https://music.lan"))
    assert caught.value.details["reason"] == "tls" and "CA certificate" in caught.value.message

    fake.install(monkeypatch)
    with pytest.raises(SourceUnreachable) as caught:
        subsonic.SubsonicAdapter().test(context("subsonic", secret=API_KEY, allow_private=False))
    assert caught.value.details["reason"] == "network_policy" and not fake.seen  # nothing was sent


def test_subsonic_library_pages_to_the_last_page_and_resumes(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = navidrome(monkeypatch, songs=server_common.PAGE_SIZE + 3)
    adapter = subsonic.SubsonicAdapter()
    ctx = context("subsonic", secret=API_KEY)
    pages = list(adapter.iter_records(ctx, "library", None))
    assert len(pages) == 2 and pages[-1].cursor is None
    assert pages[0].cursor is not None and pages[0].cursor["offset"] == server_common.PAGE_SIZE
    found = records(pages)
    assert len(found) == server_common.PAGE_SIZE + 3 and len({t.source_id for t in found}) == len(found)
    first = found[0]
    assert isinstance(first, rec.TrackRecord) and first.title == "Song 0" and first.artists == ["Aurora Lane"]
    assert (
        first.musicbrainz_recording_id == "8f3c2a1e-4b5d-4c6e-9f70-1a2b3c4d5e6f"
        and first.isrc == "GBAYE2100001"
    )
    assert (
        first.duration_ms == 241_000 and first.genres == ["Ambient", "Electronic"] and first.explicit is False
    )
    assert first.path == "Aurora Lane/Dawn/0000.flac" and first.musicbrainz_artist_ids == [
        "1d2e3f40-5a6b-4c7d-8e9f-a0b1c2d3e4f5"
    ]
    # an interrupted run resumes on the page its cursor names
    fake.seen.clear()
    resumed = list(adapter.iter_records(ctx, "library", pages[0].cursor))
    assert [len(p.records) for p in resumed] == [3] and resumed[0].cursor is None
    assert [q["songOffset"] for q in fake.queries("rest/search3.view")] == [str(server_common.PAGE_SIZE)]


def test_subsonic_playlists_keep_order_duplicates_and_owners(monkeypatch: pytest.MonkeyPatch) -> None:
    navidrome(monkeypatch)
    ctx = context("subsonic", secret=API_KEY, account_ref="alice")
    pages = list(subsonic.SubsonicAdapter().iter_records(ctx, "playlists", None))
    assert len(pages) == 1 and pages[0].cursor is None  # bob's public playlist isn't alice's
    playlist = pages[0].records[0]
    assert isinstance(playlist, rec.PlaylistRecord)
    assert (playlist.source_id, playlist.name, playlist.visibility) == ("pl-9", "Road Trip", "private")
    assert playlist.description == "For the long drive" and playlist.owner_name == "alice"
    assert [(i.position, i.track.source_id) for i in playlist.items] == [
        (0, "tr-1"),
        (1, "tr-2"),
        (2, "tr-1"),
    ]
    assert playlist.updated_at == datetime(2026, 11, 2, 18, 30, tzinfo=UTC)


def test_subsonic_stars_ratings_and_counts_go_to_their_categories(monkeypatch: pytest.MonkeyPatch) -> None:
    navidrome(monkeypatch)
    adapter = subsonic.SubsonicAdapter()
    ctx = context("subsonic", secret=API_KEY, account_ref="alice")
    favorites = records(adapter.iter_records(ctx, "favorites", None))
    assert [(f.kind, f.source_id) for f in favorites] == [("track", "track:tr-1"), ("album", "album:al-1"),
                                                          ("artist", "artist:ar-1")]  # fmt: skip
    assert favorites[0].created_at == datetime(2026, 6, 1, 12, tzinfo=UTC) and favorites[0].track is not None
    assert favorites[1].musicbrainz_id == "aa3c2a1e-4b5d-4c6e-9f70-1a2b3c4d5e6f"
    ratings = records(adapter.iter_records(ctx, "ratings", None))
    assert {(r.value, r.scale_max, r.kind) for r in ratings} == {(4.0, 5.0, "track")}
    counts = records(adapter.iter_records(ctx, "play_counts", None))
    assert counts and all(isinstance(c, rec.AggregateRecord) and c.play_count == 12 for c in counts)
    assert counts[0].last_played_at == datetime(2026, 11, 30, 21, 14, 5, 123000, tzinfo=UTC)
    with pytest.raises(NotSupported):  # the Subsonic API has no plays: none are invented
        list(adapter.iter_records(ctx, "history", None))


def test_subsonic_reads_each_account_with_its_own_key(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = navidrome(monkeypatch)
    adapter = subsonic.SubsonicAdapter()
    ctx = context("subsonic", secret=API_KEY, account_ref="alice", extra={"user:bob": BOB_KEY})
    assert records(adapter.iter_records(ctx, "favorites", None, source_user_id="bob"))
    assert fake.queries("rest/getStarred2.view")[-1]["apiKey"] == BOB_KEY
    failed = records(adapter.iter_records(ctx, "favorites", None, source_user_id="carol"))
    assert len(failed) == 1 and isinstance(failed[0], InvalidRecord) and "carol" in str(failed[0])
    # an administrator's key lists another account's playlists where the server allows it (only theirs are kept)
    assert records(adapter.iter_records(ctx, "playlists", None, source_user_id="carol")) == []
    assert fake.queries("rest/getPlaylists.view")[-1] == {**fake.queries("rest/getPlaylists.view")[-1],
                                                          "username": "carol", "apiKey": API_KEY}  # fmt: skip
    users = adapter.discover_users(ctx)
    access = adapter.user_access(ctx, users, adapter.capabilities(ctx))
    assert access["alice"]["favorites"] == "full" and access["bob"]["favorites"] == "full"


def test_subsonic_never_calls_a_method_that_changes_the_server(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = navidrome(monkeypatch)
    adapter = subsonic.SubsonicAdapter()
    ctx = context("subsonic", secret=API_KEY, account_ref="alice")
    adapter.test(ctx)
    adapter.capabilities(ctx)
    for category in ("users", "library", "playlists", "favorites", "ratings", "play_counts"):
        list(adapter.iter_records(ctx, category, None))
    called = {p.removeprefix("rest/").removesuffix(".view") for p in fake.paths()}
    assert called <= subsonic.READ_METHODS and fake.methods() == {"GET"}
    seen = len(fake.seen)
    with pytest.raises(server_common.ReadOnlyViolation):
        subsonic.call(ctx, "scrobble", [("id", "tr-1")])
    with pytest.raises(server_common.ReadOnlyViolation):
        subsonic.call(ctx, "star", [("id", "tr-1")])
    assert len(fake.seen) == seen


# --- Plex -----------------------------------------------------------------------------------------------------------


def _plex(settings: dict[str, Any] | None = None) -> Any:
    return context(
        "plex", secret=PLEX_TOKEN, kind="token", base_url="http://plex.lan:32400", settings=settings
    )


def test_plex_connects_with_the_documented_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = plex_server(monkeypatch)
    ctx = _plex({"account_id": "1"})
    result = plex.PlexAdapter().test(ctx)
    assert result.ok and result.installation_id == "5e7c3f0b9a1d4c2e8f6a0b1c2d3e4f5a"
    assert result.version == "Plex Media Server 1.42.2.10156-f737b826c" and result.account_ref == "1"
    assert "1 music library" in (result.detail or "")
    for request in fake.seen:
        assert (
            request.headers["X-Plex-Token"] == PLEX_TOKEN
            and request.headers["X-Plex-Pms-Api-Version"] == "1.0.0"
        )
        assert request.headers["X-Plex-Client-Identifier"] == plex.client_identifier(ctx.source)
        assert PLEX_TOKEN not in str(request.url)  # never in the address
    libraries = plex.PlexAdapter().discover_libraries(ctx)
    assert [(lib.source_id, lib.paths, lib.item_count) for lib in libraries] == [
        ("3", ["/data/music", "/mnt/nas/music"], 3)
    ]


def test_plex_refuses_old_servers_other_products_and_expired_sign_ins(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old = {"MediaContainer": {"machineIdentifier": "abc", "version": "1.40.3.8555-fef15d30c"}}
    plex_server(monkeypatch, identity=old)
    result = plex.PlexAdapter().test(_plex())
    assert not result.ok and "1.41.9" in (result.detail or "")
    report = plex.PlexAdapter().capabilities(_plex())
    assert all(s.level == "unsupported" for s in report.categories.values())

    FakeServer().route("identity", httpx.Response(200, text="<html>router login</html>")).install(monkeypatch)
    with pytest.raises(SourceUnreachable) as caught:
        plex.PlexAdapter().test(_plex())
    assert caught.value.details["reason"] == "wrong_product"

    fake = plex_server(monkeypatch)
    fake.route("library/sections/all", httpx.Response(498, text=""))
    with pytest.raises(SourceUnreachable) as caught:
        plex.PlexAdapter().test(_plex())
    assert (
        caught.value.details == {"reason": "unauthorized", "status": 498} and "again" in caught.value.message
    )


def test_plex_tracks_page_with_container_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = plex_server(monkeypatch, tracks=server_common.PAGE_SIZE + 2)
    pages = list(plex.PlexAdapter().iter_records(_plex(), "library", None))
    assert [len(p.records) for p in pages] == [server_common.PAGE_SIZE, 2] and pages[-1].cursor is None
    starts = [
        r.headers["X-Plex-Container-Start"] for r in fake.seen if r.url.path == "/library/sections/3/all"
    ]
    assert starts == ["0", str(server_common.PAGE_SIZE)]
    first = pages[0].records[0]
    assert first.path == "/data/music/Aurora Lane/Dawn/01 - First Light.flac" and first.size_bytes == 31457280
    assert first.duration_ms == 241000 and first.album == "Dawn" and first.artists == ["Aurora Lane"]
    assert first.musicbrainz_recording_id is None  # Plex doesn't document which MusicBrainz id mbid:// is
    assert first.extra["guids"] == ["mbid://8f3c2a1e-4b5d-4c6e-9f70-1a2b3c4d5e6f"]
    assert ("includeGuids", "1") in fake.query_lists("library/sections/3/all")[0]


def test_plex_playlists_keep_duplicates_and_smart_ones_are_snapshots(monkeypatch: pytest.MonkeyPatch) -> None:
    plex_server(monkeypatch)
    adapter, ctx = plex.PlexAdapter(), _plex({"account_id": "1"})
    playlists = records(adapter.iter_records(ctx, "playlists", None))
    assert [p.name for p in playlists] == ["Road Trip"]  # the smart and the video playlists aren't here
    items = playlists[0].items
    assert [(i.position, i.track.source_id, i.track.extra["playlist_item_id"]) for i in items] == [
        (0, "1001", "1"), (1, "1002", "2"), (2, "1001", "3")]  # fmt: skip
    smart = records(adapter.iter_records(ctx, "smart_playlists", None))
    assert len(smart) == 1 and isinstance(smart[0], rec.SmartPlaylistRecord)
    assert (
        smart[0].name == "Top Rated"
        and smart[0].rules is None
        and "only on that server" in (smart[0].rules_text or "")
    )
    assert [i.track.source_id for i in smart[0].items] == ["1001"]


def test_plex_ratings_and_counts_are_the_signed_in_accounts(monkeypatch: pytest.MonkeyPatch) -> None:
    plex_server(monkeypatch)
    adapter, ctx = plex.PlexAdapter(), _plex({"account_id": "1"})
    ratings = records(adapter.iter_records(ctx, "ratings", None, source_user_id="1"))
    assert {(r.value, r.scale_max) for r in ratings} == {(8.0, 10.0)}
    counts = records(adapter.iter_records(ctx, "play_counts", None))
    assert counts[0].play_count == 7 and counts[0].last_played_at == datetime.fromtimestamp(1764400000, UTC)
    other = records(adapter.iter_records(ctx, "ratings", None, source_user_id="2"))
    assert len(other) == 1 and isinstance(other[0], InvalidRecord) and "account 2" in str(other[0])


def test_plex_history_is_read_per_account_and_continues_from_viewed_at(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plays = fixture("plex", "history")["MediaContainer"]["Metadata"] + [
        {"historyKey": "/status/sessions/history/310", "ratingKey": "1003", "librarySectionID": "3", "title": "Theirs",
         "type": "track", "viewedAt": 1764300100, "accountID": 2, "deviceID": 20}]  # fmt: skip
    fake = plex_server(monkeypatch, history=plays)
    adapter = plex.PlexAdapter()
    ctx = _plex({"account_id": "1"})
    pages = list(adapter.iter_records(ctx, "history", None))
    listens = records(pages)
    assert [(lst.source_event_id, lst.track.source_id) for lst in listens] == [
        ("/status/sessions/history/301", "1001"),
        ("/status/sessions/history/302", "1002"),
    ]  # the film isn't music
    assert all(lst.counted is True and lst.played_ms is None and lst.source_user_id == "" for lst in listens)
    assert listens[0].started_at == datetime.fromtimestamp(1764300000, UTC)
    assert pages[-1].checkpoint == {"viewed_at": 1764300600}
    asked = fake.queries("status/sessions/history/all")[-1]
    assert asked["accountID"] == "1" and asked["sort"] == "viewedAt:asc"

    # a mapped account's plays (an administrator's token sees every account's history)
    theirs = records(adapter.iter_records(ctx, "history", None, source_user_id="2"))
    assert [(lst.track.title, lst.source_user_id) for lst in theirs] == [("Theirs", "2")]

    # the next sync asks only for plays from the checkpoint on (viewedAt>=)
    plays.append({"historyKey": "/status/sessions/history/320", "ratingKey": "1001", "librarySectionID": "3",
                  "title": "First Light", "type": "track", "viewedAt": 1764400000, "accountID": 1})  # fmt: skip
    newer = list(adapter.changes_since(ctx, "history", {"viewed_at": 1764300600}))
    assert fake.queries("status/sessions/history/all")[-1]["viewedAt>"] == "1764300600"
    assert [lst.source_event_id for lst in records(newer)] == ["/status/sessions/history/320"]
    assert newer[-1].checkpoint == {"viewed_at": 1764400000}
    with pytest.raises(NotSupported):  # only history can tell what changed: the rest is reconciled in full
        list(adapter.changes_since(ctx, "ratings", {"viewed_at": 1}))

    # without knowing whose plays to read, nothing is guessed
    unknown = records(adapter.iter_records(_plex(), "history", None))
    assert len(unknown) == 1 and isinstance(unknown[0], InvalidRecord)
    assert [u.source_user_id for u in adapter.discover_users(ctx)] == ["1", "2"]


# --- Jellyfin and Emby ------------------------------------------------------------------------------------------------


def _jellyfin(adapter: str = "jellyfin", settings: dict[str, Any] | None = None) -> Any:
    return context(adapter, secret=JELLYFIN_KEY, base_url="http://jellyfin.lan:8096", settings=settings)


def test_jellyfin_connects_with_the_authorization_header_only(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = jellyfin_server(monkeypatch)
    result = jellyfin.JellyfinAdapter().test(_jellyfin())
    assert result.ok and result.version == "Jellyfin 10.10.3"
    assert result.installation_id == "3f2b9c7d1e0a4b5c8d6e7f8091a2b3c4" and "3 account(s)" in (
        result.detail or ""
    )
    for request in fake.seen:
        assert request.headers["Authorization"] == f'MediaBrowser Token="{JELLYFIN_KEY}"'
        assert "X-Emby-Token" not in request.headers and "api_key" not in str(request.url).lower()
    assert [lib.paths for lib in jellyfin.JellyfinAdapter().discover_libraries(_jellyfin())] == [
        ["/media/music", "/media/more-music"]
    ]


def test_jellyfin_refuses_old_versions_and_the_other_product(monkeypatch: pytest.MonkeyPatch) -> None:
    jellyfin_server(monkeypatch, info=dict(fixture("jellyfin", "system_info"), Version="10.8.13"))
    result = jellyfin.JellyfinAdapter().test(_jellyfin())
    assert not result.ok and "10.9" in (result.detail or "")
    jellyfin_server(monkeypatch, info=fixture("emby", "system_info"))
    with pytest.raises(SourceUnreachable) as caught:
        jellyfin.JellyfinAdapter().test(_jellyfin())
    assert caught.value.details["reason"] == "wrong_product" and "Emby" in caught.value.message


def test_jellyfin_reads_every_account_with_one_key(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = jellyfin_server(monkeypatch)
    adapter, ctx = jellyfin.JellyfinAdapter(), _jellyfin()
    users = adapter.discover_users(ctx)
    assert [(u.name, u.is_admin) for u in users] == [
        ("alice", True),
        ("bob", False),
    ]  # the disabled one isn't listed
    report = adapter.capabilities(ctx)
    access = adapter.user_access(ctx, users, report)
    assert access[BOB]["favorites"] == "partial" and access[BOB]["history"] == "unsupported"
    favorites = list(adapter.iter_records(ctx, "favorites", None, source_user_id=BOB))
    asked = fake.queries("Items")[-1]
    assert (
        asked["userId"] == BOB
        and asked["filters"] == "IsFavoriteOrLikes"
        and asked["enableUserData"] == "true"
    )
    found = records(favorites)
    assert [f.track.title for f in found] == ["First Light", "Second Wind"]  # a favorite and a like
    assert all(f.source_user_id == BOB and f.created_at is None for f in found)
    track = found[0].track
    assert (
        track.musicbrainz_recording_id == "8f3c2a1e-4b5d-4c6e-9f70-1a2b3c4d5e6f"
        and track.duration_ms == 241000
    )
    assert track.extra["musicbrainz_track_id"] == "0c3c2a1e-4b5d-4c6e-9f70-1a2b3c4d5e6f"
    assert (
        track.path == "/media/music/Aurora Lane/Dawn/01 - First Light.flac" and track.size_bytes == 31457280
    )
    assert favorites[-1].checkpoint is not None and "saved_since" in favorites[-1].checkpoint
    counts = records(adapter.iter_records(ctx, "play_counts", None, source_user_id=ALICE))
    assert [(c.play_count, c.last_played_at) for c in counts] == [
        (9, datetime(2026, 11, 28, 20, 0, 0, 123456, tzinfo=UTC))
    ]
    with pytest.raises(NotSupported):  # numeric ratings have no documented scale
        list(adapter.iter_records(ctx, "ratings", None, source_user_id=ALICE))
    unmapped = records(adapter.iter_records(ctx, "favorites", None))
    assert len(unmapped) == 1 and isinstance(unmapped[0], InvalidRecord)
    assert records(adapter.iter_records(_jellyfin(settings={"user_id": ALICE}), "favorites", None))


def test_jellyfin_syncs_only_changed_user_data(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = jellyfin_server(monkeypatch)
    adapter, ctx = jellyfin.JellyfinAdapter(), _jellyfin()
    pages = list(adapter.changes_since(ctx, "favorites", {"saved_since": "2026-12-01T00:00:00+00:00"},
                                       source_user_id=ALICE))  # fmt: skip
    asked = fake.queries("Items")[-1]
    assert asked["minDateLastSavedForUser"] == "2026-12-01T00:00:00+00:00" and "filters" not in asked
    assert [f.track.title for f in records(pages)] == [
        "First Light",
        "Second Wind",
    ]  # the un-favorited one is left
    with pytest.raises(NotSupported):  # playlists have no change dates: reconciled in full
        list(adapter.changes_since(ctx, "playlists", {"saved_since": "2026-12-01T00:00:00+00:00"},
                                   source_user_id=ALICE))  # fmt: skip


def test_jellyfin_playlists_keep_order_and_say_whose_they_are(monkeypatch: pytest.MonkeyPatch) -> None:
    jellyfin_server(monkeypatch)
    adapter, ctx = jellyfin.JellyfinAdapter(), _jellyfin()
    found = records(adapter.iter_records(ctx, "playlists", None, source_user_id=BOB))
    by_name = {p.name: p for p in found}
    road = by_name["Road Trip"]
    assert road.visibility == "private" and road.description == "For the long drive"
    assert [(i.position, i.track.extra["playlist_item_id"]) for i in road.items] == [
        (0, "e1"),
        (1, "e2"),
        (2, "e3"),
    ]
    assert road.items[0].track.source_id == road.items[2].track.source_id  # an intentional duplicate
    shared = by_name["Shared Party"]
    assert shared.visibility == "shared" and shared.collaborative is True


def test_jellyfin_capabilities_say_what_isnt_there(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = jellyfin_server(monkeypatch)
    report = jellyfin.JellyfinAdapter().capabilities(_jellyfin())
    assert report.get("history").level == "unsupported" and "Playback Reporting" in (
        report.get("history").reason or ""
    )
    assert report.get("ratings").level == "unsupported" and report.get("media").level == "partial"
    assert any("Playback Reporting" in n for n in report.notes) and set(report.areas) == set(AREAS)
    no_paths = dict(fixture("jellyfin", "track"), Path=None, MediaSources=[])
    fake.route("Items", {"Items": [no_paths], "TotalRecordCount": 1})
    report = jellyfin.JellyfinAdapter().capabilities(_jellyfin())
    assert report.get("media").level == "needs_setup"


def test_emby_uses_its_own_header_and_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = jellyfin_server(monkeypatch, prefix="emby", info=fixture("emby", "system_info"))
    adapter, ctx = jellyfin.EmbyAdapter(), _jellyfin("emby")
    result = adapter.test(ctx)
    assert result.ok and result.version == "Emby 4.8.10.0"
    assert all(r.url.path.startswith("/emby/") for r in fake.seen)
    for request in fake.seen:
        assert request.headers["X-Emby-Token"] == JELLYFIN_KEY and "Authorization" not in request.headers
    assert records(adapter.iter_records(ctx, "favorites", None, source_user_id=BOB))
    assert fake.paths()[-1] == f"emby/Users/{BOB}/Items" and "userId" not in fake.queries()[-1]
    with pytest.raises(NotSupported):  # no change detection on Emby
        list(adapter.changes_since(ctx, "favorites", {"saved_since": "2026-12-01T00:00:00+00:00"},
                                   source_user_id=BOB))  # fmt: skip
    report = adapter.capabilities(ctx)
    assert any("best effort" in n for n in report.notes) and report.get("favorites").incremental is False
    jellyfin_server(monkeypatch, prefix="emby", info=fixture("jellyfin", "system_info"))
    with pytest.raises(SourceUnreachable):  # a Jellyfin server is added as Jellyfin
        adapter.test(ctx)


# --- Lidarr -----------------------------------------------------------------------------------------------------------


def _lidarr() -> Any:
    return context("lidarr", secret=LIDARR_KEY, base_url="http://lidarr.lan:8686")


def test_lidarr_connects_with_its_key_header(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = lidarr_server(monkeypatch)
    result = lidarr.LidarrAdapter().test(_lidarr())
    assert (
        result.ok
        and result.version == "Lidarr 3.1.6.5079"
        and "2 artist(s), 1 monitored" in (result.detail or "")
    )
    assert all(r.headers["X-Api-Key"] == LIDARR_KEY and "apikey" not in str(r.url).lower() for r in fake.seen)
    lidarr_server(monkeypatch, status=dict(fixture("lidarr", "system_status"), appName="Sonarr"))
    with pytest.raises(SourceUnreachable) as caught:
        lidarr.LidarrAdapter().test(_lidarr())
    assert caught.value.details["reason"] == "wrong_product"


def test_lidarr_monitoring_profiles_and_defaults_without_credential_endpoints(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = lidarr_server(monkeypatch)
    adapter, ctx = lidarr.LidarrAdapter(), _lidarr()
    pages = list(adapter.iter_records(ctx, "monitoring", None))
    found = records(pages)
    assert [(m.kind, m.source_id, m.monitored) for m in found] == [
        ("artist", "artist:1", True), ("artist", "artist:2", False),
        ("release", "album:11", True), ("release", "album:21", True)]  # unmonitored albums aren't monitoring  # fmt: skip
    aurora = found[0]
    assert (
        aurora.musicbrainz_id == "1d2e3f40-5a6b-4c7d-8e9f-a0b1c2d3e4f5"
        and aurora.profile_source_id == "quality:2"
    )
    assert aurora.options == {"monitor_new_items": "all", "quality_profile_source_id": "quality:2",
                              "metadata_profile_source_id": "metadata:1", "root_folder_source_id": "rootfolder:1",
                              "tags": ["favourites", "flac-only"], "added_at": "2025-01-01T10:00:00+00:00",
                              "artist_type": "Person", "status": "continuing"}  # fmt: skip
    assert "/music" not in str(
        aurora.options
    )  # folder paths are libraries (path mappings), not monitoring options
    dawn = found[2]
    assert (
        dawn.musicbrainz_id == "aa3c2a1e-4b5d-4c6e-9f70-1a2b3c4d5e6f"
        and dawn.options["artist_source_id"] == "artist:1"
    )
    assert pages[-1].checkpoint is not None and "since" in pages[-1].checkpoint

    profiles = records(adapter.iter_records(ctx, "quality_profiles", None))
    lossless = next(p for p in profiles if p.name == "Lossless")
    assert lossless.upgrade_allowed is True and lossless.raw["items"][0] == {"name": "FLAC", "quality_id": 6,
                                                                              "allowed": True}  # fmt: skip
    suggestions = records(adapter.iter_records(ctx, "collections", None))
    standard = next(s for s in suggestions if s.source_id == "metadata:1")
    assert standard.monitored is False and standard.options["primary_album_types"] == ["Album", "EP"]
    defaults = next(s for s in suggestions if s.source_id.startswith("rootfolder-defaults:"))
    assert defaults.options["monitor"] == "all" and defaults.options["tags"] == ["flac-only"]
    assert [lib.paths for lib in adapter.discover_libraries(ctx)] == [["/music"]]

    called = {p.removeprefix("api/v1/") for p in fake.paths()}
    assert called <= set(lidarr.READ_PATHS) and fake.methods() == {"GET"}
    assert not {"downloadclient", "indexer", "importlist", "notification", "config/host"} & called
    assert "never-read" not in str(found + profiles + suggestions)


def test_lidarr_sync_reads_albums_of_changed_artists_only(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = lidarr_server(monkeypatch)
    pages = list(
        lidarr.LidarrAdapter().changes_since(_lidarr(), "monitoring", {"since": "2026-12-01T00:00:00+00:00"})
    )
    assert fake.queries("api/v1/history/since")[-1]["date"] == "2026-12-01T00:00:00+00:00"
    assert [q["artistId"] for q in fake.queries("api/v1/album")] == ["2"]  # only the artist with new history
    kinds = [m.kind for m in records(pages)]
    assert kinds.count("artist") == 2 and kinds.count("release") == 1
    with pytest.raises(NotSupported):
        list(lidarr.LidarrAdapter().changes_since(_lidarr(), "quality_profiles", {"since": "2026-12-01"}))


# --- redaction --------------------------------------------------------------------------------------------------------


def test_no_secret_reaches_logs_errors_or_reports(monkeypatch: pytest.MonkeyPatch) -> None:
    secrets = [API_KEY, PASSWORD, PLEX_TOKEN, JELLYFIN_KEY, LIDARR_KEY]
    with captured_logs() as logs:
        fake = navidrome(monkeypatch)
        ctx = context("subsonic", secret=API_KEY, account_ref="alice")
        subsonic.SubsonicAdapter().test(ctx)
        report = subsonic.SubsonicAdapter().capabilities(ctx)
        plain = plain_subsonic(monkeypatch)
        subsonic.SubsonicAdapter().test(context("subsonic", secret=PASSWORD, kind="password",
                                                extra={"username": "carol"}))  # fmt: skip
        token = plain.queries("rest/ping.view")[0]
        plex_server(monkeypatch)
        plex.PlexAdapter().test(_plex())
        jellyfin_server(monkeypatch)
        jellyfin.JellyfinAdapter().test(_jellyfin())
        lidarr_server(monkeypatch)
        lidarr.LidarrAdapter().test(_lidarr())
        errors = []
        for answer in (httpx.Response(401, text=f"bad key {API_KEY}"), httpx.Response(500, text=API_KEY)):
            FakeServer().route("rest/ping.view", answer).install(monkeypatch)
            with pytest.raises(SourceUnreachable) as caught:
                subsonic.SubsonicAdapter().test(ctx)
            errors.append(f"{caught.value.message} {caught.value.details}")
    assert API_KEY in fake.everything()  # it was sent (to the server only)
    text = logs.text() + "\n".join(errors) + str(report.to_json())
    assert logs.lines  # httpx logged the requests (redacted)
    for value in [*secrets, token["t"], token["s"]]:
        assert value not in text, value
