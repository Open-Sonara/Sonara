"""Last.fm (``lastfm``; builder MH, decisions §13, §19).

Contract: ``user.getRecentTracks`` (200 per page, ``from`` incremental, ``nowplaying`` skipped, 5 requests/s average)
and ``user.getLovedTracks`` with the operator's API key. The live probe reports history ``needs_permission`` on error
33 ("the Last.fm API key's owner needs Last.fm Pro, since 1 December 2026") and points to importing Last.fm into
ListenBrainz first.

How it reads (research-sources.md §4):

* **Key.** The server's Last.fm API key (Settings → Integrations → API keys, or ``SONARA_LASTFM_API_KEY``), sent only
  to ``ws.audioscrobbler.com`` and kept out of every error. Without it the categories need setup.
* **Pro.** Since 1 December 2026 Last.fm answers these methods only for keys whose owner has Last.fm Pro; other keys
  get error 33. The probe then reports both categories ``needs_permission``, a run stops with that reason, and the
  tag enrichment's day-long pause (``providers/metadata/lastfm.mark_pro_required``) is set too. The way around it is
  ListenBrainz, which imports Last.fm history itself.
* **Scrobbles.** ``user.getRecentTracks`` newest first, 200 a page. The first page is empty and only fixes ``to`` (the
  run's start), so page numbers stay stable while new scrobbles arrive and a resumed page is the same page. The
  "now playing" entry is skipped (not a finished play). A scrobble's id is ``<uts>:<hash of artist and title>``.
  Scrobbles carry no duration: ``played_ms`` stays unknown (never estimated) and ``counted`` is true (a scrobble is a
  play by Last.fm's own rule). Every page carries ``checkpoint = {"from": newest + 1}``; ``changes_since`` asks with
  ``from``.
* **Pace.** The shared Last.fm slot (``providers/metadata/lastfm._throttle``: one request per 250 ms, under the ToS's
  5 per second averaged over five minutes). Error 29 and HTTP 429 back off and retry, then park the job.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import timedelta
from typing import Any, ClassVar

import httpx

from sonara.core.timeutil import utcnow
from sonara.providers.metadata import lastfm as lastfm_api
from sonara.services.migrate import http as migrate_http
from sonara.services.migrate import records as rec
from sonara.services.migrate.adapters import history_common as hc
from sonara.services.migrate.adapters.base import (
    AdapterContext,
    BaseAdapter,
    CapabilityReport,
    CategoryEstimate,
    ConnectionResult,
    Page,
    Scope,
    Support,
    full,
    unsupported,
)
from sonara.services.migrate.adapters.listenbrainz import USER_AGENT
from sonara.services.migrate.base import NotSupported, SourceUnreachable, UnreadableFile

API = "https://ws.audioscrobbler.com/2.0/"
PER_PAGE = 200  # the API's maximum
MAX_TRIES = 4
MAX_WAIT_S = 60.0

sleep = time.sleep  # tests replace it

NO_KEY = "The server's Last.fm API key isn't set (Settings, Integrations)."
NO_USER = "Enter your Last.fm user name."
PRO_REQUIRED = (
    "The Last.fm API key's owner needs Last.fm Pro since 1 December 2026. You can import your Last.fm scrobbles into "
    "ListenBrainz first and migrate from ListenBrainz."
)
KEY_REFUSED = (
    "Last.fm refused the server's API key (invalid or suspended). Check it in Settings, Integrations."
)
HIDDEN = "Last.fm doesn't share this user's listening history (their profile may hide recent listening)."


class ProRequired(NotSupported):
    """Error 33: the key's owner needs Last.fm Pro."""


class UnknownUser(NotSupported):
    """Error 6 for a user method: no such Last.fm user."""


def _key() -> str | None:
    from sonara.services import service_keys

    return service_keys.get("lastfm_api_key")


def _name(value: Any) -> str | None:
    """A name from Last.fm's ``{"#text": …}``/``{"name": …}`` objects or a plain string."""
    if isinstance(value, dict):
        value = value.get("#text") or value.get("name")
    return hc.text(value, rec.NAME_MAX)


def _mbid_of(value: Any) -> str | None:
    return hc.mbid(value.get("mbid")) if isinstance(value, dict) else None


