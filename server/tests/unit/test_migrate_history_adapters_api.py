"""The ListenBrainz and Last.fm migration adapters without a database (builder MH): records built from recorded
answers, paging that loses nothing at page boundaries and resumes on the same page, ``min_ts``/``from`` incremental
syncs, rate limits and back-off, the identifying User-Agent, the token that never leaks, the ListenBrainz export
ZIP, Last.fm's error 33 (the key's owner needs Last.fm Pro) and a missing key. No real requests: ``core/outbound``'s
resolver and transport are replaced."""

from __future__ import annotations

import json
import socket
import uuid
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from sonara.core import outbound
from sonara.core.redis import get_redis
from sonara.providers.metadata import lastfm as lastfm_api
from sonara.services.migrate import records as rec
from sonara.services.migrate.adapters import history_common as hc
from sonara.services.migrate.adapters import lastfm, listenbrainz
from sonara.services.migrate.adapters.base import AdapterContext, Page
from sonara.services.migrate.base import NotSupported, SourceUnreachable
from sonara.services.migrate.credentials import ResolvedCredential
from sonara.services.migrate.engine import WaitFor
from sonara.services.migrate.http import PUBLIC_ONLY, MigrationHttp
from sonara.services.settings import MigrationSettings

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "migrate"
TOKEN = "lb-token-0123456789abcdef"
KEY = "f" * 32


def fixture(*parts: str) -> Any:
    return json.loads((FIXTURES.joinpath(*parts)).read_text(encoding="utf-8"))


def context(*, account_ref: str | None = "alice", token: str | None = None, uploads: list[Path] | None = None,
            kinds: list[str] | None = None, secrets: tuple[str, ...] = ()) -> AdapterContext:  # fmt: skip
    source = SimpleNamespace(id=uuid.uuid4(), scope="personal", account_ref=account_ref, settings={}, base_url=None,
                             upload_ids=[], detected_version=None, capabilities=None)  # fmt: skip
    credential = ResolvedCredential(kind="token", secret=token) if token else None
    client = MigrationHttp(PUBLIC_ONLY, secrets=(*(credential.values() if credential else ()), *secrets))
    return AdapterContext(db=None, source=source, settings=MigrationSettings(), credential=credential,  # type: ignore[arg-type]
                          http=client, uploads=list(uploads or []), upload_kinds=list(kinds or []))  # fmt: skip


def records_of(pages: Iterator[Page]) -> tuple[list[Page], list[Any]]:
    collected = list(pages)
    return collected, [r for p in collected for r in p.records]


Handler = Callable[[httpx.Request], httpx.Response]


class FakeNet:
    """``core/outbound`` stand-in: every host resolves to one public address; ``handler`` answers."""

    def __init__(self, handler: Handler) -> None:
        self.handler = handler
        self.requests: list[httpx.Request] = []

    def resolve(self, host: str, port: int, **_: Any) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.handler(request)


@pytest.fixture
def net(monkeypatch: pytest.MonkeyPatch) -> Callable[[Handler], FakeNet]:
    def install(handler: Handler) -> FakeNet:
        fake = FakeNet(handler)
        monkeypatch.setattr(outbound, "resolver", fake.resolve)
        monkeypatch.setattr(outbound, "transport", httpx.MockTransport(fake.handle))
        return fake

    return install


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    slept: list[float] = []
    monkeypatch.setattr(listenbrainz, "sleep", slept.append)
    monkeypatch.setattr(lastfm, "sleep", slept.append)
    return slept


