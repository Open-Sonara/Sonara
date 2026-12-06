"""Spotify, connected (``spotify_api``; builder MS, decisions §13, research §6a).

**Access.** The person's existing Spotify connection (the source's ``provider_account_id``, or the owner's
connection), through ``services/spotify.client_for`` (only Spotify's two fixed hosts, tokens refreshed and stored
encrypted there). Reading the library needs the scopes ``user-library-read user-follow-read
user-read-recently-played``, asked for only when the person starts a Spotify migration (incremental consent:
``POST /migration/connections/spotify/authorize``); a connection made for playlist import keeps working and the
categories it can't read yet say "reconnect" (``needs_permission``).

**Read-only.** ``GET`` on :data:`READ_PATHS` only (``/me``, ``/me/tracks``, ``/me/albums``, ``/me/following``,
``/me/playlists``, ``/playlists/<id>/items``, ``/me/player/recently-played``); never the library's ``PUT``/``DELETE``,
playlist changes or playback control.

**Data.** Saved tracks and saved albums with ``added_at`` (favorites), followed artists (follows), playlists in order
with duplicates and local files kept as unmatched slots: tracks only for playlists the person owns or collaborates on
(Spotify serves the others' metadata only, since February 2026), the last 50 plays with ``played_at`` (history; the
data export has the rest), each an individual play. No play counts, ratings or playlist folders (not in the API).

**Limits.** A self-hosted Sonara's Spotify app stays in Development Mode: at most 5 people per client ID, and the app's
owner needs Spotify Premium.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Iterator
from datetime import timedelta
from typing import Any, ClassVar

import httpx
from sqlalchemy import select

from sonara.core.errors import ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import ProviderAccount
from sonara.providers import spotify as provider
from sonara.services.migrate import records as rec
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
from sonara.services.migrate.adapters.server_common import (
    allow,
    area,
    as_dict,
    declared,
    failure,
    isrc,
    names,
    parse_time,
    positive,
)
from sonara.services.migrate.base import SourceUnreachable

READ_PATHS = ("/me", "/me/tracks", "/me/albums", "/me/following", "/me/playlists", "/playlists/{id}/items",
              "/me/player/recently-played")  # fmt: skip
NEEDS = {
    "favorites": "user-library-read",
    "follows": "user-follow-read",
    "history": "user-read-recently-played",
    "playlists": "playlist-read-private",
}
RECONNECT = (
    "Reconnect Spotify from the Migration center to let Sonara read your {what} (Spotify asks you once)."
)
WHAT = {"favorites": "saved tracks and albums", "follows": "followed artists", "history": "recent plays",
        "playlists": "playlists"}  # fmt: skip
NOT_YOURS = "Spotify serves the tracks of a playlist only to its owner and collaborators."
DEV_MODE = (
    "A self-hosted Sonara's Spotify app stays in Spotify's Development Mode: at most 5 people per client ID, and the "
    "app's owner needs Spotify Premium."
)
LAST_50 = "Spotify returns only your last 50 plays: add your Spotify data export for the rest."
SAVED_PAGE, PLAYLIST_PAGE, ITEMS_PAGE = 50, 50, 100
MAX_HISTORY_PAGES = 5


class Refused(Exception):
    """Spotify refused one request (403/404): the caller decides what that means."""

    def __init__(self, status: int) -> None:
        super().__init__(f"HTTP {status}")
        self.status = status


def _account(ctx: AdapterContext) -> ProviderAccount | None:
    """The connection the source reads with: its own ``provider_account_id``, else its owner's Spotify connection."""
    from sonara.services import spotify as service

    row: ProviderAccount | None = None
    if ctx.source.provider_account_id is not None:
        row = ctx.db.get(ProviderAccount, ctx.source.provider_account_id)
    if row is None:
        row = ctx.db.scalar(select(ProviderAccount).where(ProviderAccount.user_id == ctx.source.owner_id,
                                                          ProviderAccount.provider == service.PROVIDER))  # fmt: skip
    if row is None or row.provider != service.PROVIDER or row.user_id != ctx.source.owner_id:
        return None
    return row