def _items(block: Any) -> list[Any]:
    """Last.fm sends one item as an object and several as a list."""
    items = block.get("track") if isinstance(block, dict) else None
    if isinstance(items, dict):
        return [items]
    return items if isinstance(items, list) else []


def _attr(block: Any) -> dict[str, Any]:
    attr = block.get("@attr") if isinstance(block, dict) else None
    return attr if isinstance(attr, dict) else {}


def scrobble(item: Any, source_user_id: str = "") -> Any:
    """A ``ListenRecord`` from one ``getRecentTracks`` entry, a :class:`~.history_common.SkippedItem` for the "now
    playing" entry or one without a time or title, or an exception instance for something that isn't a track."""
    if not isinstance(item, dict):
        return UnreadableFile("A scrobble isn't a JSON object.", details={"reason": "malformed"})
    title, artist, album = item.get("name"), _name(item.get("artist")), item.get("album")
    if str(_attr(item).get("nowplaying", "")).lower() == "true":
        return hc.SkippedItem(f"nowplaying:{hc.stable_id(artist, title)}", "now_playing")
    date = item.get("date")
    started = hc.utc_from_epoch(date.get("uts") if isinstance(date, dict) else None)
    if started is None:
        return hc.SkippedItem(f"?:{hc.stable_id(artist, title)}", "no_time")
    event_id = f"{int(started.timestamp())}:{hc.stable_id(artist, title)}"
    if not hc.text(title):
        return hc.SkippedItem(event_id, "no_metadata")
    track = hc.track(title, [artist] if artist else [], _name(album), recording_mbid=item.get("mbid"),
                     release_mbid=_mbid_of(album), artist_mbids=[m for m in [_mbid_of(item.get("artist"))] if m])  # fmt: skip
    return rec.ListenRecord(source_event_id=event_id, started_at=started, track=track, source_user_id=source_user_id,
                            time_precision="second", played_ms=None, duration_ms=None, skipped=None, counted=True)  # fmt: skip


def loved(item: Any, source_user_id: str = "") -> Any:
    """A ``FavoriteRecord`` from one ``getLovedTracks`` entry (an exception instance when it names no track)."""
    if not isinstance(item, dict) or not hc.text(item.get("name")):
        return UnreadableFile("A loved track without a title was left out.", details={"reason": "malformed"})
    artist = _name(item.get("artist"))
    track = hc.track(item.get("name"), [artist] if artist else [], recording_mbid=item.get("mbid"),
                     artist_mbids=[m for m in [_mbid_of(item.get("artist"))] if m])  # fmt: skip
    date = item.get("date")
    return rec.FavoriteRecord(source_id=track.source_id, kind="track", source_user_id=source_user_id, track=track,
                              created_at=hc.utc_from_epoch(date.get("uts") if isinstance(date, dict) else None))  # fmt: skip


class _Api:
    """Requests to Last.fm for one operation: the key (redacted from errors), the shared pace, retries."""

    def __init__(self, ctx: AdapterContext, key: str) -> None:
        self.key = key
        self.http = migrate_http.for_source(ctx.db, ctx.source, secrets=(key,))
        self._cleared = False

    def call(self, method: str, **params: Any) -> dict[str, Any]:
        query = {"method": method, "api_key": self.key, "format": "json", **{k: v for k, v in params.items()
                                                                            if v is not None}}  # fmt: skip
        waited = 0.0
        for attempt in range(MAX_TRIES):
            lastfm_api._throttle()
            response = self.http.request("GET", API, params=query,
                                         headers={"User-Agent": USER_AGENT, "Accept": "application/json"})  # fmt: skip
            data = self._body(response)
            code = lastfm_api.error_code(data)
            if code == 33:
                lastfm_api.mark_pro_required()
                raise ProRequired(PRO_REQUIRED, details={"reason": "lastfm_pro_required", "error": 33})
            busy = code in (8, 11, 16, 29) or response.status_code in (429, 500, 502, 503, 504)
            if busy:
                delay = float(2**attempt)
                if attempt == MAX_TRIES - 1 or waited + delay > MAX_WAIT_S:
                    if code == 29 or response.status_code == 429:
                        from sonara.services.migrate.engine import WaitFor

                        raise WaitFor("source", retry_at=utcnow() + timedelta(minutes=5),
                                      detail="Last.fm asked Sonara to slow down; the migration goes on shortly.")  # fmt: skip
                    raise SourceUnreachable("Last.fm is busy or unavailable right now.",
                                            details={"reason": "busy", "status": response.status_code})  # fmt: skip
                sleep(delay)
                waited += delay
                continue
            if code in (10, 26):
                raise NotSupported(KEY_REFUSED, details={"reason": "key_refused", "error": code})
            if code == 6:
                raise UnknownUser(
                    f"Last.fm has no user named {params.get('user')}.", details={"reason": "unknown_user"}
                )
            if code == 17:
                raise NotSupported(HIDDEN, details={"reason": "private", "error": 17})
            if code is not None:
                raise SourceUnreachable(
                    f"Last.fm answered with error {code}.", details={"reason": "error", "error": code}
                )
            if not 200 <= response.status_code < 300 or not isinstance(data, dict):
                raise SourceUnreachable(f"Last.fm answered with HTTP {response.status_code}.",
                                        details={"reason": "http_status", "status": response.status_code})  # fmt: skip
            if not self._cleared:  # a non-scrobbling method worked: the key's owner has Pro (again)
                self._cleared = True
                if lastfm_api.pro_required():
                    lastfm_api.clear_pro_required()
            return data
        raise SourceUnreachable("Last.fm is busy or unavailable right now.")  # pragma: no cover

    @staticmethod
    def _body(response: httpx.Response) -> Any:
        try:
            return response.json()
        except ValueError:
            return None