@pytest.fixture(autouse=True)
def lastfm_state(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(lastfm_api, "MIN_INTERVAL_MS", 0)
    get_redis().delete("lastfm:pro_required")
    yield
    get_redis().delete("lastfm:pro_required")


# --- ListenBrainz: a fake API with ListenBrainz's documented semantics ----------------------------------------------


def make_listen(ts: int, n: int, *, title: str | None = None) -> dict[str, Any]:
    return {"listened_at": ts, "recording_msid": str(uuid.UUID(int=n + 1)), "user_name": "alice",
            "track_metadata": {"artist_name": f"Artist {n % 7}", "track_name": title or f"Song {n}",
                               "additional_info": {"duration_ms": 200_000 + n}}}  # fmt: skip


class FakeListenBrainz:
    """``max_ts``/``min_ts`` exclusive, newest first, ``count`` at most 1,000; ``min_ts`` gives the listens just
    after it (as ListenBrainz does), sorted newest first."""

    def __init__(self, listens: list[dict[str, Any]], *, user: str = "alice") -> None:
        self.listens = sorted(listens, key=lambda item: item["listened_at"], reverse=True)
        self.user = user
        self.queue: list[httpx.Response] = []  # answered first (rate limits, errors)
        self.headers: dict[str, str] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["host"] == "api.listenbrainz.org"
        if self.queue:
            return self.queue.pop(0)
        path, params = request.url.path, dict(request.url.params)
        if path == "/1/validate-token":
            valid = request.headers.get("authorization") == f"Token {TOKEN}"
            return httpx.Response(200, json={"code": 200, "valid": valid, "user_name": self.user if valid else None,
                                             "message": "Token valid." if valid else "Token invalid."})  # fmt: skip
        if path.startswith("/1/user/") and not path.startswith(f"/1/user/{self.user}/"):
            return httpx.Response(404, json={"code": 404, "error": "Cannot find user"})
        if path == f"/1/user/{self.user}/listen-count":
            return httpx.Response(200, json={"payload": {"count": len(self.listens)}}, headers=self.headers)
        if path == f"/1/user/{self.user}/listens":
            count = min(int(params.get("count", 25)), 1000)
            if "min_ts" in params:
                after = [x for x in reversed(self.listens) if x["listened_at"] > int(params["min_ts"])][
                    :count
                ]
                page = sorted(after, key=lambda item: item["listened_at"], reverse=True)
            else:
                max_ts = int(params.get("max_ts", 2**40))
                page = [x for x in self.listens if x["listened_at"] < max_ts][:count]
            return httpx.Response(200, json={"payload": {"count": len(page), "user_id": self.user, "listens": page}},
                                  headers=self.headers)  # fmt: skip
        if path == f"/1/feedback/user/{self.user}/get-feedback":
            data = fixture("listenbrainz", "feedback.json")
            if params.get("score") == "-1":
                data = {"count": 0, "offset": 0, "total_count": 3, "feedback": []}
            elif params.get("count") == "1":
                data = {**data, "feedback": data["feedback"][:1]}
            return httpx.Response(200, json=data)
        if path == f"/1/user/{self.user}/playlists":
            return httpx.Response(200, json=fixture("listenbrainz", "playlists.json"))
        if path == "/1/playlist/2a2a2a2a-0000-4000-8000-000000000001":
            return httpx.Response(200, json=fixture("listenbrainz", "playlist.jspf"))
        return httpx.Response(404, json={"code": 404, "error": "Not found"})


def test_a_listen_becomes_an_exact_record_without_personal_data() -> None:
    record = listenbrainz.listen(fixture("listenbrainz", "listen.json"))
    assert isinstance(record, rec.ListenRecord)
    assert record.source_event_id == "1710000000:5a0c6b9f-1b2c-4d3e-8f90-0123456789ab"
    assert record.started_at.timestamp() == 1710000000 and record.started_at.utcoffset().total_seconds() == 0  # type: ignore[union-attr]
    assert record.time_precision == "second"
    assert record.played_ms is None  # a listen never says how long it played
    assert record.counted is True and record.skipped is None
    assert record.duration_ms == 320357 and record.track.duration_ms == 320357
    assert record.device_label == "Strawberry"
    track = record.track
    assert track.source_id == "mbid:9f6f8c5e-3d5b-4c8b-9a7e-1f2e3d4c5b6a"
    assert track.title == "One More Time" and track.artists == ["Daft Punk"] and track.album == "Discovery"
    assert (
        track.isrc == "GBDUW0000053"
        and track.musicbrainz_release_id == "48140466-cff6-3222-bd55-63c27e43190d"
    )
    assert track.musicbrainz_artist_ids == ["056e4f3e-d505-4dad-8ec1-d04f521cbb56"]
    assert track.provider_ids == {"spotify": "0DiWol3AO6WpXZgp0goxAV"}
    assert "alice" not in repr(record)  # the user name is never kept


def test_listens_without_an_msid_title_or_time() -> None:
    bare = {
        "listened_at": 1600000000,
        "track_metadata": {"artist_name": "Air", "track_name": "Playground Love"},
    }
    record = listenbrainz.listen(bare)
    assert isinstance(record, rec.ListenRecord)
    assert record.source_event_id == f"1600000000:{hc.stable_id('Air', 'Playground Love')}"
    assert record.duration_ms is None and record.device_label is None
    assert record.track.source_id.startswith("name:")
    untitled = listenbrainz.listen({"listened_at": 1600000000, "track_metadata": {"artist_name": "Air"}})
    assert isinstance(untitled, hc.SkippedItem) and untitled.reason == "no_metadata"
    timeless = listenbrainz.listen({"track_metadata": {"artist_name": "Air", "track_name": "X"}})
    assert isinstance(timeless, hc.SkippedItem) and timeless.reason == "no_time"
    assert isinstance(listenbrainz.listen("not a listen"), Exception)
    # ISO times (as some exports write them) give the same id as epoch seconds
    iso = listenbrainz.listen({**bare, "listened_at": "2020-09-13T12:26:40+00:00"})
    assert isinstance(iso, rec.ListenRecord) and iso.source_event_id == record.source_event_id


def test_backfill_loses_no_listen_at_page_boundaries_and_resumes_on_the_same_page(net: Any) -> None:
    base = 1_700_000_000
    # three listens per second: every full page ends inside a second
    listens = [make_listen(base - n // 3, n) for n in range(2500)]
    fake = FakeListenBrainz(listens)
    fake_net = net(fake)
    adapter = listenbrainz.ADAPTERS[0]
    ctx = context()
    pages, records = records_of(adapter.iter_records(ctx, "history", None))
    assert pages[0].records == [] and pages[0].cursor is not None and pages[0].total == 2500
    ids = [r.source_event_id for r in records]
    assert len(ids) == len(set(ids)) == 2500  # nothing lost, nothing twice
    assert {r.source_event_id for r in records} == {
        f"{x['listened_at']}:{x['recording_msid']}" for x in listens
    }
    assert pages[-1].cursor is None
    assert all(p.checkpoint == {"min_ts": base} for p in pages[1:])
    for request in fake_net.requests:
        assert request.headers["user-agent"].startswith("Sonara/") and "github.com/Open-Sonara" in request.headers[
            "user-agent"]  # fmt: skip
        assert "authorization" not in request.headers
    listen_requests = [r for r in fake_net.requests if r.url.path.endswith("/listens")]
    assert all(r.url.params["count"] == "1000" and "max_ts" in r.url.params for r in listen_requests)

    # the engine resumes inside a page by asking again with the cursor that started it
    second = pages[2]
    again = next(iter(adapter.iter_records(ctx, "history", pages[1].cursor)))
    assert [r.source_event_id for r in again.records] == [r.source_event_id for r in second.records]
    assert again.cursor == second.cursor


def test_a_whole_page_inside_one_second_still_moves_on(net: Any) -> None:
    listens = [make_listen(1_700_000_000, n) for n in range(1200)] + [make_listen(1_699_999_000, 5000)]
    net(FakeListenBrainz(listens))
    _pages, records = records_of(listenbrainz.ADAPTERS[0].iter_records(context(), "history", None))
    assert (
        1000 <= len(records) <= 1201
    )  # > 1,000 listens in one second can't all be paged; never an endless loop
    assert any(r.started_at.timestamp() == 1_699_999_000 for r in records)


def test_an_unknown_user_says_so(net: Any) -> None:
    net(FakeListenBrainz([], user="someone-else"))
    with pytest.raises(NotSupported, match="no user named alice"):
        list(listenbrainz.ADAPTERS[0].iter_records(context(), "history", None))
    result = listenbrainz.ADAPTERS[0].test(context())
    assert result.ok is False and "no user named alice" in (result.detail or "")


def test_incremental_sync_asks_with_min_ts_once_when_everything_new_fits(net: Any) -> None:
    base = 1_700_000_000
    listens = [make_listen(base - n * 10, n) for n in range(50)]
    fake_net = net(FakeListenBrainz(listens))
    checkpoint = {"min_ts": base - 50}  # five listens are newer
    pages, records = records_of(listenbrainz.ADAPTERS[0].changes_since(context(), "history", checkpoint))
    assert len(fake_net.requests) == 1 and fake_net.requests[0].url.params["min_ts"] == str(base - 50)
    assert sorted(int(r.started_at.timestamp()) for r in records) == [
        base - 40,
        base - 30,
        base - 20,
        base - 10,
        base,
    ]
    assert pages[-1].checkpoint == {"min_ts": base}
    # nothing new: the checkpoint stays
    pages, records = records_of(
        listenbrainz.ADAPTERS[0].changes_since(context(), "history", {"min_ts": base})
    )
    assert records == [] and pages[-1].checkpoint == {"min_ts": base}


def test_incremental_sync_with_more_than_a_page_pages_back_to_the_checkpoint(net: Any) -> None:
    base = 1_700_000_000
    listens = [make_listen(base - n, n) for n in range(2000)]
    net(FakeListenBrainz(listens))
    min_ts = base - 1500  # 1,500 newer listens: the min_ts answer is full, so it pages back with max_ts
    pages, records = records_of(
        listenbrainz.ADAPTERS[0].changes_since(context(), "history", {"min_ts": min_ts})
    )
    stamps = [int(r.started_at.timestamp()) for r in records]
    assert len(stamps) == len(set(stamps)) == 1500 and min(stamps) == min_ts + 1 and max(stamps) == base
    assert pages[-1].checkpoint == {"min_ts": base}


def test_429_backs_off_as_asked_then_parks_the_job(net: Any, sleeps: list[float]) -> None:
    fake = FakeListenBrainz([make_listen(1_700_000_000, 1)])
    fake.queue = [httpx.Response(429, headers={"X-RateLimit-Reset-In": "2"}),
                  httpx.Response(429, headers={"X-RateLimit-Reset-In": "3"})]  # fmt: skip
    net(fake)
    _pages, records = records_of(listenbrainz.ADAPTERS[0].iter_records(context(), "history", None))
    assert len(records) == 1 and sleeps == [2.0, 3.0]

    sleeps.clear()
    fake.queue = [httpx.Response(429, headers={"X-RateLimit-Reset-In": "40"}) for _ in range(4)]
    with pytest.raises(WaitFor) as caught:
        list(listenbrainz.ADAPTERS[0].iter_records(context(), "history", None))
    assert caught.value.reason == "source" and caught.value.retry_at is not None
    assert sum(sleeps) <= listenbrainz.MAX_WAIT_S


def test_remaining_zero_waits_for_the_reset_before_the_next_request(net: Any, sleeps: list[float]) -> None:
    fake = FakeListenBrainz([make_listen(1_700_000_000 - n, n) for n in range(3)])
    fake.headers = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset-In": "5", "X-RateLimit-Limit": "30"}
    net(fake)
    _pages, records = records_of(listenbrainz.ADAPTERS[0].iter_records(context(), "history", None))
    assert len(records) == 3
    assert sleeps and all(4.0 <= s <= 5.0 for s in sleeps)  # before each request after one that said 0 remain


def test_the_token_is_sent_checked_and_never_shown(net: Any) -> None:
    fake = FakeListenBrainz([make_listen(1_700_000_000, 1)])
    fake_net = net(fake)
    adapter = listenbrainz.ADAPTERS[0]
    result = adapter.test(context(account_ref=None, token=TOKEN))
    assert result.ok is True and result.account_ref == "alice"
    assert fake_net.requests[0].headers["authorization"] == f"Token {TOKEN}"
    mismatch = adapter.test(context(account_ref="bob", token=TOKEN))
    assert mismatch.ok is False and "belongs to alice" in (mismatch.detail or "")
    bad = adapter.test(context(token="wrong-token-value-123"))
    assert bad.ok is False and "wrong-token-value-123" not in (bad.detail or "")

    fake.queue = [httpx.Response(401, json={"code": 401, "error": f"Invalid token {TOKEN}"})]
    with pytest.raises(SourceUnreachable) as caught:
        list(adapter.iter_records(context(token=TOKEN), "history", None))
    assert TOKEN not in caught.value.message and TOKEN not in json.dumps(caught.value.details)


def test_api_favorites_playlists_and_their_capabilities(net: Any) -> None:
    net(FakeListenBrainz([]))
    adapter = listenbrainz.ADAPTERS[0]
    _pages, favorites = records_of(adapter.iter_records(context(), "favorites", None))
    assert [f.source_id for f in favorites] == ["mbid:9f6f8c5e-3d5b-4c8b-9a7e-1f2e3d4c5b6a",
                                                "msid:77777777-1b2c-4d3e-8f90-0123456789ab"]  # fmt: skip
    assert (
        favorites[0].created_at.timestamp() == 1700000000 and favorites[1].track.title == "La femme d'argent"
    )
    estimate = adapter.estimate(context(), "favorites", {})
    assert estimate.records == 2 and estimate.details["hated"] == 3
    assert any("3 hated recordings left out" in w for w in estimate.warnings)

    _pages, playlists = records_of(adapter.iter_records(context(token=TOKEN), "playlists", None))
    (playlist,) = playlists
    assert (
        playlist.source_id == "playlist:2a2a2a2a-0000-4000-8000-000000000001"
        and playlist.name == "Late night"
    )
    assert playlist.visibility == "private" and playlist.description == "For quiet evenings"
    assert [i.position for i in playlist.items] == [0, 1]  # the entry with nothing to identify it is left out
    assert playlist.items[0].track.musicbrainz_recording_id == "9f6f8c5e-3d5b-4c8b-9a7e-1f2e3d4c5b6a"
    assert playlist.items[0].track.musicbrainz_artist_ids == ["056e4f3e-d505-4dad-8ec1-d04f521cbb56"]
    assert playlist.items[0].added_at is not None and playlist.updated_at is not None

    public = adapter.capabilities(context())
    assert public.categories["playlists"].reason == listenbrainz.PLAYLISTS_PUBLIC
    assert (
        adapter.capabilities(context(token=TOKEN)).categories["playlists"].reason
        == listenbrainz.PLAYLISTS_ALL
    )
    nothing = adapter.capabilities(context(account_ref=None))
    assert {s.level for s in nothing.categories.values()} == {"needs_setup"}
    assert adapter.estimate(context(), "history", {}).records == 0


def _export(tmp_path: Path) -> Path:
    path = tmp_path / "listenbrainz_alice.zip"
    good = make_listen(1_550_000_000, 1)
    no_msid = {
        "listened_at": 1_552_000_000,
        "track_metadata": {"artist_name": "Air", "track_name": "Sexy Boy"},
    }
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("user.json", json.dumps({"user_id": 1, "user_name": "alice"}))
        archive.writestr(
            "listens/2019/3.jsonl", "\n".join([json.dumps(good), "{not json", "", json.dumps(no_msid)])
        )
        archive.writestr("listens/2019/4.jsonl", json.dumps(make_listen(1_555_000_000, 2)) + "\n")
        archive.writestr("feedback.jsonl", "\n".join([
            json.dumps({"recording_mbid": "9f6f8c5e-3d5b-4c8b-9a7e-1f2e3d4c5b6a", "score": 1, "created": 1_560_000_000}),
            json.dumps({"recording_mbid": "11111111-3d5b-4c8b-9a7e-1f2e3d4c5b6a", "score": -1, "created": 1_560_000_001}),
            json.dumps({"recording_msid": "22222222-3d5b-4c8b-9a7e-1f2e3d4c5b6a", "score": 1}),
        ]))  # fmt: skip
        archive.writestr("pinned_recording.jsonl", json.dumps({"recording_msid": "x", "blurb_content": "hi"}))
    return path


def test_the_export_zip_gives_listens_and_loves_and_says_what_it_lacks(tmp_path: Path) -> None:
    adapter = listenbrainz.ADAPTERS[0]
    ctx = context(account_ref=None, uploads=[_export(tmp_path)], kinds=["zip"])
    pages, records = records_of(adapter.iter_records(ctx, "history", None))
    listens = [r for r in records if isinstance(r, rec.ListenRecord)]
    failures = [r for r in records if isinstance(r, BaseException)]
    assert len(listens) == 3 and len(failures) == 1 and "Line 2" in str(failures[0])
    # the same listen read from the API and from the export has the same id
    api_record = listenbrainz.listen(make_listen(1_550_000_000, 1))
    assert api_record.source_event_id in {r.source_event_id for r in listens}
    assert pages[-1].checkpoint == {"min_ts": 1_555_000_000}

    _pages, loves = records_of(adapter.iter_records(ctx, "favorites", None))
    favorites = [r for r in loves if isinstance(r, rec.FavoriteRecord)]
    assert len(loves) == 2  # the hated one is left out
    assert favorites[0].source_id == "mbid:9f6f8c5e-3d5b-4c8b-9a7e-1f2e3d4c5b6a"
    assert favorites[0].created_at.timestamp() == 1_560_000_000  # type: ignore[union-attr]
    assert isinstance(loves[1], Exception)  # an msid without metadata can't be identified: an item failure

    history = adapter.estimate(ctx, "history", {})
    assert history.records == 4 and history.details["from"] == "export"  # lines, the malformed one included
    loved = adapter.estimate(ctx, "favorites", {})
    assert (
        loved.records == 2
        and loved.details["hated"] == 1
        and loved.warnings == ["1 hated recording left out."]
    )

    report = adapter.capabilities(ctx)
    assert report.categories["history"].level == "full" and report.categories["history"].incremental is False
    assert report.categories["favorites"].level == "partial"
    assert report.categories["playlists"].reason == listenbrainz.EXPORT_NO_PLAYLISTS
    result = adapter.test(ctx)
    assert result.ok is True and result.account_ref == "alice"
    # with a user name too, later syncs ask the API for what's newer than the export
    assert adapter.capabilities(context(uploads=ctx.uploads, kinds=["zip"])).categories["history"].incremental


def test_an_uploaded_jspf_file_is_a_playlist(tmp_path: Path) -> None:
    path = tmp_path / "late-night.jspf"
    path.write_text(
        (FIXTURES / "listenbrainz" / "playlist.jspf").read_text(encoding="utf-8"), encoding="utf-8"
    )
    ctx = context(account_ref=None, uploads=[path], kinds=["jspf"])
    _pages, records = records_of(listenbrainz.ADAPTERS[0].iter_records(ctx, "playlists", None))
    assert len(records) == 1 and isinstance(records[0], rec.PlaylistRecord) and len(records[0].items) == 2


# --- Last.fm --------------------------------------------------------------------------------------------------------


class FakeLastfm:
    def __init__(self, scrobbles: int = 0) -> None:
        self.scrobbles: list[dict[str, Any]] = [
            {"artist": {"mbid": "", "#text": f"Band {n % 5}"}, "album": {"mbid": "", "#text": "LP"}, "mbid": "",
             "name": f"Track {n}", "date": {"uts": str(1_700_000_000 - n * 60)}}
            for n in range(scrobbles)
        ]  # fmt: skip
        self.error: int | None = None
        self.status = 200

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["host"] == "ws.audioscrobbler.com"
        params = dict(request.url.params)
        assert params["api_key"] == KEY and params["format"] == "json"
        if self.error is not None:
            return httpx.Response(self.status if self.status != 200 else 403,
                                  json={"error": self.error, "message": "nope"})  # fmt: skip
        if self.status != 200:
            return httpx.Response(self.status, text="busy")
        method = params["method"]
        if method == "user.getinfo":
            return httpx.Response(200, json={"user": {"name": "Bob", "playcount": str(len(self.scrobbles))}})
        if method == "user.getlovedtracks":
            return httpx.Response(200, json=fixture("lastfm", "lovedtracks.json"))
        assert method == "user.getrecenttracks"
        limit, page = int(params.get("limit", 50)), int(params.get("page", 1))
        start, end = int(params.get("from", 0)), int(params.get("to", 2**40))
        window = [s for s in self.scrobbles if start <= int(s["date"]["uts"]) <= end]
        chunk = window[(page - 1) * limit : page * limit]
        if page == 1 and "to" in params:
            chunk = [{"artist": {"#text": "Live"}, "name": "Now", "@attr": {"nowplaying": "true"}}, *chunk]
        pages = max(1, -(-len(window) // limit))
        return httpx.Response(200, json={"recenttracks": {"track": chunk, "@attr": {
            "user": "bob", "page": str(page), "perPage": str(limit), "totalPages": str(pages),
            "total": str(len(window))}}})  # fmt: skip


@pytest.fixture
def lastfm_key(monkeypatch: pytest.MonkeyPatch) -> Callable[[str | None], None]:
    def set_key(value: str | None) -> None:
        monkeypatch.setattr(lastfm, "_key", lambda: value)

    set_key(KEY)
    return set_key


def test_a_recorded_recent_tracks_page(lastfm_key: Any) -> None:
    data = fixture("lastfm", "recenttracks.json")["recenttracks"]["track"]
    playing, angel, roads = (lastfm.scrobble(item) for item in data)
    assert isinstance(playing, hc.SkippedItem) and playing.reason == "now_playing"
    assert isinstance(angel, rec.ListenRecord) and angel.started_at.timestamp() == 1710000300
    assert angel.source_event_id == f"1710000300:{hc.stable_id('Massive Attack', 'Angel')}"
    assert angel.track.source_id == "mbid:6b9a509f-6907-4a6e-9345-2f12da09ba4b"
    assert angel.track.musicbrainz_artist_ids == ["10adbe5e-a2c0-4bf3-8249-2b4cbf6e6ca8"]
    assert angel.track.album == "Mezzanine" and angel.played_ms is None and angel.counted is True
    assert isinstance(roads, rec.ListenRecord) and roads.track.source_id.startswith("name:")


def test_recent_tracks_page_with_a_fixed_window_and_skip_now_playing(net: Any, lastfm_key: Any) -> None:
    fake_net = net(FakeLastfm(scrobbles=450))
    adapter = lastfm.ADAPTERS[0]
    ctx = context(account_ref="bob")
    pages, records = records_of(adapter.iter_records(ctx, "history", None))
    assert pages[0].records == [] and pages[0].cursor is not None and "to" in pages[0].cursor
    listens = [r for r in records if isinstance(r, rec.ListenRecord)]
    skipped = [r for r in records if isinstance(r, hc.SkippedItem)]
    assert len(listens) == 450 and len({r.source_event_id for r in listens}) == 450
    assert [s.reason for s in skipped] == ["now_playing"]
    assert pages[-1].cursor is None and pages[-1].checkpoint == {"from": 1_700_000_001}
    recent = [r for r in fake_net.requests if r.url.params["method"] == "user.getrecenttracks"]
    assert len(recent) == 3 and {r.url.params["to"] for r in recent} == {str(pages[0].cursor["to"])}
    assert all(r.url.params["limit"] == "200" for r in recent)
    assert all("github.com/Open-Sonara" in r.headers["user-agent"] for r in fake_net.requests)
    # resuming the second page asks for the same page
    again = next(iter(adapter.iter_records(ctx, "history", pages[1].cursor)))
    assert [r.source_event_id for r in again.records] == [r.source_event_id for r in pages[2].records]


def test_recent_tracks_incremental_from(net: Any, lastfm_key: Any) -> None:
    fake_net = net(FakeLastfm(scrobbles=10))
    adapter = lastfm.ADAPTERS[0]
    start = 1_700_000_000 - 3 * 60  # four scrobbles at or after it
    pages, records = records_of(adapter.changes_since(context(account_ref="bob"), "history", {"from": start}))
    listens = [r for r in records if isinstance(r, rec.ListenRecord)]
    assert len(listens) == 4 and fake_net.requests[0].url.params["from"] == str(start)
    assert pages[-1].checkpoint == {"from": 1_700_000_001}
    pages, records = records_of(adapter.changes_since(context(account_ref="bob"), "history",
                                                      {"from": 1_700_000_001}))  # fmt: skip
    assert not [r for r in records if isinstance(r, rec.ListenRecord)]
    assert pages[-1].checkpoint == {"from": 1_700_000_001}


def test_loved_tracks_and_estimates(net: Any, lastfm_key: Any) -> None:
    net(FakeLastfm(scrobbles=7))
    adapter = lastfm.ADAPTERS[0]
    _pages, records = records_of(adapter.iter_records(context(account_ref="bob"), "favorites", None))
    (love,) = records
    assert isinstance(love, rec.FavoriteRecord) and love.track is not None and love.track.title == "Roads"
    assert love.created_at.timestamp() == 1600000000  # type: ignore[union-attr]
    assert love.track.musicbrainz_artist_ids == ["8f6bd1e4-fbe1-4f50-aa9b-94c450ec0f11"]
    assert adapter.estimate(context(account_ref="bob"), "history", {}).records == 7
    assert adapter.estimate(context(account_ref="bob"), "favorites", {}).records == 1
    result = adapter.test(context(account_ref="bob"))
    assert result.ok is True and result.account_ref == "Bob"


def test_error_33_means_the_key_owner_needs_pro(net: Any, lastfm_key: Any) -> None:
    fake = FakeLastfm(scrobbles=3)
    fake.error = 33
    net(fake)
    adapter = lastfm.ADAPTERS[0]
    ctx = context(account_ref="bob")
    report = adapter.capabilities(ctx)
    assert {s.level for s in report.categories.values()} == {"needs_permission"}
    reason = report.categories["history"].reason or ""
    assert "Last.fm Pro" in reason and "1 December 2026" in reason and "ListenBrainz" in reason
    assert lastfm_api.pro_required() is True  # tag lookups pause too
    with pytest.raises(NotSupported, match=r"Last.fm Pro"):
        list(adapter.iter_records(ctx, "history", None))
    with pytest.raises(NotSupported, match=r"Last.fm Pro"):
        adapter.estimate(ctx, "favorites", {})
    result = adapter.test(ctx)
    assert result.ok is False and "Last.fm Pro" in (result.detail or "")
    # once it works again (the owner subscribed), the pause is lifted
    fake.error = None
    adapter.capabilities(ctx)
    assert lastfm_api.pro_required() is False


def test_no_key_or_user_needs_setup_and_the_key_never_shows(
    net: Any, lastfm_key: Any, sleeps: list[float]
) -> None:
    adapter = lastfm.ADAPTERS[0]
    lastfm_key(None)
    report = adapter.capabilities(context(account_ref="bob"))
    assert {(s.level, s.reason) for s in report.categories.values()} == {("needs_setup", lastfm.NO_KEY)}
    assert adapter.test(context(account_ref="bob")).ok is False
    with pytest.raises(NotSupported, match="API key isn't set"):
        list(adapter.iter_records(context(account_ref="bob"), "history", None))
    lastfm_key(KEY)
    assert {s.level for s in adapter.capabilities(context(account_ref=None)).categories.values()} == {
        "needs_setup"
    }

    fake = FakeLastfm(scrobbles=3)
    fake.status = 500
    net(fake)
    with pytest.raises(SourceUnreachable) as caught:
        list(adapter.iter_records(context(account_ref="bob"), "history", None))
    assert KEY not in caught.value.message and len(sleeps) == lastfm.MAX_TRIES - 1
    fake.status, fake.error = 200, 29  # rate limited: back off, then park the job
    with pytest.raises(WaitFor):
        list(adapter.iter_records(context(account_ref="bob"), "history", None))
    fake.error = 10
    report = adapter.capabilities(context(account_ref="bob"))
    assert {s.level for s in report.categories.values()} == {"needs_setup"}
    assert "refused the server's API key" in (report.categories["history"].reason or "")
    fake.error = 6
    result = adapter.test(context(account_ref="nobody"))
    assert result.ok is False and "no user named nobody" in (result.detail or "")