def missing_scopes(row: ProviderAccount | None, categories: tuple[str, ...] = tuple(NEEDS)) -> list[str]:
    """The categories a connection can't read yet for want of a scope."""
    granted = set(row.scopes or []) if row is not None else set()
    return [c for c in categories if NEEDS[c] not in granted]


def _client(ctx: AdapterContext) -> tuple[provider.SpotifyClient, uuid.UUID]:
    from sonara.services import spotify as service

    row = _account(ctx)
    if row is None:
        raise SourceUnreachable("Connect your Spotify account first (Settings, Integrations, or the Migration "
                                "center).", details={"reason": "no_credential"})  # fmt: skip
    try:
        return service.client_for(ctx.db, row.user_id), row.user_id
    except ValidationFailed as exc:
        raise SourceUnreachable(exc.message, details={"reason": "unauthorized"}) from None


def call(ctx: AdapterContext, client: provider.SpotifyClient, owner: uuid.UUID, name: str, path: str,
         params: dict[str, Any] | None = None) -> dict[str, Any]:  # fmt: skip
    """One read-only ``GET`` (``name`` is its :data:`READ_PATHS` entry; ``path`` may be a ``next`` URL)."""
    from sonara.services import spotify as service
    from sonara.services.migrate.engine import WaitFor

    allow(name, READ_PATHS)
    try:
        return client.get(path, params)
    except provider.SpotifyAuthError:
        service.mark_broken(owner, "Spotify rejected the connection during a migration.")
        raise SourceUnreachable("Spotify rejected the connection: reconnect Spotify.",
                                details={"reason": "unauthorized"}) from None  # fmt: skip
    except provider.SpotifyError as exc:
        if exc.status == 429:
            retry = max(5, min(int(exc.retry_after or 30), 3600))
            raise WaitFor("source", retry_at=utcnow() + timedelta(seconds=retry),
                          detail="Spotify asked Sonara to slow down.") from None  # fmt: skip
        if exc.status in (403, 404):
            raise Refused(exc.status) from None
        raise SourceUnreachable(f"Spotify answered with HTTP {exc.status}.",
                                details={"reason": "http_status", "status": exc.status}) from None  # fmt: skip
    except httpx.HTTPError as exc:
        raise SourceUnreachable(f"Couldn't reach Spotify ({exc.__class__.__name__}).",
                                details={"reason": "connect"}) from None  # fmt: skip


def track(data: Any, *, local_key: str | None = None) -> rec.TrackRecord | None:
    """A Spotify track object as a :class:`TrackRecord`; a local file (no Spotify id) keeps its slot as an unmatched
    snapshot keyed by ``local_key``. Episodes and other item types are None."""
    if not isinstance(data, dict) or str(data.get("type") or "track") != "track":
        return None
    album = as_dict(data.get("album"))
    artists = names(a.get("name") for a in data.get("artists") or [] if isinstance(a, dict))
    ids = as_dict(data.get("external_ids"))
    track_id = str(data.get("id") or "").strip()
    local = bool(data.get("is_local")) or not track_id
    if local:
        if not data.get("name"):
            return None
        key = local_key or hashlib.sha256(f"{data.get('uri')}|{data.get('name')}".encode()).hexdigest()[:32]
        return rec.TrackRecord(source_id=rec.source_key(f"local:{key}"), title=rec.text(data.get("name")),
                               artists=artists, album=rec.text(album.get("name")),
                               duration_ms=positive(data.get("duration_ms")), extra={"local_file": True})  # fmt: skip
    return rec.TrackRecord(
        source_id=rec.source_key(track_id), title=rec.text(data.get("name")), artists=artists,
        album=rec.text(album.get("name")),
        album_artist=names(a.get("name") for a in album.get("artists") or [] if isinstance(a, dict))[0]
        if album.get("artists") else None,
        track_number=positive(data.get("track_number")), disc_number=positive(data.get("disc_number")),
        duration_ms=positive(data.get("duration_ms")), isrc=isrc(ids.get("isrc")),
        provider_ids={"spotify": track_id},
        explicit=data.get("explicit") if isinstance(data.get("explicit"), bool) else None,
    )  # fmt: skip