def _recent(api: _Api, name: str, state: dict[str, Any], source_user_id: str) -> Iterator[Page]:
    """``getRecentTracks`` pages from ``state`` (``page``, fixed ``to``, optional ``from``, ``newest`` seen)."""
    start_from = hc.to_int(state.get("from"))
    while True:
        page = int(state.get("page") or 1)
        data = api.call("user.getrecenttracks", user=name, limit=PER_PAGE, page=page, to=state.get("to"),
                        **{"from": start_from})  # fmt: skip
        block = data.get("recenttracks")
        items = _items(block)
        attr = _attr(block)
        total_pages = hc.to_int(attr.get("totalPages")) or 0
        total = hc.to_int(attr.get("total"))
        newest = hc.to_int(state.get("newest"))
        records = [scrobble(item, source_user_id) for item in items]
        for record in records:
            if isinstance(record, rec.ListenRecord):
                ts = int(record.started_at.timestamp())
                newest = ts if newest is None or ts > newest else newest
        more = bool(items) and page < total_pages
        next_state = {**state, "page": page + 1, "newest": newest} if more else None
        if newest is not None:
            checkpoint: dict[str, Any] | None = {"from": newest + 1}
        else:
            checkpoint = {"from": start_from} if start_from is not None else None
        yield Page(records=records, cursor=next_state, total=total, checkpoint=checkpoint)
        if next_state is None:
            return
        state = next_state


