"""Jellyfin and Emby (``jellyfin``, ``emby``; builder MS, decisions §13, research §3).

**Access.** Jellyfin: an administrator's API key in ``Authorization: MediaBrowser Token="<key>"`` only (the legacy
``X-Emby-Token`` and ``api_key`` are deprecated and off by default in newer releases). An API key isn't tied to a user,
so one key reads every account's favorites, likes, play counts and playlists by passing ``userId``. Emby (best effort,
built from Emby's documentation, not tested against a live Emby server): ``X-Emby-Token`` and ``/emby/...`` paths,
user data through ``/emby/Users/<id>/Items``, no incremental reads.

**Read-only.** ``GET`` only, on :data:`READ_PATHS`: ``/System/Info/Public``, ``/Users``, ``/Library/VirtualFolders``,
``/Items``, ``/Playlists/<id>`` and ``/Playlists/<id>/Items`` (Emby: ``/Users/<id>/Items``). Never ``/UserItems``,
``/UserPlayedItems``, ``/UserFavoriteItems`` or anything that changes a play state, favorite or playlist.

**Data.** ``/System/Info/Public``: ``Version``, ``ProductName``, ``Id`` (the installation id). Music libraries
(``CollectionType=music``) with their folders (for path mappings). Tracks (``Audio``) with ``Path`` (a hint the path
mappings translate), ``ProviderIds`` (``MusicBrainzRecording``, ``MusicBrainzAlbum``, ``MusicBrainzArtist``; the
older ``MusicBrainzTrack`` is kept as a hint only, since which MusicBrainz id it holds changed between versions),
``RunTimeTicks`` (100 ns). Per user: ``UserData.IsFavorite`` and ``Likes`` → favorites (Jellyfin keeps no date),
``PlayCount``/``LastPlayedDate`` → play counts, playlists in order (``PlaylistItemId`` keeps intentional duplicates
apart). The numeric ``UserData.Rating`` has no documented scale: it isn't imported. Individual plays exist only in the
Playback Reporting plugin, whose API isn't documented: not built.

**Incremental** (Jellyfin): ``minDateLastSavedForUser`` returns the items whose user data changed since the last pass
(favorites and play counts; a favorite removed at the source is noticed by a full run, not by a sync).

Source settings (non-secret): ``libraries`` (library item ids), ``user_id`` (the account whose data a migration without
account mapping reads).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from typing import Any, ClassVar

from sonara.core.timeutil import utcnow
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
    unsupported,
)
from sonara.services.migrate.adapters.server_common import (
    PAGE_SIZE,
    allow,
    area,
    declared,
    failure,
    iso,
    mbid,
    mbids,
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

MIN_JELLYFIN = (10, 9)
FIELDS = "Path,ProviderIds,DateCreated,Genres,MediaSources,ProductionYear"
READ_PATHS = ("System/Info/Public", "Users", "Library/VirtualFolders", "Items", "Playlists/{id}",
              "Playlists/{id}/Items", "Users/{id}/Items")  # fmt: skip
SAVED_MARGIN = timedelta(minutes=10)  # user data saved while a pass ran is read again by the next sync
TICKS_PER_MS = 10_000
NO_USER = (
    "{product} keeps favorites, play counts and playlists per account: map the {product} accounts, or set which "
    "account to read (the source's user id)."
)


def _ms(ticks: Any) -> int | None:
    value = positive(ticks)
    return value // TICKS_PER_MS if value is not None and value >= TICKS_PER_MS else None


def track(item: dict[str, Any]) -> rec.TrackRecord | None:
    """A Jellyfin/Emby ``Audio`` item as a :class:`TrackRecord` (``source_id`` its ``Id``)."""
    if item.get("Id") is None or str(item.get("Type") or "Audio") != "Audio":
        return None
    ids = {str(k).lower(): v for k, v in _dict(item.get("ProviderIds")).items()}
    sources = item.get("MediaSources") if isinstance(item.get("MediaSources"), list) else []
    first = sources[0] if sources and isinstance(sources[0], dict) else {}
    extra: dict[str, Any] = {}
    if mbid(ids.get("musicbrainztrack")):
        extra["musicbrainz_track_id"] = mbid(ids.get("musicbrainztrack"))
    if mbid(ids.get("musicbrainzreleasegroup")):
        extra["musicbrainz_release_group_id"] = mbid(ids.get("musicbrainzreleasegroup"))
    artists = item.get("Artists") if isinstance(item.get("Artists"), list) else []
    return rec.TrackRecord(
        source_id=rec.source_key(item["Id"]), title=rec.text(item.get("Name")),
        artists=names(artists or [item.get("AlbumArtist")]), album=rec.text(item.get("Album")),
        album_artist=rec.text(item.get("AlbumArtist"), rec.NAME_MAX), track_number=positive(item.get("IndexNumber")),
        disc_number=positive(item.get("ParentIndexNumber")), duration_ms=_ms(item.get("RunTimeTicks")),
        year=positive(item.get("ProductionYear")), musicbrainz_recording_id=mbid(ids.get("musicbrainzrecording")),
        musicbrainz_release_id=mbid(ids.get("musicbrainzalbum")),
        musicbrainz_artist_ids=mbids([ids.get("musicbrainzartist"), ids.get("musicbrainzalbumartist")]),
        path=rec.text(item.get("Path") or first.get("Path"), rec.PATH_MAX), size_bytes=positive(first.get("Size")),
        genres=names(item.get("Genres") or []), added_at=parse_time(item.get("DateCreated")), extra=extra,
    )  # fmt: skip


def _guid(value: Any) -> str:
    return str(value or "").replace("-", "").lower()


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _user_data(item: dict[str, Any]) -> dict[str, Any]:
    return _dict(item.get("UserData"))


class JellyfinAdapter(BaseAdapter):
    id: ClassVar[str] = "jellyfin"
    name: ClassVar[str] = "Jellyfin"
    scopes: ClassVar[tuple[Scope, ...]] = ("server",)
    auth_methods: ClassVar[tuple[str, ...]] = ("api_key",)
    supported_versions: ClassVar[str | None] = "Jellyfin 10.9 and later"
    categories: ClassVar[dict[str, Support]] = {
        "library": full(),
        "media": partial("Files are adopted from the folders Jellyfin reads, through path mappings."),
        "playlists": partial(
            "Playlists in order with duplicates; one shared with an account, or open to everyone, comes into that "
            "account too."
        ),
        "favorites": partial("Favorites and likes, without dates (Jellyfin keeps none).", incremental=True),
        "play_counts": full(incremental=True),
        "users": full(),
        "history": unsupported(
            "Jellyfin keeps play counts and last played, not individual plays (the Playback Reporting plugin "
            "has no documented API, so Sonara doesn't read it)."
        ),
        "ratings": unsupported(
            "Jellyfin's numeric ratings have no documented scale: likes and favorites are imported instead."
        ),
    }
    media: ClassVar[Media] = "paths"
    limitations: ClassVar[tuple[str, ...]] = (
        "Individual plays aren't available (the Playback Reporting plugin's API isn't documented).",
        "Favorites have no dates, and a favorite removed in Jellyfin is noticed by a full run, not by a sync.",
        "Numeric ratings aren't imported (no documented scale).",
    )
    requirements: ClassVar[tuple[str, ...]] = (
        "The Jellyfin server's address and an API key an administrator created (Dashboard, API Keys).",
    )
    # variant knobs (Emby)
    product: ClassVar[str] = "Jellyfin"
    prefix: ClassVar[str] = ""
    incremental: ClassVar[bool] = True

    # --- requests --------------------------------------------------------------------------------------------

    def _headers(self, ctx: AdapterContext) -> dict[str, str]:
        return {"Authorization": f'MediaBrowser Token="{require_credential(ctx).secret}"'}

    def _get(
        self, ctx: AdapterContext, name: str, path: str, params: list[tuple[str, Any]] | None = None
    ) -> Any:
        allow(name, READ_PATHS)
        http = require_http(ctx)
        full_path = f"{self.prefix}/{path}" if self.prefix else path
        try:
            return http.get_json(full_path, params=params, headers=self._headers(ctx))
        except SourceUnreachable as exc:
            if name == "System/Info/Public" and (exc.details or {}).get("reason") in (
                "malformed",
                "http_status",
            ):
                raise SourceUnreachable(self._not_product(), details={"reason": "wrong_product"}) from None
            raise

    def _not_product(self) -> str:
        return f"This address doesn't answer like a {self.product} server (check the address and port)."

    def _items_path(self, user: str) -> tuple[str, str]:
        return "Items", "Items"

    def _list(self, ctx: AdapterContext, user: str, params: list[tuple[str, Any]], start: int,
              limit: int = PAGE_SIZE) -> tuple[list[dict[str, Any]], int | None]:  # fmt: skip
        name, path = self._items_path(user)
        query = [*params, ("startIndex", start), ("limit", limit), ("enableTotalRecordCount", "true")]
        if user and self.prefix == "":
            query.append(("userId", user))
        data = self._get(ctx, name, path, query)
        if not isinstance(data, dict):
            return [], None
        items = [i for i in data.get("Items") or [] if isinstance(i, dict)]
        return items, to_int(data.get("TotalRecordCount"))

    # --- connection ------------------------------------------------------------------------------------------

    def _info(self, ctx: AdapterContext) -> tuple[str, str, str]:
        data = self._get(ctx, "System/Info/Public", "System/Info/Public")
        if not isinstance(data, dict) or not data.get("Version") or not data.get("Id"):
            raise SourceUnreachable(self._not_product(), details={"reason": "wrong_product"})
        product = str(data.get("ProductName") or "")
        is_jellyfin = "jellyfin" in product.lower()
        if is_jellyfin != (self.product == "Jellyfin") and product:
            other = "a Jellyfin" if is_jellyfin else "an Emby"
            raise SourceUnreachable(f"This is {other} server: add it as a {'Jellyfin' if is_jellyfin else 'Emby'} "
                                    "source instead.", details={"reason": "wrong_product"})  # fmt: skip
        return str(data["Version"])[:60], str(data["Id"])[:128], plain_name(data.get("ServerName"))

    def _too_old(self, version: str) -> bool:
        return self.product == "Jellyfin" and version_tuple(version)[:2] < MIN_JELLYFIN

    def test(self, ctx: AdapterContext) -> ConnectionResult:
        version, installation, server = self._info(ctx)
        label = f"{self.product} {version}"
        if self._too_old(version):
            return ConnectionResult(ok=False, version=label, installation_id=installation,
                                    detail=f"{label} is older than 10.9: update Jellyfin.")  # fmt: skip
        users = self._users(ctx)  # the key must be an administrator's: /Users answers only them
        libraries = self._libraries(ctx)
        return ConnectionResult(ok=True, version=label, installation_id=installation,
                                detail=f"Connected to {label}{f' ({server})' if server else ''}: {len(users)} "
                                       f"account(s), {len(libraries)} music librar"
                                       f"{'y' if len(libraries) == 1 else 'ies'}.")  # fmt: skip

    def detect_version(self, ctx: AdapterContext) -> str | None:
        return f"{self.product} {self._info(ctx)[0]}"

    def _users(self, ctx: AdapterContext) -> list[dict[str, Any]]:
        data = self._get(ctx, "Users", "Users")
        return [u for u in data if isinstance(u, dict) and u.get("Id")] if isinstance(data, list) else []

    def discover_users(self, ctx: AdapterContext) -> list[Any]:
        out = []
        for user in self._users(ctx):
            policy = _dict(user.get("Policy"))
            if policy.get("IsDisabled"):
                continue
            out.append(rec.UserRecord(source_user_id=rec.source_key(user["Id"]),
                                      name=rec.text(user.get("Name"), rec.NAME_MAX) or str(user["Id"]),
                                      is_admin=bool(policy.get("IsAdministrator"))))  # fmt: skip
        return out

    def user_access(self, ctx: AdapterContext, users: list[rec.UserRecord],
                    report: CapabilityReport) -> dict[str, dict[str, str]]:  # fmt: skip
        """One administrator key reads every account's data."""
        levels = {
            c: report.get(c).level for c in ("playlists", "favorites", "ratings", "play_counts", "history")
        }
        return {u.source_user_id: dict(levels) for u in users}

    def _libraries(self, ctx: AdapterContext) -> list[dict[str, Any]]:
        data = self._get(ctx, "Library/VirtualFolders", "Library/VirtualFolders")
        folders = data if isinstance(data, list) else []
        return [f for f in folders if isinstance(f, dict) and str(f.get("CollectionType") or "").lower() == "music"
                and f.get("ItemId")]  # fmt: skip

    def _chosen(self, ctx: AdapterContext) -> list[str]:
        """Library ids to read (an empty list reads every library: the ``parentId`` filter is left out)."""
        chosen = set(selected_libraries(ctx.source))
        if not chosen:
            return []
        return [str(f["ItemId"]) for f in self._libraries(ctx) if str(f["ItemId"]) in chosen]

    def discover_libraries(self, ctx: AdapterContext) -> list[Any]:
        out = []
        for folder in self._libraries(ctx):
            _items, total = self._list(ctx, "", [("recursive", "true"), ("includeItemTypes", "Audio"),
                                                 ("parentId", folder["ItemId"])], 0, limit=0)  # fmt: skip
            out.append(rec.LibraryRecord(source_id=rec.source_key(folder["ItemId"]),
                                         name=rec.text(folder.get("Name"), rec.NAME_MAX) or "Music", kind="music",
                                         paths=[str(p)[: rec.PATH_MAX] for p in folder.get("Locations") or []
                                                if isinstance(p, str) and p],
                                         item_count=total))  # fmt: skip
        return out

    # --- capabilities ----------------------------------------------------------------------------------------

    def capabilities(self, ctx: AdapterContext) -> CapabilityReport:
        version, _installation, _server = self._info(ctx)
        report = declared(self.id, f"{self.product} {version}", self.categories)
        if self._too_old(version):
            for category in list(report.categories):
                report.narrow(category, Support("unsupported", "Jellyfin is older than 10.9."))
            return report
        try:
            users = self._users(ctx)
        except SourceUnreachable as exc:
            if (exc.details or {}).get("reason") != "unauthorized":
                raise
            users = []
            why = Support("needs_permission", f"This key can't list {self.product}'s accounts: use an API key an "
                                              "administrator created.")  # fmt: skip
            for category in ("users", "playlists", "favorites", "play_counts"):
                report.narrow(category, why)
        chosen = self._chosen(ctx)
        params: list[tuple[str, Any]] = [
            ("recursive", "true"),
            ("includeItemTypes", "Audio"),
            ("fields", FIELDS),
        ]
        if len(chosen) == 1:
            params.append(("parentId", chosen[0]))
        sample, _total = self._list(ctx, "", params, 0, limit=20)
        if sample and not any(i.get("Path") for i in sample):
            report.narrow(
                "media", Support("needs_setup", f"{self.product} doesn't report the tracks' file paths.")
            )
        if not self.incremental:
            for category in ("favorites", "play_counts"):
                line = report.get(category)
                report.categories[category] = Support(line.level, line.reason, False)
        report.notes.append("Individual plays are only in the Playback Reporting plugin, whose API isn't documented: "
                            "Sonara imports play counts and last played instead.")  # fmt: skip
        if self.product == "Emby":
            report.notes.append("Emby support is best effort: built from Emby's documentation and not tested against "
                                "a live Emby server.")  # fmt: skip
        report.areas = {
            "libraries": area("full"),
            "users": area("full", None) if users else report.get("users"),
            "media_files": report.get("media"),
            "playlists": report.get("playlists"),
            "favorites": report.get("favorites"),
            "history": report.get("history"),
            "ratings": report.get("ratings"),
            "collections": area("unsupported", f"{self.product} collections aren't imported."),
            "monitoring": area("unsupported", f"{self.product} doesn't monitor artists or releases."),
            "incremental": area("partial", "Favorites and play counts changed since the last pass; the library and "
                                           "playlists are read again in full.", True)
            if self.incremental else area("unsupported", "Every run reads everything again."),
            "export_limits": area("full"),
            "required_permissions": area("full") if users else area("needs_permission", "An administrator's API key "
                                                                                       "is needed."),
        }  # fmt: skip
        return report

    # --- records ---------------------------------------------------------------------------------------------

    def _account(self, ctx: AdapterContext, user: str) -> str | None:
        return user or setting(ctx.source, "user_id")

    def iter_records(self, ctx: AdapterContext, category: str, cursor: dict[str, Any] | None, *,
                     source_user_id: str = "") -> Iterator[Page]:  # fmt: skip
        if category == "users":
            yield Page(records=self.discover_users(ctx))
            return
        if category in ("library", "media"):
            yield from self._track_pages(ctx, "", cursor, [], lambda t, _i, _at: t, since=None)
            return
        if category not in ("favorites", "play_counts", "playlists"):
            yield from super().iter_records(ctx, category, cursor, source_user_id=source_user_id)
            return
        account = self._account(ctx, source_user_id)
        if not account:
            yield Page(records=[failure(NO_USER.format(product=self.product))])
            return
        if category == "playlists":
            yield from self._playlist_pages(ctx, account, source_user_id, cursor)
        else:
            yield from self._user_pages(ctx, category, account, source_user_id, cursor, since=None)

    def changes_since(self, ctx: AdapterContext, category: str, checkpoint: dict[str, Any] | None, *,
                      source_user_id: str = "") -> Iterator[Page]:  # fmt: skip
        since = parse_time((checkpoint or {}).get("saved_since"))
        account = self._account(ctx, source_user_id)
        if (
            not self.incremental
            or category not in ("favorites", "play_counts")
            or since is None
            or not account
        ):
            yield from super().changes_since(ctx, category, checkpoint, source_user_id=source_user_id)
            return
        yield from self._user_pages(ctx, category, account, source_user_id, None, since=since)

    def _user_pages(self, ctx: AdapterContext, category: str, account: str, user: str,
                    cursor: dict[str, Any] | None, *, since: datetime | None) -> Iterator[Page]:  # fmt: skip
        if category == "favorites":
            # a sync reads every item whose user data changed (also un-favorited ones) and keeps the favorites
            filters = [] if since is not None else [("filters", "IsFavoriteOrLikes")]
            yield from self._track_pages(ctx, account, cursor, filters,
                                         lambda t, i, _at: self._favorite(t, i, user), since=since)  # fmt: skip
        else:
            yield from self._track_pages(ctx, account, cursor, [("filters", "IsPlayed")],
                                         lambda t, i, at: self._aggregate(t, i, user, at), since=since)  # fmt: skip

    def _track_pages(self, ctx: AdapterContext, account: str, cursor: dict[str, Any] | None,
                     extra: list[tuple[str, Any]], convert: Callable[[rec.TrackRecord, dict[str, Any], datetime], Any],
                     *, since: datetime | None) -> Iterator[Page]:  # fmt: skip
        state = dict(cursor or {})
        started = state.get("started") or run_marker()
        as_of = parse_time(started) or utcnow()
        chosen = self._chosen(ctx)
        index, start = int(state.get("library", 0)), int(state.get("start", 0))
        parents: list[str | None] = list(chosen) if chosen else [None]
        checkpoint = {"saved_since": iso(as_of - SAVED_MARGIN)} if account and self.incremental else None
        while index < len(parents):
            params: list[tuple[str, Any]] = [("recursive", "true"), ("includeItemTypes", "Audio"), ("fields", FIELDS),
                                             ("sortBy", "DateCreated,SortName"), ("sortOrder", "Ascending"), *extra]  # fmt: skip
            if parents[index]:
                params.append(("parentId", parents[index]))
            if account:
                params.append(("enableUserData", "true"))
            if since is not None:
                params.append(("minDateLastSavedForUser", iso(since)))
            items, total = self._list(ctx, account, params, start)
            more = bool(items) and (
                start + len(items) < total if total is not None else len(items) >= PAGE_SIZE
            )
            if more:
                following: dict[str, Any] | None = {
                    "library": index,
                    "start": start + len(items),
                    "started": started,
                }
            elif index + 1 < len(parents):
                following = {"library": index + 1, "start": 0, "started": started}
            else:
                following = None
            out = []
            for item in items:
                found = track(item)
                converted = convert(found, item, as_of) if found is not None else None
                if converted is not None:
                    out.append(converted)
            yield Page(records=out, cursor=following, total=total, checkpoint=checkpoint)
            if following is None:
                return
            index, start = int(following["library"]), int(following["start"])

    @staticmethod
    def _favorite(found: rec.TrackRecord, item: dict[str, Any], user: str) -> rec.FavoriteRecord | None:
        data = _user_data(item)
        if not data.get("IsFavorite") and data.get("Likes") is not True:
            return None
        return rec.FavoriteRecord(source_id=stable_id("track", found.source_id), kind="track", source_user_id=user,
                                  track=found)  # fmt: skip

    @staticmethod
    def _aggregate(found: rec.TrackRecord, item: dict[str, Any], user: str, as_of: datetime
                   ) -> rec.AggregateRecord | None:  # fmt: skip
        data = _user_data(item)
        plays = to_int(data.get("PlayCount")) or 0
        last = parse_time(data.get("LastPlayedDate"))
        if plays <= 0 and last is None:
            return None
        return rec.AggregateRecord(source_key=stable_id("track", found.source_id), track=found, as_of=as_of,
                                   source_user_id=user, play_count=max(plays, 0), last_played_at=last)  # fmt: skip

    def _playlists(self, ctx: AdapterContext, account: str) -> list[dict[str, Any]]:
        listed: list[dict[str, Any]] = []
        start = 0
        while True:
            items, total = self._list(ctx, account, [("recursive", "true"), ("includeItemTypes", "Playlist"),
                                                     ("fields", "DateCreated,Overview")], start)  # fmt: skip
            listed += [i for i in items if i.get("Id") is not None and
                       str(i.get("MediaType") or "Audio") in ("Audio", "Unknown")]  # fmt: skip
            start += len(items)
            if (
                not items
                or (total is not None and start >= total)
                or (total is None and len(items) < PAGE_SIZE)
            ):
                break
        return sorted(listed, key=lambda p: str(p["Id"]))

    def _playlist_access(self, ctx: AdapterContext, playlist: str, account: str) -> tuple[str, bool]:
        """(visibility, collaborative) for an account: ``shared`` when it is in the playlist's shares, ``public``
        when the playlist is open to everyone, otherwise ``private`` (the account's own)."""
        try:
            data = self._get(ctx, "Playlists/{id}", f"Playlists/{playlist}")
        except SourceUnreachable as exc:
            if (exc.details or {}).get("status") in (400, 404, 405):
                return "unknown", False
            raise
        if not isinstance(data, dict):
            return "unknown", False
        for share in data.get("Shares") or []:
            if isinstance(share, dict) and _guid(share.get("UserId")) == _guid(account):
                return "shared", bool(share.get("CanEdit"))
        return ("public" if data.get("OpenAccess") else "private"), False

    def _playlist_items(self, ctx: AdapterContext, playlist: str, account: str) -> list[rec.PlaylistItem]:
        items: list[rec.PlaylistItem] = []
        start = 0
        while True:
            query: list[tuple[str, Any]] = [("startIndex", start), ("limit", PAGE_SIZE), ("fields", FIELDS),
                                            ("enableTotalRecordCount", "true"), ("userId", account)]  # fmt: skip
            data = self._get(ctx, "Playlists/{id}/Items", f"Playlists/{playlist}/Items", query)
            page = [
                i for i in (data.get("Items") or [] if isinstance(data, dict) else []) if isinstance(i, dict)
            ]
            for entry in page:
                found = track(entry)
                if found is None:
                    continue
                if entry.get("PlaylistItemId"):
                    found.extra["playlist_item_id"] = str(entry["PlaylistItemId"])[:100]
                items.append(rec.PlaylistItem(track=found, position=len(items)))
            total = to_int(data.get("TotalRecordCount")) if isinstance(data, dict) else None
            start += len(page)
            if (
                not page
                or (total is not None and start >= total)
                or (total is None and len(page) < PAGE_SIZE)
            ):
                return items

    def _playlist_pages(self, ctx: AdapterContext, account: str, user: str,
                        cursor: dict[str, Any] | None) -> Iterator[Page]:  # fmt: skip
        listed = self._playlists(ctx, account)
        index = int((cursor or {}).get("index", 0))
        while index < len(listed):
            item = listed[index]
            visibility, collaborative = self._playlist_access(ctx, str(item["Id"]), account)
            record = rec.PlaylistRecord(source_id=rec.source_key(item["Id"]),
                                        name=rec.text(item.get("Name"), rec.NAME_MAX) or f"Playlist {item['Id']}",
                                        source_user_id=user, description=rec.text(item.get("Overview"),
                                                                                  rec.DESCRIPTION_MAX),
                                        items=self._playlist_items(ctx, str(item["Id"]), account),
                                        visibility=visibility,  # type: ignore[arg-type]
                                        collaborative=collaborative,
                                        created_at=parse_time(item.get("DateCreated")))  # fmt: skip
            following = {"index": index + 1} if index + 1 < len(listed) else None
            yield Page(records=[record], cursor=following, total=len(listed))
            index += 1

    # --- previews --------------------------------------------------------------------------------------------

    def estimate(self, ctx: AdapterContext, category: str, options: dict[str, Any]) -> CategoryEstimate:
        if category in ("library", "media"):
            chosen = self._chosen(ctx)
            totals = []
            parents: list[str | None] = list(chosen) if chosen else [None]
            for parent in parents:
                params: list[tuple[str, Any]] = [("recursive", "true"), ("includeItemTypes", "Audio")]
                if parent:
                    params.append(("parentId", parent))
                totals.append(self._list(ctx, "", params, 0, limit=0)[1])
            known = None if any(t is None for t in totals) else sum(t or 0 for t in totals)
            return CategoryEstimate(category=category, records=known)
        account = setting(ctx.source, "user_id")
        if category in ("favorites", "play_counts", "playlists") and not account:
            return CategoryEstimate(category=category, details={"per_account": True})
        if category == "playlists" and account:
            return CategoryEstimate(category=category, records=len(self._playlists(ctx, account)))
        if category in ("favorites", "play_counts") and account:
            filters = "IsFavoriteOrLikes" if category == "favorites" else "IsPlayed"
            params = [("recursive", "true"), ("includeItemTypes", "Audio"), ("filters", filters)]
            return CategoryEstimate(
                category=category, records=self._list(ctx, account, params, 0, limit=0)[1]
            )
        return CategoryEstimate(category=category)