class SpotifyApiAdapter(BaseAdapter):
    id: ClassVar[str] = "spotify_api"
    name: ClassVar[str] = "Spotify (connected)"
    scopes: ClassVar[tuple[Scope, ...]] = ("personal",)
    auth_methods: ClassVar[tuple[str, ...]] = ("oauth",)
    supported_versions: ClassVar[str | None] = "Spotify Web API"
    rate_limit: ClassVar[str | None] = (
        "Spotify's per-app limits (Sonara waits when Spotify asks it to slow down)."
    )
    categories: ClassVar[dict[str, Support]] = {
        "favorites": partial(
            "Saved tracks and albums with the date you saved them (Spotify has no ratings)."
        ),
        "follows": full(),
        "playlists": partial(f"Only the tracks of playlists you own or collaborate on: {NOT_YOURS}"),
        "history": partial(LAST_50, incremental=True),
        "play_counts": unsupported(
            "Spotify's API has no play counts: your data export has the plays themselves."
        ),
        "ratings": unsupported("Spotify has no ratings."),
    }
    limitations: ClassVar[tuple[str, ...]] = (
        DEV_MODE,
        "Playlists you follow but don't own or collaborate on come without their tracks.",
        "Only your last 50 plays: your Spotify data export has your whole history.",
        "Playlist folders aren't in Spotify's API.",
    )
    requirements: ClassVar[tuple[str, ...]] = (
        "Your Spotify connection, allowed to read your library (Sonara asks when you start).",
        "An administrator's Spotify client ID (Settings, Integrations).",
    )

    # --- connection ------------------------------------------------------------------------------------------

    def test(self, ctx: AdapterContext) -> ConnectionResult:
        client, owner = _client(ctx)
        me = call(ctx, client, owner, "/me", "/me")
        account = rec.text(me.get("display_name") or me.get("id"), 200)
        missing = missing_scopes(_account(ctx))
        detail = f"Connected to Spotify as {account}." if account else "Connected to Spotify."
        if missing:
            detail += " " + RECONNECT.format(what=", ".join(WHAT[c] for c in missing))
        return ConnectionResult(ok=True, version="Spotify Web API", detail=detail,
                                installation_id=f"spotify:{me.get('id')}" if me.get("id") else None,
                                account_ref=rec.text(me.get("id"), 255))  # fmt: skip

    def detect_version(self, ctx: AdapterContext) -> str | None:
        return "Spotify Web API"

    def capabilities(self, ctx: AdapterContext) -> CapabilityReport:
        report = declared(self.id, "Spotify Web API", self.categories)
        row = _account(ctx)
        if row is None or row.status != "connected":
            why = Support("needs_permission", "Connect your Spotify account first." if row is None
                          else "Your Spotify connection needs to be renewed: reconnect Spotify.")  # fmt: skip
            for category in NEEDS:
                report.narrow(category, why)
        else:
            for category in missing_scopes(row):
                report.narrow(category, Support("needs_permission", RECONNECT.format(what=WHAT[category])))
        report.notes.append(DEV_MODE)
        report.areas = {
            "libraries": area("unsupported", "Spotify is a streaming service: there is no library of files."),
            "users": area("unsupported", "Your own account only."),
            "media_files": area("unsupported", "Sonara never downloads Spotify audio (metadata only)."),
            "playlists": report.get("playlists"),
            "favorites": report.get("favorites"),
            "history": report.get("history"),
            "ratings": report.get("ratings"),
            "collections": area("unsupported", "Spotify has no collections."),
            "monitoring": area("unsupported", "Followed artists come with follows."),
            "incremental": area("partial", "Recent plays continue from the last play imported; saved items, follows "
                                           "and playlists are read again in full.", True),
            "export_limits": area("partial", LAST_50),
            "required_permissions": area("full") if not missing_scopes(row) and row is not None
            else area("needs_permission", RECONNECT.format(what="library")),
        }  # fmt: skip
        return report

    # --- records ---------------------------------------------------------------------------------------------

    def iter_records(self, ctx: AdapterContext, category: str, cursor: dict[str, Any] | None, *,
                     source_user_id: str = "") -> Iterator[Page]:  # fmt: skip
        if category not in NEEDS:
            yield from super().iter_records(ctx, category, cursor, source_user_id=source_user_id)
            return
        if missing_scopes(_account(ctx), (category,)):
            yield Page(records=[failure(RECONNECT.format(what=WHAT[category]))])
            return
        client, owner = _client(ctx)
        if category == "favorites":
            yield from self._favorites(ctx, client, owner, source_user_id, cursor)
        elif category == "follows":
            yield from self._follows(ctx, client, owner, source_user_id, cursor)
        elif category == "playlists":
            yield from self._playlist_pages(ctx, client, owner, source_user_id, cursor)
        else:
            yield from self._history(ctx, client, owner, source_user_id, after=None)

    def changes_since(self, ctx: AdapterContext, category: str, checkpoint: dict[str, Any] | None, *,
                      source_user_id: str = "") -> Iterator[Page]:  # fmt: skip
        after = positive((checkpoint or {}).get("after"))
        if category != "history" or after is None or missing_scopes(_account(ctx), ("history",)):
            yield from super().changes_since(ctx, category, checkpoint, source_user_id=source_user_id)
            return
        client, owner = _client(ctx)
        yield from self._history(ctx, client, owner, source_user_id, after=after)

    def _favorites(self, ctx: AdapterContext, client: provider.SpotifyClient, owner: uuid.UUID, user: str,
                   cursor: dict[str, Any] | None) -> Iterator[Page]:  # fmt: skip
        state = dict(cursor or {})
        phase, offset = state.get("phase", "tracks"), int(state.get("offset", 0))
        while phase in ("tracks", "albums"):
            path = "/me/tracks" if phase == "tracks" else "/me/albums"
            data = call(ctx, client, owner, path, path, {"limit": SAVED_PAGE, "offset": offset})
            items = [i for i in data.get("items") or [] if isinstance(i, dict)]
            out: list[Any] = []
            for item in items:
                added = parse_time(item.get("added_at"))
                if phase == "tracks":
                    found = track(item.get("track"))
                    if found is not None and not found.extra.get("local_file"):
                        out.append(rec.FavoriteRecord(source_id=f"track:{found.source_id}", kind="track",
                                                      source_user_id=user, track=found, created_at=added))  # fmt: skip
                else:
                    album = as_dict(item.get("album"))
                    if album.get("id"):
                        artist = names(
                            a.get("name") for a in album.get("artists") or [] if isinstance(a, dict)
                        )
                        out.append(rec.FavoriteRecord(source_id=rec.source_key(f"album:{album['id']}"), kind="album",
                                                      source_user_id=user, name=rec.text(album.get("name")),
                                                      artist=artist[0] if artist else None, created_at=added))  # fmt: skip
            offset += len(items)
            total = positive(data.get("total"))
            more = bool(items) and bool(data.get("next")) and (total is None or offset < total)
            if not more:
                phase, offset = ("albums", 0) if phase == "tracks" else ("done", 0)
            following = {"phase": phase, "offset": offset} if phase != "done" else None
            yield Page(records=out, cursor=following, total=total)

    def _follows(self, ctx: AdapterContext, client: provider.SpotifyClient, owner: uuid.UUID, user: str,
                 cursor: dict[str, Any] | None) -> Iterator[Page]:  # fmt: skip
        after = (cursor or {}).get("after")
        while True:
            params: dict[str, Any] = {"type": "artist", "limit": SAVED_PAGE}
            if after:
                params["after"] = after
            data = call(ctx, client, owner, "/me/following", "/me/following", params)
            block = as_dict(data.get("artists"))
            items = [a for a in block.get("items") or [] if isinstance(a, dict) and a.get("id")]
            out = [rec.FollowRecord(source_id=rec.source_key(a["id"]), name=rec.text(a.get("name"), rec.NAME_MAX)
                                    or str(a["id"]), source_user_id=user, provider_ids={"spotify": str(a["id"])})
                   for a in items]  # fmt: skip
            cursors = as_dict(block.get("cursors"))
            after = cursors.get("after") if block.get("next") and items else None
            yield Page(
                records=out, cursor={"after": after} if after else None, total=positive(block.get("total"))
            )
            if not after:
                return

    def _playlists(self, ctx: AdapterContext, client: provider.SpotifyClient, owner: uuid.UUID
                   ) -> tuple[list[dict[str, Any]], str]:  # fmt: skip
        me = call(ctx, client, owner, "/me", "/me")
        listed: list[dict[str, Any]] = []
        url: str | None = "/me/playlists"
        params: dict[str, Any] | None = {"limit": PLAYLIST_PAGE}
        while url and len(listed) < 10_000:
            data = call(ctx, client, owner, "/me/playlists", url, params)
            listed += [p for p in data.get("items") or [] if isinstance(p, dict) and p.get("id")]
            url, params = data.get("next"), None
        unique = {str(p["id"]): p for p in reversed(listed)}  # the first listing of a playlist wins
        return sorted(unique.values(), key=lambda p: str(p["id"])), str(me.get("id") or "")

    @staticmethod
    def _readable(playlist: dict[str, Any], me: str) -> bool:
        owner = as_dict(playlist.get("owner"))
        return bool(playlist.get("collaborative")) or (bool(me) and str(owner.get("id") or "") == me)

    def _playlist_items(self, ctx: AdapterContext, client: provider.SpotifyClient, owner: uuid.UUID,
                        playlist_id: str) -> list[rec.PlaylistItem]:  # fmt: skip
        items: list[rec.PlaylistItem] = []
        url: str | None = f"/playlists/{playlist_id}/items"
        params: dict[str, Any] | None = {"limit": ITEMS_PAGE, "additional_types": "track"}
        while url and len(items) < 20_000:
            data = call(ctx, client, owner, "/playlists/{id}/items", url, params)
            for entry in data.get("items") or []:
                if not isinstance(entry, dict):
                    continue
                inner = entry.get("item") or entry.get("track")
                found = track(
                    inner, local_key=f"{playlist_id}:{len(items)}" if entry.get("is_local") else None
                )
                if found is None:
                    continue  # episodes and removed items
                items.append(rec.PlaylistItem(track=found, position=len(items),
                                              added_at=parse_time(entry.get("added_at"))))  # fmt: skip
            url, params = data.get("next"), None
        return items

    def _playlist_pages(self, ctx: AdapterContext, client: provider.SpotifyClient, owner: uuid.UUID, user: str,
                        cursor: dict[str, Any] | None) -> Iterator[Page]:  # fmt: skip
        listed, me = self._playlists(ctx, client, owner)
        index = int((cursor or {}).get("index", 0))
        while index < len(listed):
            item = listed[index]
            playlist_id = str(item["id"])
            owner_block = as_dict(item.get("owner"))
            url = f"https://open.spotify.com/playlist/{playlist_id}"
            extra: dict[str, Any] = {"url": url}
            items: list[rec.PlaylistItem] = []
            if self._readable(item, me):
                try:
                    items = self._playlist_items(ctx, client, owner, playlist_id)
                except Refused:
                    extra.update(items_available=False, reason=NOT_YOURS)
            else:
                extra.update(items_available=False, reason=NOT_YOURS)
            images = item.get("images") if isinstance(item.get("images"), list) else []
            image = images[0].get("url") if images and isinstance(images[0], dict) else None
            public = item.get("public")
            record = rec.PlaylistRecord(
                source_id=rec.source_key(playlist_id), name=rec.text(item.get("name"), rec.NAME_MAX) or "Untitled",
                source_user_id=user, description=rec.text(item.get("description"), rec.DESCRIPTION_MAX), items=items,
                visibility="public" if public is True else "private" if public is False else "unknown",
                collaborative=bool(item.get("collaborative")),
                artwork_url=str(image)[:1000] if isinstance(image, str) and image.startswith("https://") else None,
                owner_name=rec.text(owner_block.get("display_name") or owner_block.get("id"), rec.NAME_MAX),
                extra=extra,
            )  # fmt: skip
            following = {"index": index + 1} if index + 1 < len(listed) else None
            yield Page(records=[record], cursor=following, total=len(listed))
            index += 1

    def _history(self, ctx: AdapterContext, client: provider.SpotifyClient, owner: uuid.UUID, user: str, *,
                 after: int | None) -> Iterator[Page]:  # fmt: skip
        """The recent plays (at most 50: Spotify's limit) as one page; ``after`` (ms) continues from the last play
        imported. Each play's id is its time and track, so a play read twice is imported once."""
        params: dict[str, Any] | None = {"limit": 50, **({"after": after} if after else {})}
        url: str | None = "/me/player/recently-played"
        high = after
        out: list[Any] = []
        pages = 0
        while url and pages < MAX_HISTORY_PAGES:
            pages += 1
            data = call(ctx, client, owner, "/me/player/recently-played", url, params)
            for item in data.get("items") or []:
                if not isinstance(item, dict):
                    continue
                played = parse_time(item.get("played_at"))
                found = track(item.get("track"))
                if played is None or found is None or found.extra.get("local_file"):
                    continue
                stamp = int(played.timestamp() * 1000)
                high = max(high or 0, stamp)
                out.append(rec.ListenRecord(source_event_id=rec.source_key(f"{stamp}:{found.source_id}"),
                                            started_at=played, track=found, source_user_id=user,
                                            time_precision="second", played_ms=None,
                                            duration_ms=found.duration_ms, counted=True))  # fmt: skip
            url, params = (data.get("next") if after else None), None
        yield Page(records=out, checkpoint={"after": high} if high else None)

    # --- previews --------------------------------------------------------------------------------------------

    def estimate(self, ctx: AdapterContext, category: str, options: dict[str, Any]) -> CategoryEstimate:
        if category not in NEEDS:
            return CategoryEstimate(category=category)
        if missing_scopes(_account(ctx), (category,)):
            return CategoryEstimate(category=category, unavailable=RECONNECT.format(what=WHAT[category]))
        client, owner = _client(ctx)
        if category == "favorites":
            tracks = call(ctx, client, owner, "/me/tracks", "/me/tracks", {"limit": 1})
            albums = call(ctx, client, owner, "/me/albums", "/me/albums", {"limit": 1})
            counts = [positive(tracks.get("total")) or 0, positive(albums.get("total")) or 0]
            return CategoryEstimate(category=category, records=sum(counts),
                                    details={"tracks": counts[0], "albums": counts[1]})  # fmt: skip
        if category == "follows":
            data = call(ctx, client, owner, "/me/following", "/me/following", {"type": "artist", "limit": 1})
            block = as_dict(data.get("artists"))
            return CategoryEstimate(category=category, records=positive(block.get("total")) or 0)
        if category == "playlists":
            listed, me = self._playlists(ctx, client, owner)
            others = sum(1 for p in listed if not self._readable(p, me))
            warnings = [f"{others} playlist(s) you follow but don't own come without their tracks: {NOT_YOURS}"] \
                if others else []  # fmt: skip
            return CategoryEstimate(category=category, records=len(listed), warnings=warnings,
                                    details={"without_tracks": others})  # fmt: skip
        return CategoryEstimate(category=category, records=None, warnings=[LAST_50])


ADAPTERS = (SpotifyApiAdapter(),)
