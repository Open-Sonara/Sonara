"""ListenBrainz (``listenbrainz``; builder MH, decisions §10, §13).

Contract: the public API (``/1/user/<name>/listens`` with ``max_ts`` backfill and ``min_ts`` incremental, 1,000 per
page, rate-limit headers, identifying User-Agent) with an optional user token (private playlists, the export flow),
and the export ZIP as an upload (``listens/<year>/<month>.jsonl``, ``feedback.jsonl``). Listens → ``ListenRecord``,
loves → ``FavoriteRecord`` (hates ignored unless configured), JSPF playlists → ``PlaylistRecord``. Replaces the old
``POST /me/history/import`` (a thin wrapper creating a personal job).

How it reads (research-sources.md §5):

* **Where.** Per category: from the uploads when they hold it (the export ZIP ListenBrainz makes: listens and
  feedback; JSPF playlist files), otherwise from the API for ``source.account_ref`` (the user name). The token (credential kind ``token``, sent as
  ``Authorization: Token …``) adds private playlists; it is never logged or returned. The ``/1/export/`` flow isn't
  used: upload the ZIP ListenBrainz makes instead.
* **Listens (API).** ``max_ts`` is exclusive and listens come newest first, at most 1,000 per request. The first page
  is empty and only fixes the window (``max_ts`` = the run's start), so a resumed page asks the same question and gets
  the same answer. When a full page ends at second ``T``, the next asks ``max_ts = T + 1`` and leaves out the listens
  at ``T`` it already gave (their ids ride in the cursor), so listens sharing a second at a page boundary are never
  lost. Every page carries ``checkpoint = {"min_ts": newest listen}``.
* **Incremental** (``changes_since``): one ``min_ts`` request; when it holds everything new (fewer than 1,000) that's
  it. When it's full, the API doesn't say which 1,000 it returned, so paging falls back to ``max_ts`` from now back to
  the checkpoint, which can't miss a listen.
* **Rate limits.** ``X-RateLimit-Remaining`` at 0 waits ``X-RateLimit-Reset-In`` before the next request; a 429 waits
  as long as asked, at most a minute per request in all, then parks the job (``WaitFor("source")``).
* **Records.** A listen's id is ``<listened_at>:<recording_msid>`` (``<listened_at>:<hash of artist and title>``
  without an msid): the same from the API and from the export, so importing both never doubles a listen. A listen
  says nothing about how long it played: ``played_ms`` stays unknown (never estimated), ``counted`` is true (a listen
  is a play), the track length comes along when the submitting player sent it. Only the player's name is kept
  (``device_label``); the user name and everything else personal is dropped.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterator
from datetime import timedelta
from typing import IO, Any, ClassVar, Literal
from urllib.parse import quote

import httpx

from sonara import __version__
from sonara.core.timeutil import utcnow
from sonara.services.migrate import archives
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
    partial,
    unsupported,
)
from sonara.services.migrate.base import NotSupported, SourceUnreachable, UnreadableFile

API = "https://api.listenbrainz.org/1"
USER_AGENT = f"Sonara/{__version__} (+https://github.com/Open-Sonara/Sonara)"
LISTENS_PER_REQUEST = 1000  # the API's maximum
FEEDBACK_PER_REQUEST = 1000  # paged by what comes back, so a lower server cap only means more requests
PLAYLISTS_PER_PAGE = 25  # each playlist is one more request for its tracks
MAX_WAIT_S = 60.0  # waiting for rate limits per request, in all; longer parks the job
MAX_TRIES = 4
MAX_LINE = 1024 * 1024

sleep = time.sleep  # tests replace it

_SPOTIFY = re.compile(r"(?:track[/:])([A-Za-z0-9]{22})")
_SPOTIFY_BARE = re.compile(r"^[A-Za-z0-9]{22}$")
_LISTENS_MEMBER = re.compile(r"(?:^|/)listens/\d{4}/\d{1,2}\.jsonl$", re.IGNORECASE)
_JSPF_PLAYLIST = "https://musicbrainz.org/doc/jspf#playlist"
_JSPF_TRACK = "https://musicbrainz.org/doc/jspf#track"

NO_SOURCE = "Enter your ListenBrainz user name, or upload the export ListenBrainz made for you."
PLAYLISTS_PUBLIC = "Only your public playlists; add your ListenBrainz token to include private ones."
PLAYLISTS_ALL = (
    "Playlists you created, public and private; playlists ListenBrainz generates for you aren't read."
)
EXPORT_NO_PLAYLISTS = (
    "ListenBrainz exports don't include playlists; enter your user name to read them from ListenBrainz."
)


# --- reading what ListenBrainz says -------------------------------------------------------------------------------


def _time(value: Any) -> Any:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.strip().isdigit()):
        return hc.utc_from_epoch(value)
    return hc.utc_from_iso(value)


def _spotify_id(value: Any) -> str | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    match = _SPOTIFY.search(raw)
    if match:
        return match.group(1)
    return raw if _SPOTIFY_BARE.match(raw) else None


def _duration(info: dict[str, Any]) -> int | None:
    ms = hc.to_int(info.get("duration_ms"))
    if ms:
        return ms
    seconds = hc.to_int(info.get("duration"))
    return seconds * 1000 if seconds else None


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _track(meta: dict[str, Any], *, recording_mbid: Any = None) -> rec.TrackRecord:
    """A recording from a ListenBrainz ``track_metadata`` object."""
    info, mapping = _dict(meta.get("additional_info")), _dict(meta.get("mbid_mapping"))
    mapped = [a.get("artist_credit_name") for a in mapping.get("artists") or [] if isinstance(a, dict)]
    artists = [a for a in mapped if a] or ([meta["artist_name"]] if meta.get("artist_name") else [])
    spotify = _spotify_id(info.get("spotify_id"))
    artist_mbids = info.get("artist_mbids") or mapping.get("artist_mbids") or []
    return hc.track(meta.get("track_name"), artists, meta.get("release_name"), duration_ms=_duration(info),
                    isrc_code=info.get("isrc"),
                    recording_mbid=recording_mbid or info.get("recording_mbid") or mapping.get("recording_mbid"),
                    release_mbid=info.get("release_mbid") or mapping.get("release_mbid"),
                    artist_mbids=artist_mbids if isinstance(artist_mbids, list) else [],
                    provider_ids={"spotify": spotify} if spotify else None)  # fmt: skip


def listen(item: Any, source_user_id: str = "") -> Any:
    """A ``ListenRecord`` from one listen (API or export line), a :class:`~.history_common.SkippedItem` for one
    without a time or a title, or an exception instance (an item failure) for something that isn't a listen."""
    if not isinstance(item, dict):
        return UnreadableFile("A listen isn't a JSON object.", details={"reason": "malformed"})
    meta = _dict(item.get("track_metadata"))
    title, artist = meta.get("track_name"), meta.get("artist_name")
    msid = hc.text(item.get("recording_msid"), 64)
    started = _time(item.get("listened_at"))
    if started is None:
        return hc.SkippedItem(f"?:{msid or hc.stable_id(artist, title)}", "no_time")
    ts = int(started.timestamp())
    event_id = f"{ts}:{msid}" if msid else f"{ts}:{hc.stable_id(artist, title)}"
    if not hc.text(title):
        return hc.SkippedItem(event_id, "no_metadata")
    info = _dict(meta.get("additional_info"))
    track = _track(meta)
    return rec.ListenRecord(source_event_id=event_id, started_at=started, track=track, source_user_id=source_user_id,
                            time_precision="second", played_ms=None, duration_ms=track.duration_ms, skipped=None,
                            counted=True,
                            device_label=hc.text(info.get("media_player") or info.get("submission_client"), 120))  # fmt: skip