def plain_name(value: Any) -> str:
    return rec.text(value, 100) or ""


class EmbyAdapter(JellyfinAdapter):
    id: ClassVar[str] = "emby"
    name: ClassVar[str] = "Emby"
    supported_versions: ClassVar[str | None] = "Emby Server 4.8 (best effort)"
    categories: ClassVar[dict[str, Support]] = {
        "library": full(),
        "media": partial("Files are adopted from the folders Emby reads, through path mappings."),
        "playlists": partial("Playlists in order with duplicates (best effort)."),
        "favorites": partial("Favorites and likes, without dates (Emby keeps none)."),
        "play_counts": partial(
            "Play counts and last played (best effort: some Emby versions report 0 plays)."
        ),
        "users": full(),
        "history": unsupported("Emby keeps play counts and last played, not individual plays."),
        "ratings": unsupported(
            "Emby's numeric ratings have no documented scale: likes and favorites are imported."
        ),
    }
    limitations: ClassVar[tuple[str, ...]] = (
        "Built from Emby's documentation and not tested against a live Emby server.",
        "Every run reads everything again (no change detection).",
        "Individual plays aren't available; numeric ratings aren't imported.",
    )
    requirements: ClassVar[tuple[str, ...]] = (
        "The Emby server's address and an API key an administrator created (Dashboard, Advanced, Security).",
    )
    product: ClassVar[str] = "Emby"
    prefix: ClassVar[str] = "emby"
    incremental: ClassVar[bool] = False

    def _headers(self, ctx: AdapterContext) -> dict[str, str]:
        return {"X-Emby-Token": require_credential(ctx).secret}

    def _items_path(self, user: str) -> tuple[str, str]:
        return ("Users/{id}/Items", f"Users/{user}/Items") if user else ("Items", "Items")

    def _playlist_access(self, ctx: AdapterContext, playlist: str, account: str) -> tuple[str, bool]:
        return "unknown", False  # Emby documents no playlist shares


ADAPTERS = (JellyfinAdapter(), EmbyAdapter())