class LastfmAdapter(BaseAdapter):
    id: ClassVar[str] = "lastfm"
    name: ClassVar[str] = "Last.fm"
    scopes: ClassVar[tuple[Scope, ...]] = ("personal",)
    auth_methods: ClassVar[tuple[str, ...]] = ("username",)
    supported_versions: ClassVar[str | None] = "Last.fm API 2.0"
    categories: ClassVar[dict[str, Support]] = {
        "history": full(incremental=True),
        "favorites": full(),
    }
    rate_limit: ClassVar[str | None] = "5 requests per second on average"
    limitations: ClassVar[tuple[str, ...]] = (
        "Scrobbles don't say how long you listened, so they don't add to your listening time (only to an estimate "
        "labelled as one, from the track's length).",
        "No skips, no ratings and no playlists: Last.fm keeps none of them.",
    )
    requirements: ClassVar[tuple[str, ...]] = (
        "The server's Last.fm API key (Settings, Integrations).",
        "Since 1 December 2026 Last.fm answers these requests only when the key's owner has Last.fm Pro.",
    )
    built: ClassVar[bool] = True

    @staticmethod
    def _user(ctx: AdapterContext) -> str | None:
        return hc.text(ctx.source.account_ref, 255)

    def _api(self, ctx: AdapterContext) -> tuple[_Api, str]:
        key = _key()
        if not key:
            raise NotSupported(NO_KEY, details={"reason": "no_key"})
        name = self._user(ctx)
        if not name:
            raise NotSupported(NO_USER, details={"reason": "no_user"})
        return _Api(ctx, key), name

    def test(self, ctx: AdapterContext) -> ConnectionResult:
        try:
            api, name = self._api(ctx)
            data = api.call("user.getinfo", user=name)
        except NotSupported as exc:
            return ConnectionResult(ok=False, detail=exc.message)
        user: dict[str, Any] = data["user"] if isinstance(data.get("user"), dict) else {}
        return ConnectionResult(ok=True, version="API 2.0", installation_id="last.fm",
                                account_ref=hc.text(user.get("name"), 255) or name)  # fmt: skip

    def capabilities(self, ctx: AdapterContext) -> CapabilityReport:
        report = super().capabilities(ctx)

        def every(support: Support) -> CapabilityReport:
            for category in report.categories:
                report.categories[category] = Support(support.level, support.reason, support.incremental)
            return report

        if not _key():
            return every(Support("needs_setup", NO_KEY))
        if not self._user(ctx):
            return every(Support("needs_setup", NO_USER))
        try:
            api, name = self._api(ctx)
            api.call("user.getrecenttracks", user=name, limit=1)
        except ProRequired:
            report.notes.append("Last.fm answered error 33: the API key's owner doesn't have Last.fm Pro.")
            return every(Support("needs_permission", PRO_REQUIRED))
        except UnknownUser as exc:
            return every(Support("needs_setup", exc.message))
        except NotSupported as exc:
            if (exc.details or {}).get("reason") == "private":
                report.categories["history"] = unsupported(exc.message)
                return report
            return every(Support("needs_setup", exc.message))
        except SourceUnreachable as exc:
            report.notes.append(f"Last.fm didn't answer the check: {exc.message}")
        return report

    def estimate(self, ctx: AdapterContext, category: str, options: dict[str, Any]) -> CategoryEstimate:
        estimate = CategoryEstimate(category=category)
        api, name = self._api(ctx)
        method = "user.getrecenttracks" if category == "history" else "user.getlovedtracks"
        block_key = "recenttracks" if category == "history" else "lovedtracks"
        try:
            data = api.call(method, user=name, limit=1)
        except SourceUnreachable as exc:
            estimate.warnings.append(f"Last.fm didn't answer, so the counts are unknown ({exc.message})")
            return estimate
        estimate.records = hc.to_int(_attr(data.get(block_key)).get("total"))
        return estimate

    def iter_records(self, ctx: AdapterContext, category: str, cursor: dict[str, Any] | None, *,
                     source_user_id: str = "") -> Iterator[Page]:  # fmt: skip
        if category not in self.categories:
            raise NotSupported(
                f"Last.fm doesn't offer {category}.", details={"feature": f"lastfm:{category}"}
            )
        api, name = self._api(ctx)
        if category == "favorites":
            yield from self._loved(api, name, cursor, source_user_id)
            return
        state = dict(cursor or {})
        if "to" not in state:
            state = {"page": 1, "to": int(time.time()), "from": None, "newest": None}
            yield Page(records=[], cursor=state)  # fixes the window (a resumed page is the same page)
        yield from _recent(api, name, state, source_user_id)

    def changes_since(self, ctx: AdapterContext, category: str, checkpoint: dict[str, Any] | None, *,
                      source_user_id: str = "") -> Iterator[Page]:  # fmt: skip
        start_from = hc.to_int((checkpoint or {}).get("from"))
        if category != "history" or start_from is None:
            yield from super().changes_since(ctx, category, checkpoint, source_user_id=source_user_id)
            return
        api, name = self._api(ctx)
        state = {"page": 1, "to": int(time.time()), "from": start_from, "newest": None}
        yield from _recent(api, name, state, source_user_id)

    @staticmethod
    def _loved(api: _Api, name: str, cursor: dict[str, Any] | None, source_user_id: str) -> Iterator[Page]:
        page = int((cursor or {}).get("page") or 1)
        while True:
            data = api.call("user.getlovedtracks", user=name, limit=PER_PAGE, page=page)
            block = data.get("lovedtracks")
            items = _items(block)
            attr = _attr(block)
            more = bool(items) and page < (hc.to_int(attr.get("totalPages")) or 0)
            yield Page(records=[loved(item, source_user_id) for item in items],
                       cursor={"page": page + 1} if more else None, total=hc.to_int(attr.get("total")))  # fmt: skip
            if not more:
                return
            page += 1


ADAPTERS = (LastfmAdapter(),)