def _score(item: dict[str, Any]) -> int | None:
    try:
        return int(item.get("score"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def favorite(item: Any, source_user_id: str = "") -> Any:
    """A ``FavoriteRecord`` from one loved recording (score 1); None for a hated one (score -1: left out); an
    exception instance for a love that can't be identified."""
    if not isinstance(item, dict):
        return UnreadableFile("A feedback entry isn't a JSON object.", details={"reason": "malformed"})
    if _score(item) != 1:
        return None
    meta = _dict(item.get("track_metadata"))
    recording = hc.mbid(item.get("recording_mbid"))
    track = _track(meta, recording_mbid=recording)
    recording = track.musicbrainz_recording_id
    msid = hc.text(item.get("recording_msid"), 64)
    if not recording and not track.title:
        return UnreadableFile("A loved recording has neither a MusicBrainz id nor a title, so it can't be identified.",
                              details={"reason": "unidentifiable"})  # fmt: skip
    if recording:
        key = f"mbid:{recording}"
    elif msid:
        key = f"msid:{msid}"
    else:
        key = track.source_id
    return rec.FavoriteRecord(source_id=rec.source_key(key), kind="track", source_user_id=source_user_id,
                              track=track, created_at=_time(item.get("created")))  # fmt: skip


def playlist(doc: Any, source_user_id: str = "") -> Any:
    """A ``PlaylistRecord`` from a JSPF document (``{"playlist": {...}}``, MusicBrainz extensions), or an exception
    instance when it isn't one."""
    pl = doc.get("playlist") if isinstance(doc, dict) and isinstance(doc.get("playlist"), dict) else doc
    if not isinstance(pl, dict) or not isinstance(pl.get("track", []), list):
        return UnreadableFile("That isn't a JSPF playlist.", details={"reason": "malformed"})
    ext = _dict(_dict(pl.get("extension")).get(_JSPF_PLAYLIST))
    name = hc.text(pl.get("title"), rec.NAME_MAX) or "Untitled playlist"
    identifier = hc.mbid(pl.get("identifier"))
    key = f"playlist:{identifier}" if identifier else f"playlist:{hc.stable_id(name, pl.get('date'))}"
    items: list[rec.PlaylistItem] = []
    for entry in pl.get("track") or []:
        if not isinstance(entry, dict):
            continue
        ids = entry.get("identifier")
        ids = [ids] if isinstance(ids, str) else [i for i in ids or [] if isinstance(i, str)]
        recording = next((hc.mbid(i) for i in ids if "/recording/" in i), None) or next(
            (m for m in (hc.mbid(i) for i in ids) if m), None
        )
        track_ext = _dict(_dict(entry.get("extension")).get(_JSPF_TRACK))
        artist_ids = track_ext.get("artist_identifiers")
        track = hc.track(entry.get("title"), [entry["creator"]] if entry.get("creator") else [], entry.get("album"),
                         duration_ms=entry.get("duration"), recording_mbid=recording,
                         release_mbid=track_ext.get("release_identifier"),
                         artist_mbids=artist_ids if isinstance(artist_ids, list) else [])  # fmt: skip
        if not track.title and not track.musicbrainz_recording_id:
            continue  # nothing to identify it by
        items.append(
            rec.PlaylistItem(track=track, position=len(items), added_at=_time(track_ext.get("added_at")))
        )
    public = ext.get("public")
    visibility: Literal["private", "public", "shared", "unknown"] = (
        "public" if public is True else "private" if public is False else "unknown"
    )
    collaborators = ext.get("collaborators")
    return rec.PlaylistRecord(source_id=rec.source_key(key), name=name, source_user_id=source_user_id,
                              description=hc.text(pl.get("annotation"), rec.DESCRIPTION_MAX), items=items,
                              visibility=visibility, collaborative=bool(collaborators),
                              created_at=_time(pl.get("date")), updated_at=_time(ext.get("last_modified_at")),
                              owner_name=hc.text(ext.get("creator") or pl.get("creator"), rec.NAME_MAX))  # fmt: skip


# --- files ---------------------------------------------------------------------------------------------------------


def _lines(stream: IO[bytes]) -> Iterator[Any]:
    """One JSON value per line; a line that isn't JSON (or is longer than :data:`MAX_LINE`) is one exception instance
    and reading goes on with the next line."""
    number = 0
    while True:
        line = stream.readline(MAX_LINE + 1)
        if not line:
            return
        number += 1
        if len(line) > MAX_LINE and not line.endswith(b"\n"):
            while line and not line.endswith(b"\n"):  # skip the rest of the long line
                line = stream.readline(MAX_LINE + 1)
            yield UnreadableFile(
                f"Line {number} is longer than {MAX_LINE // 1024} KB.", details={"reason": "malformed"}
            )
            continue
        text = line.strip()
        if not text:
            continue
        try:
            yield json.loads(text)
        except (ValueError, UnicodeDecodeError):
            yield UnreadableFile(f"Line {number} isn't valid JSON.", details={"reason": "malformed"})


def _base(name: str) -> str:
    return name.replace("\\", "/").rsplit("/", 1)[-1].lower()


def _is_listens(name: str) -> bool:
    if _LISTENS_MEMBER.search(name.replace("\\", "/")):
        return True
    base = _base(name)  # a single month's file uploaded on its own
    return base.endswith(".jsonl") and "/" not in name.replace("\\", "/") and base not in (
        "feedback.jsonl", "pinned_recording.jsonl")  # fmt: skip


def _is_feedback(name: str) -> bool:
    return _base(name) == "feedback.jsonl"


def _is_jspf(name: str) -> bool:
    return _base(name).endswith(".jspf")


def _parse_listens(source_user_id: str) -> hc.ParseFn:
    def parse(name: str, stream: IO[bytes]) -> Iterator[Any]:
        del name
        for item in _lines(stream):
            yield item if isinstance(item, BaseException) else listen(item, source_user_id)

    return parse


def _parse_feedback(source_user_id: str) -> hc.ParseFn:
    def parse(name: str, stream: IO[bytes]) -> Iterator[Any]:
        del name
        for item in _lines(stream):
            if isinstance(item, BaseException):
                yield item
                continue
            record = favorite(item, source_user_id)
            if record is not None:  # hated recordings are left out (counted by the preview)
                yield record

    return parse


def _parse_jspf(source_user_id: str) -> hc.ParseFn:
    def parse(name: str, stream: IO[bytes]) -> Iterator[Any]:
        del name
        from sonara.services.migrate.parsing import load_small_json

        try:
            doc = load_small_json(stream)
        except UnreadableFile as exc:
            yield exc
            return
        yield playlist(doc, source_user_id)

    return parse


def _member_names(ctx: AdapterContext) -> list[str]:
    """Every part of the uploads (archive members, or a bare upload's file name)."""
    names: list[str] = []
    uploaded = hc.upload_names(ctx)
    for index, path in enumerate(ctx.uploads):
        kind = ctx.upload_kinds[index] if index < len(ctx.upload_kinds) else "unknown"
        if kind in hc.ARCHIVE_KINDS:
            with archives.open_archive(path, "zip" if kind == "zip" else "tar") as archive:
                names.extend(m.name for m in archive.members())
        else:
            names.append(uploaded[index] if index < len(uploaded) and uploaded[index] else path.name)
    return names


def _count_lines(ctx: AdapterContext) -> int:
    """Listens in the export: the non-blank lines of its listen files (streamed, never parsed whole)."""
    count = 0

    def parse(name: str, stream: IO[bytes]) -> Iterator[Any]:
        del name
        nonlocal count
        for line in iter(lambda: stream.readline(MAX_LINE + 1), b""):
            if line.strip():
                count += 1
        return iter(())

    hc.count_items(ctx, _is_listens, parse)
    return count


def _export_user(ctx: AdapterContext) -> str | None:
    """The user name in an export's ``user.json`` (None when there's none)."""
    from sonara.services.migrate.parsing import load_small_json

    for index, path in enumerate(ctx.uploads):
        kind = ctx.upload_kinds[index] if index < len(ctx.upload_kinds) else "unknown"
        if kind != "zip":
            continue
        try:
            with archives.open_archive(path, "zip") as archive:
                member = next((m for m in archive.members() if _base(m.name) == "user.json"), None)
                if member is None:
                    continue
                with archive.open(member) as stream:
                    data = load_small_json(stream, max_bytes=64 * 1024)
        except UnreadableFile:
            continue
        name = hc.text(_dict(data).get("user_name") or _dict(data).get("username"), 255)
        if name:
            return name
    return None


_SELECTORS: dict[str, hc.SelectFn] = {
    "history": _is_listens,
    "favorites": _is_feedback,
    "playlists": _is_jspf,
}


def _mode(ctx: AdapterContext, category: str) -> str:
    """``files`` when the uploads hold the category, else ``api`` (which needs the user name)."""
    if not ctx.uploads or category not in _SELECTORS:
        return "api"
    select = _SELECTORS[category]
    return "files" if any(select(m) for m in _member_names(ctx)) else "api"


# --- the API -------------------------------------------------------------------------------------------------------


def _header_float(response: httpx.Response, name: str) -> float | None:
    try:
        return max(0.0, float(response.headers[name]))
    except (KeyError, ValueError):
        return None


class _Api:
    """Requests to the ListenBrainz API for one operation: the identifying User-Agent, the token when there is one,
    and the rate-limit headers."""

    def __init__(self, ctx: AdapterContext) -> None:
        if ctx.http is None:
            raise SourceUnreachable(
                "ListenBrainz can't be reached from here.", details={"reason": "no_client"}
            )
        self.http = ctx.http
        token = (
            ctx.credential.secret if ctx.credential is not None and ctx.credential.kind == "token" else None
        )
        self.has_token = bool(token)
        self.headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if token:
            self.headers["Authorization"] = f"Token {token}"
        self._resume_at = 0.0  # time.monotonic() before which no request goes out (Remaining reached 0)

    @staticmethod
    def _park(seconds: float) -> None:
        """Too long to wait inside a request: the job waits (``WaitFor("source")``) and goes on afterwards."""
        from sonara.services.migrate.engine import WaitFor

        raise WaitFor("source", retry_at=utcnow() + timedelta(seconds=max(30.0, seconds)),
                      detail="ListenBrainz asked Sonara to slow down; the migration goes on shortly.")  # fmt: skip

    def _wait(self, seconds: float, waited: float) -> float:
        if waited + seconds > MAX_WAIT_S:
            self._park(seconds)
        if seconds > 0:
            sleep(seconds)
        return waited + seconds

    def get(self, path: str, params: dict[str, Any] | None = None, *, missing_ok: bool = False) -> Any:
        """GET ``/1/<path>`` as JSON (None for a 404 when ``missing_ok``)."""
        waited = 0.0
        for attempt in range(MAX_TRIES):
            pause = self._resume_at - time.monotonic()
            if pause > 0:
                waited = self._wait(pause, waited)
            self._resume_at = 0.0
            response = self.http.request("GET", f"{API}/{path}", params=params, headers=self.headers)
            remaining = _header_float(response, "X-RateLimit-Remaining")
            reset_in = _header_float(response, "X-RateLimit-Reset-In")
            if remaining is not None and remaining < 1:
                self._resume_at = time.monotonic() + (reset_in if reset_in is not None else 1.0)
            status = response.status_code
            if status == 429 or status in (502, 503, 504):
                delay = reset_in if reset_in is not None else float(2**attempt)
                if attempt == MAX_TRIES - 1:
                    if status == 429:
                        self._park(delay)
                    raise SourceUnreachable(f"ListenBrainz answered with HTTP {status}.",
                                            details={"reason": "http_status", "status": status})  # fmt: skip
                waited = self._wait(max(delay, 0.5), waited)
                self._resume_at = 0.0  # just waited for the reset
                continue
            return self._json(response, missing_ok)
        return None  # pragma: no cover

    def _json(self, response: httpx.Response, missing_ok: bool) -> Any:
        status = response.status_code
        if status == 404 and missing_ok:
            return None
        if status in (401, 403):
            raise SourceUnreachable("ListenBrainz refused the token. Copy it again from your ListenBrainz settings.",
                                    details={"reason": "unauthorized", "status": status})  # fmt: skip
        if not 200 <= status < 300:
            raise SourceUnreachable(f"ListenBrainz answered with HTTP {status}.",
                                    details={"reason": "http_status", "status": status})  # fmt: skip
        try:
            return response.json()
        except ValueError:
            raise SourceUnreachable(
                "ListenBrainz's answer isn't JSON.", details={"reason": "malformed"}
            ) from None


def _user_path(name: str) -> str:
    return quote(name, safe="")


def _listens_payload(data: Any) -> tuple[list[Any], dict[str, Any]]:
    payload = _dict(_dict(data).get("payload"))
    listens = payload.get("listens")
    return (listens if isinstance(listens, list) else []), payload


def _api_listens(api: _Api, name: str, cursor: dict[str, Any] | None, *, stop_at: int | None = None,
                 source_user_id: str = "") -> Iterator[Page]:  # fmt: skip
    """Listens from the newest back (see the module docstring); ``stop_at`` (a ``min_ts``) ends at that listen."""
    state = dict(cursor or {})
    if "max_ts" not in state:
        total = None
        if stop_at is None:
            count = api.get(f"user/{_user_path(name)}/listen-count", missing_ok=True)
            if count is None:
                raise NotSupported(
                    f"ListenBrainz has no user named {name}.", details={"reason": "unknown_user"}
                )
            total = hc.to_int(_dict(_dict(count).get("payload")).get("count"))
        state = {"max_ts": int(time.time()) + 1, "newest": None, "seen": [], "total": total}
        # an empty first page fixes the window (a resumed page is the same page)
        yield Page(records=[], cursor=state, total=total)
    while True:
        max_ts = int(state["max_ts"])
        data = api.get(f"user/{_user_path(name)}/listens", {"count": LISTENS_PER_REQUEST, "max_ts": max_ts},
                       missing_ok=True)  # fmt: skip
        if data is None:
            raise NotSupported(f"ListenBrainz has no user named {name}.", details={"reason": "unknown_user"})
        listens, _payload = _listens_payload(data)
        seen = set(state.get("seen") or [])
        newest = state.get("newest")
        records: list[Any] = []
        oldest: int | None = None
        at_oldest: list[str] = []
        reached_stop = False
        for item in listens:
            record = listen(item, source_user_id)
            ts = int(record.started_at.timestamp()) if isinstance(record, rec.ListenRecord) else None
            if ts is None and isinstance(item, dict):
                parsed = _time(item.get("listened_at"))
                ts = int(parsed.timestamp()) if parsed is not None else None
            if ts is not None:
                if stop_at is not None and ts <= stop_at:
                    reached_stop = True
                    continue
                if oldest is None or ts < oldest:
                    oldest, at_oldest = ts, []
                if ts == oldest:
                    at_oldest.append(
                        rec.record_key(record) if not isinstance(record, BaseException) else str(ts)
                    )
                if (ts == max_ts - 1 and seen and not isinstance(record, BaseException)
                        and rec.record_key(record) in seen):  # fmt: skip
                    continue  # given on the previous page already
                if newest is None or ts > newest:
                    newest = ts
            records.append(record)
        full_page = len(listens) >= LISTENS_PER_REQUEST
        next_state: dict[str, Any] | None = None
        if full_page and not reached_stop and oldest is not None:
            if oldest + 1 < max_ts:
                next_state = {
                    **state,
                    "max_ts": oldest + 1,
                    "newest": newest,
                    "seen": at_oldest[:LISTENS_PER_REQUEST],
                }
            else:  # a whole page within one second (no progress possible): move past it
                next_state = {**state, "max_ts": oldest, "newest": newest, "seen": []}
        checkpoint = {"min_ts": newest} if newest is not None else ({"min_ts": stop_at} if stop_at else None)
        yield Page(records=records, cursor=next_state, total=state.get("total"), checkpoint=checkpoint)
        if next_state is None:
            return
        state = next_state


# --- the adapter ---------------------------------------------------------------------------------------------------


class ListenBrainzAdapter(BaseAdapter):
    id: ClassVar[str] = "listenbrainz"
    name: ClassVar[str] = "ListenBrainz"
    scopes: ClassVar[tuple[Scope, ...]] = ("personal",)
    auth_methods: ClassVar[tuple[str, ...]] = ("username", "token", "upload")
    supported_versions: ClassVar[str | None] = "listenbrainz.org API v1 and export archives"
    categories: ClassVar[dict[str, Support]] = {
        "history": full(incremental=True),
        "favorites": partial("Loved recordings; hated ones are left out."),
        "playlists": partial("Private playlists need your ListenBrainz token."),
    }
    export_formats: ClassVar[tuple[str, ...]] = ("zip", "jsonl", "jspf")
    rate_limit: ClassVar[str | None] = "As the API's rate-limit headers say"
    limitations: ClassVar[tuple[str, ...]] = (
        "Listens don't say how long you listened, so they don't add to your listening time (only to an estimate "
        "labelled as one, from the track's length).",
        "No skips and no ratings: ListenBrainz feedback is love or hate only.",
        "Playlists ListenBrainz generates for you (such as weekly jams) aren't read.",
    )
    requirements: ClassVar[tuple[str, ...]] = (
        "Your ListenBrainz user name, or the export ZIP from your ListenBrainz settings (Export data).",
        "Optional: your ListenBrainz token (settings page), for private playlists.",
    )
    built: ClassVar[bool] = True

    # --- connection and capabilities

    @staticmethod
    def _name(ctx: AdapterContext) -> str | None:
        return hc.text(ctx.source.account_ref, 255)

    def test(self, ctx: AdapterContext) -> ConnectionResult:
        name = self._name(ctx)
        api = _Api(ctx)
        if api.has_token:
            data = _dict(api.get("validate-token"))
            if not data.get("valid"):
                return ConnectionResult(ok=False, detail="ListenBrainz says the token isn't valid. Copy it again from "
                                                         "your ListenBrainz settings page.")  # fmt: skip
            owner = hc.text(data.get("user_name"), 255)
            if name and owner and owner.lower() != name.lower():
                return ConnectionResult(ok=False, detail=f"That token belongs to {owner}, not {name}.")
            name = name or owner
        if not name:
            if ctx.uploads:
                return ConnectionResult(ok=True, version="export archive", installation_id="listenbrainz.org",
                                        account_ref=_export_user(ctx))  # fmt: skip
            return ConnectionResult(ok=False, detail=NO_SOURCE)
        if api.get(f"user/{_user_path(name)}/listen-count", missing_ok=True) is None:
            return ConnectionResult(ok=False, detail=f"ListenBrainz has no user named {name}.")
        return ConnectionResult(
            ok=True, version="API v1", installation_id="listenbrainz.org", account_ref=name
        )

    def capabilities(self, ctx: AdapterContext) -> CapabilityReport:
        report = super().capabilities(ctx)
        name = self._name(ctx)
        token = ctx.credential is not None and ctx.credential.kind == "token" and bool(ctx.credential.secret)
        try:
            members = _member_names(ctx) if ctx.uploads else []
        except UnreadableFile as exc:
            report.notes.append(f"The upload can't be read: {exc.message}")
            members = []
        has_listens = any(_is_listens(m) for m in members)
        has_feedback = any(_is_feedback(m) for m in members)
        has_jspf = any(_is_jspf(m) for m in members)
        if has_listens:
            report.categories["history"] = full(incremental=bool(name))
            if name:
                report.notes.append("Later syncs ask ListenBrainz for the listens newer than the export.")
        elif not name:
            report.categories["history"] = (
                unsupported("The upload has no listens (listens/<year>/<month>.jsonl).")
                if members
                else Support("needs_setup", NO_SOURCE)
            )
        if has_feedback:
            report.categories["favorites"] = partial("Loved recordings; hated ones are left out.")
        elif not name:
            report.categories["favorites"] = (
                unsupported("The upload has no feedback.jsonl.")
                if members
                else Support("needs_setup", NO_SOURCE)
            )
        if has_jspf:
            report.categories["playlists"] = partial("The JSPF playlist files you uploaded.")
        elif name:
            report.categories["playlists"] = partial(PLAYLISTS_ALL if token else PLAYLISTS_PUBLIC)
        else:
            report.categories["playlists"] = (
                unsupported(EXPORT_NO_PLAYLISTS) if members else Support("needs_setup", NO_SOURCE)
            )
        return report

    # --- previews

    def estimate(self, ctx: AdapterContext, category: str, options: dict[str, Any]) -> CategoryEstimate:
        estimate = CategoryEstimate(category=category)
        try:
            if _mode(ctx, category) == "files":
                self._estimate_files(ctx, category, estimate)
            else:
                self._estimate_api(ctx, category, estimate)
        except SourceUnreachable as exc:
            estimate.warnings.append(f"ListenBrainz didn't answer, so the counts are unknown ({exc.message})")
        return estimate

    def _estimate_files(self, ctx: AdapterContext, category: str, estimate: CategoryEstimate) -> None:
        estimate.details["from"] = "export"
        if category == "history":
            estimate.records = _count_lines(ctx)
            estimate.details["counted_as"] = "lines in the export's listen files"
        elif category == "favorites":
            loved = hated = broken = 0

            def parse(name: str, stream: IO[bytes]) -> Iterator[Any]:
                nonlocal loved, hated, broken
                del name
                for item in _lines(stream):
                    if isinstance(item, BaseException) or not isinstance(item, dict):
                        broken += 1
                    elif _score(item) == 1:
                        loved += 1
                    elif _score(item) == -1:
                        hated += 1
                return iter(())

            hc.count_items(ctx, _is_feedback, parse)
            estimate.records = loved
            estimate.details.update({"loved": loved, "hated": hated, "unreadable": broken})
            if hated:
                estimate.warnings.append(f"{hated} hated recording{'s' if hated != 1 else ''} left out.")
        elif category == "playlists":
            estimate.records = hc.count_items(ctx, _is_jspf, _parse_jspf(""))["records"]

    def _estimate_api(self, ctx: AdapterContext, category: str, estimate: CategoryEstimate) -> None:
        name = self._name(ctx)
        if not name:
            raise NotSupported(NO_SOURCE)
        api = _Api(ctx)
        estimate.details["from"] = "api"
        user = _user_path(name)
        if category == "history":
            data = api.get(f"user/{user}/listen-count", missing_ok=True)
            if data is None:
                raise NotSupported(f"ListenBrainz has no user named {name}.")
            estimate.records = hc.to_int(_dict(_dict(data).get("payload")).get("count"))
        elif category == "favorites":
            loved = _dict(
                api.get(f"feedback/user/{user}/get-feedback", {"score": 1, "count": 1}, missing_ok=True)
            )
            hated = _dict(
                api.get(f"feedback/user/{user}/get-feedback", {"score": -1, "count": 1}, missing_ok=True)
            )
            estimate.records = hc.to_int(loved.get("total_count"))
            hated_count = hc.to_int(hated.get("total_count"))
            estimate.details.update({"loved": estimate.records, "hated": hated_count})
            if hated_count:
                estimate.warnings.append(
                    f"{hated_count} hated recording{'s' if hated_count != 1 else ''} left out."
                )
        elif category == "playlists":
            data = _dict(api.get(f"user/{user}/playlists", {"count": 1, "offset": 0}, missing_ok=True))
            estimate.records = hc.to_int(data.get("playlist_count"))
            if not api.has_token:
                estimate.warnings.append(PLAYLISTS_PUBLIC)

    # --- records

    def iter_records(self, ctx: AdapterContext, category: str, cursor: dict[str, Any] | None, *,
                     source_user_id: str = "") -> Iterator[Page]:  # fmt: skip
        if category not in self.categories:
            raise NotSupported(
                f"ListenBrainz doesn't offer {category}.", details={"feature": f"listenbrainz:{category}"}
            )
        if _mode(ctx, category) == "files":
            yield from self._files(ctx, category, cursor, source_user_id)
            return
        name = self._name(ctx)
        if not name:
            raise NotSupported(NO_SOURCE)
        api = _Api(ctx)
        if category == "history":
            yield from _api_listens(api, name, cursor, source_user_id=source_user_id)
        elif category == "favorites":
            yield from self._api_favorites(api, name, cursor, source_user_id)
        else:
            yield from self._api_playlists(api, name, cursor, source_user_id)

    def changes_since(self, ctx: AdapterContext, category: str, checkpoint: dict[str, Any] | None, *,
                      source_user_id: str = "") -> Iterator[Page]:  # fmt: skip
        name = self._name(ctx)
        min_ts = hc.to_int((checkpoint or {}).get("min_ts"))
        if category != "history" or not name or min_ts is None:
            yield from super().changes_since(ctx, category, checkpoint, source_user_id=source_user_id)
            return
        api = _Api(ctx)
        data = api.get(f"user/{_user_path(name)}/listens", {"count": LISTENS_PER_REQUEST, "min_ts": min_ts},
                       missing_ok=True)  # fmt: skip
        if data is None:
            raise NotSupported(f"ListenBrainz has no user named {name}.", details={"reason": "unknown_user"})
        listens, _payload = _listens_payload(data)
        if len(listens) < LISTENS_PER_REQUEST:  # everything new fits in one answer
            records = [listen(item, source_user_id) for item in listens]
            records = [r for r in records
                       if not isinstance(r, rec.ListenRecord) or int(r.started_at.timestamp()) > min_ts]  # fmt: skip
            newest = max((int(r.started_at.timestamp()) for r in records if isinstance(r, rec.ListenRecord)),
                         default=min_ts)  # fmt: skip
            yield Page(records=records, cursor=None, checkpoint={"min_ts": max(newest, min_ts)})
            return
        yield from _api_listens(api, name, None, stop_at=min_ts, source_user_id=source_user_id)

    def _files(self, ctx: AdapterContext, category: str, cursor: dict[str, Any] | None,
               source_user_id: str) -> Iterator[Page]:  # fmt: skip
        if category == "history":
            newest = hc.to_int((cursor or {}).get("newest"))
            for page in hc.walk_files(ctx, cursor, _is_listens, _parse_listens(source_user_id)):
                for record in page.records:
                    if isinstance(record, rec.ListenRecord):
                        ts = int(record.started_at.timestamp())
                        newest = ts if newest is None or ts > newest else newest
                if page.cursor is not None:
                    page.cursor = {**page.cursor, "newest": newest}
                page.checkpoint = {"min_ts": newest} if newest is not None else None
                yield page
        elif category == "favorites":
            yield from hc.walk_files(ctx, cursor, _is_feedback, _parse_feedback(source_user_id))
        else:
            yield from hc.walk_files(ctx, cursor, _is_jspf, _parse_jspf(source_user_id), page_size=50)

    @staticmethod
    def _api_favorites(api: _Api, name: str, cursor: dict[str, Any] | None,
                       source_user_id: str) -> Iterator[Page]:  # fmt: skip
        offset = int((cursor or {}).get("offset", 0))
        while True:
            data = _dict(api.get(f"feedback/user/{_user_path(name)}/get-feedback",
                                 {"score": 1, "count": FEEDBACK_PER_REQUEST, "offset": offset, "metadata": "true"},
                                 missing_ok=True))  # fmt: skip
            items: list[Any] = data["feedback"] if isinstance(data.get("feedback"), list) else []
            total = hc.to_int(data.get("total_count"))
            records = [r for r in (favorite(i, source_user_id) for i in items) if r is not None]
            offset += len(items)
            more = bool(items) and (total is None or offset < total)
            yield Page(records=records, cursor={"offset": offset} if more else None, total=total)
            if not more:
                return

    @staticmethod
    def _api_playlists(api: _Api, name: str, cursor: dict[str, Any] | None,
                       source_user_id: str) -> Iterator[Page]:  # fmt: skip
        offset = int((cursor or {}).get("offset", 0))
        while True:
            data = _dict(api.get(f"user/{_user_path(name)}/playlists",
                                 {"count": PLAYLISTS_PER_PAGE, "offset": offset}, missing_ok=True))  # fmt: skip
            entries: list[Any] = data["playlists"] if isinstance(data.get("playlists"), list) else []
            total = hc.to_int(data.get("playlist_count"))
            records: list[Any] = []
            for entry in entries:
                listed = _dict(_dict(entry).get("playlist"))
                identifier = hc.mbid(listed.get("identifier"))
                if not identifier:
                    records.append(UnreadableFile("A playlist without an id was left out.",
                                                  details={"reason": "malformed"}))  # fmt: skip
                    continue
                full_doc = api.get(f"playlist/{identifier}", missing_ok=True)
                if full_doc is None:
                    records.append(UnreadableFile("A playlist was deleted while it was being read.",
                                                  details={"reason": "gone"}))  # fmt: skip
                    continue
                records.append(playlist(full_doc, source_user_id))
            offset += len(entries)
            more = bool(entries) and (total is None or offset < total)
            yield Page(records=records, cursor={"offset": offset} if more else None, total=total)
            if not more:
                return


ADAPTERS = (ListenBrainzAdapter(),)
