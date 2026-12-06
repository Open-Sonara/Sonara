"""Plex Media Server (``plex``; builder MS, decisions §13, research §2).

**Access.** Plex's documented server API (``X-Plex-Pms-Api-Version: 1.0.0``, the first documented version, served by
Plex Media Server 1.41.9 and later), the token in ``X-Plex-Token`` with a ``X-Plex-Client-Identifier`` per source.
The token comes from Plex's PIN sign-in (:func:`start_pin` / :func:`check_pin`: ``POST plex.tv/api/v2/pins``, the
person approves at ``app.plex.tv/auth``, Sonara reads the legacy token from ``GET plex.tv/api/v2/pins/<id>`` and stores
it encrypted; it is never shown) or is pasted as the source's ``token`` credential. JWT device tokens aren't built.

**Read-only.** Only ``GET`` on :data:`READ_PATHS` (``/identity``, ``/library/sections``, ``/playlists``,
``/status/sessions/history/all``); never ``/:/rate``, ``/:/scrobble``, playlist changes or anything else.

**Data.** ``/identity``'s ``machineIdentifier`` is the installation id. Music sections (``type=artist``) with their
folders (for path mappings); tracks (``type=10``) paged with ``X-Plex-Container-Start``/``-Size``, with the file path
of their first part (``Media/Part/file``, translated by the path mappings), ``Guid`` ids kept as hints (Plex doesn't
document which MusicBrainz id a track's ``mbid://`` is, so it isn't used as a recording id). Ordinary playlists in
order (``playlistItemID`` keeps intentional duplicates apart; folders aren't read: the documented API doesn't say which
folder a playlist is in); smart playlists as their current tracks (the rule is a filter only that server
understands). ``userRating`` 0-10, ``viewCount`` and ``lastViewedAt`` as play counts, all for the signed-in account
only. **History** from ``/status/sessions/history/all`` (``viewedAt``, ``accountID``; oldest first, so ``viewedAt>=``
resumes incremental runs): an administrator's token sees every account's plays, so history is always read per Plex
account id, mapped by an administrator (the documented API names no accounts: Sonara shows the ids).

Source settings (non-secret): ``libraries`` (section keys), ``account_id`` (the Plex account id this connection
signed in as, as its play history shows it).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from typing import Any, ClassVar
from urllib.parse import urlencode

from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.models import MigrationSource, User
from sonara.services import audit
from sonara.services.migrate import credentials
from sonara.services.migrate import http as mhttp
from sonara.services.migrate import records as rec
from sonara.services.migrate.adapters.base import (
    AdapterContext,
    BaseAdapter,
    CapabilityReport,
    CategoryEstimate,
    ConnectionResult,
    Media,
    Page,
    Scope,
    Support,
    full,
    partial,
)
from sonara.services.migrate.adapters.server_common import (
    PAGE_SIZE,
    allow,
    area,
    declared,
    failure,
    names,
    parse_time,
    positive,
    require_credential,
    require_http,
    run_marker,
    selected_libraries,
    setting,
    stable_id,
    to_int,
    version_tuple,
)
from sonara.services.migrate.base import SourceUnreachable

API_VERSION = "1.0.0"
MIN_VERSION = (1, 41, 9)
PRODUCT = "Sonara"
PLEX_TV = "https://plex.tv/api/v2"
AUTH_APP = "https://app.plex.tv/auth#"
TRACK, PLAYLIST = 10, 15
READ_PATHS = (
    "identity",
    "library/sections/all",
    "library/sections/",  # library/sections/<key>/all
    "playlists",
    "playlists/",  # playlists/<ratingKey>/items
    "status/sessions/history/all",
)
HISTORY_SCAN_MAX = 20_000
PIN_TTL = timedelta(minutes=15)
_PIN_KEY = "sonara:migration:plexpin:"
NOT_PLEX = "This address doesn't answer like a Plex Media Server (check the address and port, usually 32400)."
OTHER_ACCOUNT = (
    "Plex shows each account's {what} only to that account: add a Plex source signed in as account {user} to "
    "import them."
)
NO_ACCOUNT = (
    "Plex's play history holds every account's plays when you sign in as the server's owner: set which Plex account "
    "this connection signed in as (the source's account id), or map the Plex accounts, to import history."
)


def client_identifier(source: MigrationSource) -> str:
    """The ``X-Plex-Client-Identifier`` Sonara uses for a source (stable, not the installation's own id)."""
    return "sonara-" + hashlib.sha256(f"plex:{source.id}".encode()).hexdigest()[:24]


def _headers(ctx: AdapterContext, *, start: int | None = None, size: int | None = None) -> dict[str, str]:
    headers = {"X-Plex-Token": require_credential(ctx).secret, "X-Plex-Client-Identifier": client_identifier(ctx.source),
               "X-Plex-Product": PRODUCT, "X-Plex-Pms-Api-Version": API_VERSION}  # fmt: skip
    if start is not None:
        headers["X-Plex-Container-Start"], headers["X-Plex-Container-Size"] = str(start), str(size or 0)
    return headers


def get(ctx: AdapterContext, path: str, params: list[tuple[str, Any]] | None = None, *, start: int | None = None,
        size: int | None = None) -> dict[str, Any]:  # fmt: skip
    """``GET`` a read-only path; the answer's ``MediaContainer``."""
    allow(
        next((p for p in READ_PATHS if path == p or (p.endswith("/") and path.startswith(p))), path),
        READ_PATHS,
    )
    http = require_http(ctx)
    try:
        data = http.get_json(path, params=params, headers=_headers(ctx, start=start, size=size))
    except SourceUnreachable as exc:
        details = exc.details or {}
        if details.get("status") == 498:
            raise SourceUnreachable("The Plex sign-in expired: sign in with Plex again.",
                                    details={"reason": "unauthorized", "status": 498}) from None  # fmt: skip
        if details.get("reason") == "malformed" or (
            path == "identity" and details.get("reason") == "http_status"
        ):
            raise SourceUnreachable(NOT_PLEX, details={"reason": "wrong_product"}) from None
        raise
    container = data.get("MediaContainer") if isinstance(data, dict) else None
    if not isinstance(container, dict):
        raise SourceUnreachable(NOT_PLEX, details={"reason": "wrong_product"})
    return container


def _items(container: dict[str, Any], key: str = "Metadata") -> list[dict[str, Any]]:
    return [m for m in container.get(key) or [] if isinstance(m, dict)]


def _first(values: Any) -> dict[str, Any]:
    return values[0] if isinstance(values, list) and values and isinstance(values[0], dict) else {}


def track(item: dict[str, Any]) -> rec.TrackRecord | None:
    """A Plex track (metadata type 10) as a :class:`TrackRecord` (``source_id`` its ``ratingKey``)."""
    if str(item.get("type") or "track") != "track" or item.get("ratingKey") is None:
        return None
    media = _first(item.get("Media"))
    part = _first(media.get("Part"))
    guids = [str(g.get("id")) for g in item.get("Guid") or [] if isinstance(g, dict) and g.get("id")][:10]
    extra: dict[str, Any] = {k: v for k, v in (("plex_guid", item.get("guid")), ("guids", guids),
                                               ("audio_codec", media.get("audioCodec")),
                                               ("bitrate", media.get("bitrate"))) if v}  # fmt: skip
    return rec.TrackRecord(
        source_id=rec.source_key(item["ratingKey"]), title=rec.text(item.get("title")),
        artists=names([item.get("originalTitle") or item.get("grandparentTitle")]),
        album=rec.text(item.get("parentTitle")), album_artist=rec.text(item.get("grandparentTitle"), rec.NAME_MAX),
        track_number=positive(item.get("index")), disc_number=positive(item.get("parentIndex")),
        duration_ms=positive(item.get("duration")), year=positive(item.get("parentYear") or item.get("year")),
        path=rec.text(part.get("file"), rec.PATH_MAX), size_bytes=positive(part.get("size")),
        genres=names(g.get("tag") for g in item.get("Genre") or [] if isinstance(g, dict)),
        added_at=parse_time(item.get("addedAt")), extra=extra,
    )  # fmt: skip


class PlexAdapter(BaseAdapter):
    id: ClassVar[str] = "plex"
    name: ClassVar[str] = "Plex Media Server"
    scopes: ClassVar[tuple[Scope, ...]] = ("server",)
    auth_methods: ClassVar[tuple[str, ...]] = ("plex_pin", "token")
    supported_versions: ClassVar[str | None] = "Plex Media Server 1.41.9 and later (Plex's documented API)"
    categories: ClassVar[dict[str, Support]] = {
        "users": partial(
            "Plex's documented API shows account ids only: you map each one to a Sonara account."
        ),
        "library": full(),
        "media": partial("Files are adopted from the folders Plex reads, through path mappings."),
        "playlists": partial("Ordinary playlists in order; playlist folders aren't read."),
        "smart_playlists": partial(
            "Smart playlists come as their current tracks: their rules only work on that Plex server."
        ),
        "ratings": partial("The signed-in account's ratings; other accounts' need their own connection."),
        "play_counts": partial("The signed-in account's play counts and last played."),
        "history": full(incremental=True),
    }
    media: ClassVar[Media] = "paths"
    limitations: ClassVar[tuple[str, ...]] = (
        "Ratings, play counts and playlists are the signed-in account's: other accounts need their own connection.",
        "Plex's documented API names no accounts: history is mapped by Plex account id.",
        "Playlist folders aren't read, and smart playlists come as their current tracks.",
        "No skip counts.",
    )
    requirements: ClassVar[tuple[str, ...]] = (
        "The Plex server's address (usually port 32400) and a Plex sign-in (or a Plex token).",
    )

    # --- connection -------------------------------------------------------------------------------------------

    def _identity(self, ctx: AdapterContext) -> tuple[str, str]:
        container = get(ctx, "identity")
        machine, version = container.get("machineIdentifier"), container.get("version")
        if not machine or not version:
            raise SourceUnreachable(NOT_PLEX, details={"reason": "wrong_product"})
        return str(machine)[:128], str(version)[:60]

    def test(self, ctx: AdapterContext) -> ConnectionResult:
        machine, version = self._identity(ctx)
        label = f"Plex Media Server {version}"
        if version_tuple(version) < MIN_VERSION:
            return ConnectionResult(ok=False, version=label, installation_id=machine,
                                    detail=f"{label} is older than 1.41.9, the first version with Plex's documented "
                                           "API: update Plex Media Server.")  # fmt: skip
        sections = self._sections(ctx)
        return ConnectionResult(ok=True, version=label, installation_id=machine,
                                account_ref=setting(ctx.source, "account_id"),
                                detail=f"Connected to {label}: {len(sections)} music librar"
                                       f"{'y' if len(sections) == 1 else 'ies'}.")  # fmt: skip

    def detect_version(self, ctx: AdapterContext) -> str | None:
        return f"Plex Media Server {self._identity(ctx)[1]}"

    def _sections(self, ctx: AdapterContext) -> list[dict[str, Any]]:
        return [d for d in _items(get(ctx, "library/sections/all"), "Directory")
                if d.get("type") == "artist" and d.get("key") is not None]  # fmt: skip

    def _chosen_sections(self, ctx: AdapterContext) -> list[dict[str, Any]]:
        sections = self._sections(ctx)
        chosen = set(selected_libraries(ctx.source))
        return [s for s in sections if not chosen or str(s["key"]) in chosen]

    def _count(self, ctx: AdapterContext, section: Any) -> int | None:
        container = get(ctx, f"library/sections/{section}/all", [("type", TRACK)], start=0, size=0)
        return to_int(container.get("totalSize"))

    def discover_libraries(self, ctx: AdapterContext) -> list[Any]:
        return [rec.LibraryRecord(source_id=rec.source_key(s["key"]), name=rec.text(s.get("title"), rec.NAME_MAX)
                                  or f"Library {s['key']}", kind="music",
                                  paths=[str(loc.get("path"))[:rec.PATH_MAX] for loc in s.get("Location") or []
                                         if isinstance(loc, dict) and loc.get("path")],
                                  item_count=self._count(ctx, s["key"]))
                for s in self._sections(ctx)]  # fmt: skip

    def discover_users(self, ctx: AdapterContext) -> list[Any]:
        """Plex account ids seen in the play history (newest plays first, at most :data:`HISTORY_SCAN_MAX`), plus the
        connection's own account id when set. The documented API has no account list or names."""
        found: list[str] = []
        own = setting(ctx.source, "account_id")
        if own:
            found.append(own)
        start = 0
        while start < HISTORY_SCAN_MAX:
            try:
                container = get(ctx, "status/sessions/history/all", [("sort", "viewedAt:desc")], start=start,
                                size=PAGE_SIZE)  # fmt: skip
            except SourceUnreachable as exc:
                if (exc.details or {}).get("status") in (401, 403) and start == 0:
                    break
                raise
            items = _items(container)
            for item in items:
                account = str(item.get("accountID") or "").strip()
                if account and account not in found:
                    found.append(account)
            if len(items) < PAGE_SIZE:
                break
            start += PAGE_SIZE
        return [rec.UserRecord(source_user_id=rec.source_key(a), name=f"Plex account {a}",
                               display_name="This connection's account" if a == own else None) for a in found]  # fmt: skip

    def user_access(self, ctx: AdapterContext, users: list[rec.UserRecord],
                    report: CapabilityReport) -> dict[str, dict[str, str]]:  # fmt: skip
        own = setting(ctx.source, "account_id")
        out: dict[str, dict[str, str]] = {}
        for user in users:
            levels = {"history": report.get("history").level}
            for category in ("playlists", "smart_playlists", "ratings", "play_counts"):
                level = report.get(category).level
                levels[category] = level if user.source_user_id == own or not Support(level).runnable() \
                    else "needs_permission"  # fmt: skip
            out[user.source_user_id] = levels
        return out

    # --- capabilities ----------------------------------------------------------------------------------------

    def capabilities(self, ctx: AdapterContext) -> CapabilityReport:
        machine, version = self._identity(ctx)
        report = declared(self.id, f"Plex Media Server {version}", self.categories)
        del machine
        if version_tuple(version) < MIN_VERSION:
            for category in list(report.categories):
                report.narrow(category, Support("unsupported", "Plex Media Server is older than 1.41.9 (no documented "
                                                               "API)."))  # fmt: skip
            return report
        sections = self._chosen_sections(ctx)
        sample: list[dict[str, Any]] = []
        if sections:
            sample = _items(get(ctx, f"library/sections/{sections[0]['key']}/all", [("type", TRACK)], start=0,
                                size=20))  # fmt: skip
        if sample and not any(_first(_first(i.get("Media")).get("Part")).get("file") for i in sample):
            report.narrow("media", Support("needs_setup", "Plex doesn't report the tracks' file paths to this "
                                                          "account."))  # fmt: skip
        accounts: set[str] = set()
        try:
            history = get(ctx, "status/sessions/history/all", [("sort", "viewedAt:desc")], start=0, size=200)
            accounts = {str(i.get("accountID")) for i in _items(history) if i.get("accountID") is not None}
        except SourceUnreachable as exc:
            if (exc.details or {}).get("status") not in (401, 403):
                raise
            report.narrow(
                "history", Support("needs_permission", "This Plex account can't read the play history.")
            )
        if not setting(ctx.source, "account_id"):
            report.notes.append(NO_ACCOUNT)
        if len(accounts) > 1:
            report.notes.append(f"The play history holds {len(accounts)} or more Plex accounts' plays: map each "
                                "account id to a Sonara account.")  # fmt: skip
        report.areas = {
            "libraries": area("full", None) if sections else area("unknown", "No music library is selected or found."),
            "users": report.get("users"),
            "media_files": report.get("media"),
            "playlists": area("partial", "Ordinary playlists in order with duplicates; smart ones as their current "
                                         "tracks; no folders."),
            "favorites": area("unsupported", "Plex has no favorites apart from ratings."),
            "history": report.get("history"),
            "ratings": area("partial", "Ratings 0-10 (two per star), the signed-in account's only."),
            "collections": area("unsupported", "Plex collections aren't imported."),
            "monitoring": area("unsupported", "Plex doesn't monitor artists or releases."),
            "incremental": area("partial", "History continues from the last play imported; the library, ratings and "
                                           "play counts are read again in full.", True),
            "export_limits": area("full", None),
            "required_permissions": area("partial", "The server owner's sign-in sees every account's play history; "
                                                    "ratings, play counts and playlists are each account's own."),
        }  # fmt: skip
        return report

    # --- records ---------------------------------------------------------------------------------------------

    def _own(self, ctx: AdapterContext, user: str) -> bool:
        return not user or user == setting(ctx.source, "account_id")

    def iter_records(self, ctx: AdapterContext, category: str, cursor: dict[str, Any] | None, *,
                     source_user_id: str = "") -> Iterator[Page]:  # fmt: skip
        user = source_user_id
        if category == "users":
            yield Page(records=self.discover_users(ctx))
            return
        if category in ("library", "media"):
            yield from self._track_pages(ctx, cursor, lambda t, _i, _at: t)
            return
        what = {"playlists": "playlists", "smart_playlists": "smart playlists", "ratings": "ratings",
                "play_counts": "play counts"}  # fmt: skip
        if category in what and not self._own(ctx, user):
            yield Page(records=[failure(OTHER_ACCOUNT.format(what=what[category], user=user))])
            return
        if category == "ratings":
            yield from self._track_pages(ctx, cursor, lambda t, i, _at: self._rating(t, i, user))
        elif category == "play_counts":
            yield from self._track_pages(ctx, cursor, lambda t, i, at: self._aggregate(t, i, user, at))
        elif category in ("playlists", "smart_playlists"):
            yield from self._playlist_pages(ctx, user, cursor, smart=category == "smart_playlists")
        elif category == "history":
            yield from self._history(ctx, user, cursor, since=None)
        else:
            yield from super().iter_records(ctx, category, cursor, source_user_id=source_user_id)

    def changes_since(self, ctx: AdapterContext, category: str, checkpoint: dict[str, Any] | None, *,
                      source_user_id: str = "") -> Iterator[Page]:  # fmt: skip
        if category != "history" or not checkpoint or to_int(checkpoint.get("viewed_at")) is None:
            yield from super().changes_since(ctx, category, checkpoint, source_user_id=source_user_id)
            return
        yield from self._history(ctx, source_user_id, None, since=to_int(checkpoint.get("viewed_at")))

    def _track_pages(self, ctx: AdapterContext, cursor: dict[str, Any] | None,
                     convert: Callable[[rec.TrackRecord, dict[str, Any], datetime], Any]) -> Iterator[Page]:  # fmt: skip
        sections = self._chosen_sections(ctx)
        state = dict(cursor or {})
        index, start = int(state.get("section", 0)), int(state.get("start", 0))
        started = state.get("started") or run_marker()
        as_of = parse_time(started) or utcnow()
        while index < len(sections):
            key = sections[index]["key"]
            container = get(ctx, f"library/sections/{key}/all", [("type", TRACK), ("includeGuids", 1)],
                            start=start, size=PAGE_SIZE)  # fmt: skip
            items = _items(container)
            total = to_int(container.get("totalSize"))
            more = start + len(items) < total if total is not None else len(items) >= PAGE_SIZE
            if items and more:
                following: dict[str, Any] | None = {
                    "section": index,
                    "start": start + len(items),
                    "started": started,
                }
            elif index + 1 < len(sections):
                following = {"section": index + 1, "start": 0, "started": started}
            else:
                following = None
            out = []
            for item in items:
                found = track(item)
                converted = convert(found, item, as_of) if found is not None else None
                if converted is not None:
                    out.append(converted)
            yield Page(records=out, cursor=following, total=total)
            if following is None:
                return
            index, start = int(following["section"]), int(following["start"])

    @staticmethod
    def _rating(found: rec.TrackRecord, item: dict[str, Any], user: str) -> rec.RatingRecord | None:
        try:
            value = float(item.get("userRating") or 0)
        except (TypeError, ValueError):
            return None
        if not 0 < value <= 10:
            return None
        return rec.RatingRecord(source_id=stable_id("track", found.source_id), value=value, scale_max=10.0,
                                scale_min=0.0, kind="track", source_user_id=user, track=found,
                                created_at=parse_time(item.get("lastRatedAt")))  # fmt: skip

    @staticmethod
    def _aggregate(found: rec.TrackRecord, item: dict[str, Any], user: str, as_of: datetime
                   ) -> rec.AggregateRecord | None:  # fmt: skip
        plays = to_int(item.get("viewCount")) or 0
        last = parse_time(item.get("lastViewedAt"))
        if plays <= 0 and last is None:
            return None
        return rec.AggregateRecord(source_key=stable_id("track", found.source_id), track=found, as_of=as_of,
                                   source_user_id=user, play_count=max(plays, 0), last_played_at=last)  # fmt: skip

    def _playlists(self, ctx: AdapterContext, *, smart: bool) -> list[dict[str, Any]]:
        listed: list[dict[str, Any]] = []
        start = 0
        while True:
            container = get(ctx, "playlists", [("playlistType", "audio"), ("type", PLAYLIST)], start=start,
                            size=PAGE_SIZE)  # fmt: skip
            items = _items(container)
            listed += items
            if len(items) < PAGE_SIZE:
                break
            start += len(items)
        chosen = [p for p in listed if p.get("ratingKey") is not None and str(p.get("playlistType") or "audio") ==
                  "audio" and bool(to_int(p.get("smart")) or p.get("smart") is True) == smart]  # fmt: skip
        return sorted(chosen, key=lambda p: str(p["ratingKey"]))

    def _playlist_items(self, ctx: AdapterContext, key: Any) -> list[rec.PlaylistItem]:
        items: list[rec.PlaylistItem] = []
        start = 0
        while True:
            container = get(ctx, f"playlists/{key}/items", start=start, size=PAGE_SIZE)
            page = _items(container)
            for entry in page:
                found = track(entry)
                if found is None:
                    continue
                if entry.get("playlistItemID") is not None:
                    found.extra["playlist_item_id"] = str(entry["playlistItemID"])
                items.append(rec.PlaylistItem(track=found, position=len(items)))
            total = to_int(container.get("totalSize"))
            start += len(page)
            if (
                not page
                or (total is not None and start >= total)
                or (total is None and len(page) < PAGE_SIZE)
            ):
                return items

    def _playlist_pages(self, ctx: AdapterContext, user: str, cursor: dict[str, Any] | None, *,
                        smart: bool) -> Iterator[Page]:  # fmt: skip
        listed = self._playlists(ctx, smart=smart)
        index = int((cursor or {}).get("index", 0))
        while index < len(listed):
            item = listed[index]
            items = self._playlist_items(ctx, item["ratingKey"])
            name = rec.text(item.get("title"), rec.NAME_MAX) or f"Playlist {item['ratingKey']}"
            record: Any
            if smart:
                content = rec.text(item.get("content"), 2000)
                record = rec.SmartPlaylistRecord(source_id=rec.source_key(item["ratingKey"]), name=name,
                                                 source_user_id=user, format="unknown", rules=None,
                                                 rules_text=f"Plex rule (works only on that server): {content}"
                                                 if content else None, items=items,
                                                 created_at=parse_time(item.get("addedAt")))  # fmt: skip
            else:
                record = rec.PlaylistRecord(source_id=rec.source_key(item["ratingKey"]), name=name,
                                            source_user_id=user, description=rec.text(item.get("summary"),
                                                                                      rec.DESCRIPTION_MAX),
                                            items=items, visibility="private",
                                            created_at=parse_time(item.get("addedAt")),
                                            updated_at=parse_time(item.get("updatedAt")))  # fmt: skip
            following = {"index": index + 1} if index + 1 < len(listed) else None
            yield Page(records=[record], cursor=following, total=len(listed))
            index += 1

    def _account(self, ctx: AdapterContext, user: str) -> str | None:
        return user or setting(ctx.source, "account_id")

    def _history(self, ctx: AdapterContext, user: str, cursor: dict[str, Any] | None, *,
                 since: int | None) -> Iterator[Page]:  # fmt: skip
        account = self._account(ctx, user)
        if not account:
            yield Page(records=[failure(NO_ACCOUNT)])
            return
        chosen = set(selected_libraries(ctx.source))
        params: list[tuple[str, Any]] = [("sort", "viewedAt:asc"), ("accountID", account)]
        if since is not None:
            params.append(("viewedAt>", since))  # sent as viewedAt>=<epoch seconds>
        if len(chosen) == 1:
            params.append(("librarySectionID", next(iter(chosen))))
        state = dict(cursor or {})
        start = int(state.get("start", 0))
        high = to_int(state.get("high")) or since
        while True:
            container = get(ctx, "status/sessions/history/all", params, start=start, size=PAGE_SIZE)
            items = _items(container)
            out: list[Any] = []
            for item in items:
                viewed = to_int(item.get("viewedAt"))
                if viewed is not None:
                    high = max(high or 0, viewed)
                if str(item.get("type") or "") != "track" or (chosen and len(chosen) > 1 and
                                                              str(item.get("librarySectionID")) not in chosen):  # fmt: skip
                    continue
                listen = self._listen(item, user)
                if listen is not None:
                    out.append(listen)
            total = to_int(container.get("totalSize"))
            more = bool(items) and (
                start + len(items) < total if total is not None else len(items) >= PAGE_SIZE
            )
            following = {"start": start + len(items), "high": high} if more else None
            yield Page(records=out, cursor=following, total=total,
                       checkpoint={"viewed_at": high} if high is not None else None)  # fmt: skip
            if following is None:
                return
            start += len(items)

    @staticmethod
    def _listen(item: dict[str, Any], user: str) -> rec.ListenRecord | Exception | None:
        started = parse_time(item.get("viewedAt"))
        if started is None or item.get("ratingKey") is None:
            return failure("A Plex history entry has no time or recording.")
        found = rec.TrackRecord(source_id=rec.source_key(item["ratingKey"]), title=rec.text(item.get("title")),
                                artists=names([item.get("originalTitle") or item.get("grandparentTitle")]),
                                album=rec.text(item.get("parentTitle")),
                                album_artist=rec.text(item.get("grandparentTitle"), rec.NAME_MAX))  # fmt: skip
        key = item.get("historyKey") or f"{item['ratingKey']}@{item.get('viewedAt')}"
        return rec.ListenRecord(source_event_id=rec.source_key(key)[:255], started_at=started, track=found,
                                source_user_id=user, time_precision="second", played_ms=None, counted=True)  # fmt: skip

    # --- previews --------------------------------------------------------------------------------------------

    def estimate(self, ctx: AdapterContext, category: str, options: dict[str, Any]) -> CategoryEstimate:
        if category in ("library", "media"):
            counts = [self._count(ctx, s["key"]) for s in self._chosen_sections(ctx)]
            known = None if any(c is None for c in counts) else sum(c or 0 for c in counts)
            return CategoryEstimate(category=category, records=known)
        if category in ("playlists", "smart_playlists"):
            listed = self._playlists(ctx, smart=category == "smart_playlists")
            warnings: list[str] = []
            if category == "playlists":
                smart = len(self._playlists(ctx, smart=True))
                if smart:
                    warnings.append(
                        f"{smart} smart playlist(s) come with Smart playlists, as their current tracks."
                    )
            return CategoryEstimate(category=category, records=len(listed), warnings=warnings,
                                    details={"entries": sum(positive(p.get("leafCount")) or 0 for p in listed)})  # fmt: skip
        if category == "history":
            account = setting(ctx.source, "account_id")
            if not account:
                return CategoryEstimate(category=category, warnings=[NO_ACCOUNT])
            container = get(ctx, "status/sessions/history/all", [("accountID", account)], start=0, size=0)
            return CategoryEstimate(category=category, records=to_int(container.get("totalSize")))
        return CategoryEstimate(category=category)


ADAPTERS = (PlexAdapter(),)


# --- Plex sign-in (the PIN flow; plex.tv, public addresses only) ---------------------------------------------------


def _tv(source: MigrationSource) -> mhttp.MigrationHttp:
    return mhttp.MigrationHttp(mhttp.PUBLIC_ONLY, headers={"Accept": "application/json", "X-Plex-Product": PRODUCT,
                                                           "X-Plex-Client-Identifier": client_identifier(source)})  # fmt: skip


def _tv_json(
    client: mhttp.MigrationHttp, method: str, url: str, params: dict[str, Any]
) -> dict[str, Any] | None:
    response = client.request(method, url, params=params)
    if response.status_code == 404:
        return None
    if not 200 <= response.status_code < 300:
        raise SourceUnreachable(f"plex.tv answered with HTTP {response.status_code}.",
                                details={"reason": "http_status", "status": response.status_code})  # fmt: skip
    try:
        data = response.json()
    except ValueError:
        raise SourceUnreachable("plex.tv's answer isn't JSON.", details={"reason": "malformed"}) from None
    return data if isinstance(data, dict) else None


def _require_plex(source: MigrationSource) -> None:
    if source.adapter != PlexAdapter.id:
        raise ValidationFailed({"source": ["a Plex source"]})


def start_pin(db: Session, user: User, source: MigrationSource) -> dict[str, Any]:
    """Start Plex's sign-in for a source: a PIN at plex.tv and the address where the person approves it. Nothing is
    stored until :func:`check_pin` finds the approval."""
    _require_plex(source)
    data = _tv_json(_tv(source), "POST", f"{PLEX_TV}/pins", {"strong": "true"})
    if not data or data.get("id") is None or not data.get("code"):
        raise SourceUnreachable("plex.tv didn't create a sign-in code.", details={"reason": "malformed"})
    pin_id, code = str(data["id"])[:40], str(data["code"])[:200]
    expires = parse_time(data.get("expiresAt")) or utcnow() + PIN_TTL
    get_redis().set(_PIN_KEY + pin_id, json.dumps({"source_id": str(source.id), "user_id": str(user.id),
                                                   "code": code}), ex=int(PIN_TTL.total_seconds()))  # fmt: skip
    query = urlencode(
        {"clientID": client_identifier(source), "code": code, "context[device][product]": PRODUCT}
    )
    return {"pin_id": pin_id, "code": code, "auth_url": f"{AUTH_APP}?{query}", "expires_at": expires}


def check_pin(db: Session, user: User, source: MigrationSource, pin_id: str) -> dict[str, Any]:
    """Whether the person approved the sign-in: ``waiting``, ``expired`` or ``connected`` (the token is stored as the
    source's encrypted credential and never returned)."""
    _require_plex(source)
    raw = get_redis().get(_PIN_KEY + str(pin_id)[:40])
    stored = json.loads(raw) if raw else None
    if not stored or stored.get("source_id") != str(source.id) or stored.get("user_id") != str(user.id):
        raise NotFound("This Plex sign-in expired or belongs to another source. Start again.")
    data = _tv_json(_tv(source), "GET", f"{PLEX_TV}/pins/{str(pin_id)[:40]}", {"code": stored["code"]})
    if data is None:
        get_redis().delete(_PIN_KEY + str(pin_id)[:40])
        return {"state": "expired"}
    token = data.get("authToken")
    if not token:
        return {"state": "waiting"}
    existing = credentials.get(db, source.id)
    credentials.store(db, source, kind="token", secret=str(token), remove_after="never",
                      ca_pem=existing.ca_pem if existing is not None else None)  # fmt: skip
    source.capabilities, source.capabilities_checked_at = {}, None
    if source.state == "disconnected":
        source.state, source.disconnected_at = "active", None
    get_redis().delete(_PIN_KEY + str(pin_id)[:40])
    audit.record(db, "migration.plex_signed_in", actor=user, target_type="migration_source", target_id=source.id,
                 details={"adapter": source.adapter})  # fmt: skip
    db.flush()
    return {"state": "connected"}
