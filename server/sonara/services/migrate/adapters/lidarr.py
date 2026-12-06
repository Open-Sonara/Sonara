"""Lidarr (``lidarr``; builder MS fetches, MC translates; decisions §12, §13, research §13).

**Access.** Lidarr's API v1 with the API key in ``X-Api-Key`` (never in the query string).

**Read-only, and nothing holding credentials.** Only ``GET`` on :data:`READ_PATHS`: ``system/status``, ``artist``,
``album?artistId=``, ``qualityprofile``, ``metadataprofile``, ``rootfolder``, ``tag`` and ``history/since``. Download
clients, indexers, import lists, notifications and the configuration hold other services' credentials: they're never
requested (:func:`get` refuses them before anything is sent).

**Data.** Artists (``monitored``, ``monitorNewItems``, ``qualityProfileId``, ``metadataProfileId``, the root folder
they're in, ``foreignArtistId`` MBID, tags, ``added``) and their monitored albums (``foreignAlbumId`` release-group
MBID, ``albumType``, ``secondaryTypes``, ``releaseDate``) as :class:`MonitorRecord` s for ``monitoring`` (MC imports
them paused); quality profiles for review (``quality_profiles``); metadata profiles and root-folder defaults as
suggested monitoring profiles (``collections``); root folders as libraries (path mapping suggestions). Lidarr has no
listening data, ratings, playlists or accounts.

**Incremental.** A sync reads the artist list again (one request: monitoring flags change without history events)
and the albums of artists added since the last pass or with ``history/since`` events; a full run picks up album
monitoring changed by hand.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime
from typing import Any, ClassVar

from sonara.core.timeutil import utcnow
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
)
from sonara.services.migrate.adapters.server_common import (
    allow,
    area,
    declared,
    iso,
    mbid,
    names,
    parse_time,
    require_credential,
    require_http,
    run_marker,
    stable_id,
    to_int,
)
from sonara.services.migrate.base import SourceUnreachable

API = "api/v1/"
READ_PATHS = ("system/status", "artist", "album", "qualityprofile", "metadataprofile", "rootfolder", "tag",
              "history/since")  # fmt: skip
ARTIST_PAGE = 500
ALBUM_ARTISTS_PER_PAGE = 25
NOT_LIDARR = "This address doesn't answer like Lidarr (check the address, port and URL base)."
MONITOR_NEW = ("all", "none", "new")
MONITOR_OPTIONS = ("all", "future", "missing", "existing", "latest", "first", "none", "unknown")


def get(ctx: AdapterContext, name: str, params: list[tuple[str, Any]] | None = None) -> Any:
    """``GET /api/v1/<name>`` (only :data:`READ_PATHS`)."""
    allow(name, READ_PATHS)
    http = require_http(ctx)
    try:
        return http.get_json(API + name, params=params, headers={"X-Api-Key": require_credential(ctx).secret})
    except SourceUnreachable as exc:
        if name == "system/status" and (exc.details or {}).get("reason") in ("malformed", "http_status"):
            raise SourceUnreachable(NOT_LIDARR, details={"reason": "wrong_product"}) from None
        raise


def _rows(data: Any) -> list[dict[str, Any]]:
    return (
        [r for r in data if isinstance(r, dict) and r.get("id") is not None] if isinstance(data, list) else []
    )


def _choice(value: Any, allowed: tuple[str, ...]) -> str | None:
    text = str(value or "").strip().lower()
    return text if text in allowed else None


def _allowed_names(items: Any, key: str) -> list[str]:
    """Names of the allowed entries of a metadata profile list (``primaryAlbumTypes`` and the like)."""
    out: list[str] = []
    for item in items or []:
        if isinstance(item, dict) and item.get("allowed"):
            inner = item.get(key)
            name = inner.get("name") if isinstance(inner, dict) else None
            if name:
                out.append(str(name)[:100])
    return out[:50]


class LidarrAdapter(BaseAdapter):
    id: ClassVar[str] = "lidarr"
    name: ClassVar[str] = "Lidarr"
    scopes: ClassVar[tuple[Scope, ...]] = ("server",)
    auth_methods: ClassVar[tuple[str, ...]] = ("api_key",)
    supported_versions: ClassVar[str | None] = "Lidarr API v1"
    categories: ClassVar[dict[str, Support]] = {
        "monitoring": full(incremental=True),
        "quality_profiles": partial(
            "Profiles are imported for review: rules Sonara can't express are listed, never guessed."
        ),
        "collections": partial("Monitoring defaults become a suggested monitoring profile."),
    }
    limitations: ClassVar[tuple[str, ...]] = (
        "Download clients, indexers and their credentials are never read.",
        "Monitoring is imported paused; quality and metadata profiles are suggestions to review.",
        "Lidarr has no listening data, ratings, playlists or accounts.",
    )
    requirements: ClassVar[tuple[str, ...]] = ("Lidarr's address and its API key (Settings, General).",)

    # --- connection ------------------------------------------------------------------------------------------

    def _status(self, ctx: AdapterContext) -> str:
        data = get(ctx, "system/status")
        if not isinstance(data, dict) or str(data.get("appName") or "").lower() != "lidarr":
            raise SourceUnreachable(NOT_LIDARR, details={"reason": "wrong_product"})
        return f"Lidarr {str(data.get('version') or '').strip()[:40]}".strip()

    def test(self, ctx: AdapterContext) -> ConnectionResult:
        label = self._status(ctx)
        artists = _rows(get(ctx, "artist"))
        monitored = sum(1 for a in artists if a.get("monitored"))
        return ConnectionResult(ok=True, version=label,
                                detail=f"Connected to {label}: {len(artists)} artist(s), {monitored} monitored.")  # fmt: skip

    def detect_version(self, ctx: AdapterContext) -> str | None:
        return self._status(ctx)

    def _root_folders(self, ctx: AdapterContext) -> list[dict[str, Any]]:
        return _rows(get(ctx, "rootfolder"))

    def discover_libraries(self, ctx: AdapterContext) -> list[Any]:
        """Lidarr's root folders (their paths seed the path mapping suggestions)."""
        return [rec.LibraryRecord(source_id=stable_id("rootfolder", r["id"]),
                                  name=rec.text(r.get("name"), rec.NAME_MAX) or rec.text(r.get("path"), rec.NAME_MAX)
                                  or f"Root folder {r['id']}", kind="music",
                                  paths=[str(r["path"])[: rec.PATH_MAX]] if r.get("path") else [])
                for r in self._root_folders(ctx)]  # fmt: skip

    def discover_users(self, ctx: AdapterContext) -> list[Any]:
        return []  # one API key, no accounts

    # --- capabilities ----------------------------------------------------------------------------------------

    def capabilities(self, ctx: AdapterContext) -> CapabilityReport:
        report = declared(self.id, self._status(ctx), self.categories)
        artists = _rows(get(ctx, "artist"))
        profiles = _rows(get(ctx, "qualityprofile"))
        if not artists:
            report.notes.append("Lidarr has no artists yet: there is no monitoring to import.")
        if not profiles:
            report.narrow("quality_profiles", Support("unsupported", "Lidarr has no quality profiles."))
        report.areas = {
            "libraries": area("full"),
            "users": area("unsupported", "Lidarr has one API key and no accounts."),
            "media_files": area("unsupported", "Lidarr's files are adopted through the folders your player reads."),
            "playlists": area("unsupported", "Lidarr has no playlists."),
            "favorites": area("unsupported", "Lidarr has no favorites."),
            "history": area("unsupported", "Lidarr has no listening history."),
            "ratings": area("unsupported", "Lidarr has no ratings."),
            "collections": report.get("collections"),
            "monitoring": report.get("monitoring"),
            "incremental": area("partial", "A sync reads the artists again and the albums of artists added or "
                                           "changed since the last pass; album monitoring changed by hand is picked "
                                           "up by a full run.", True),
            "export_limits": area("full"),
            "required_permissions": area("full"),
        }  # fmt: skip
        return report

    # --- records ---------------------------------------------------------------------------------------------

    def _context(self, ctx: AdapterContext) -> tuple[dict[int, str], dict[str, int]]:
        tags = {int(t["id"]): str(t.get("label") or "")[:100] for t in _rows(get(ctx, "tag"))
                if to_int(t.get("id")) is not None}  # fmt: skip
        roots = {str(r.get("path") or "").rstrip("/\\"): int(r["id"]) for r in self._root_folders(ctx)
                 if r.get("path") and to_int(r.get("id")) is not None}  # fmt: skip
        return tags, roots

    @staticmethod
    def _artist(
        artist: dict[str, Any], tags: dict[int, str], roots: dict[str, int], user: str
    ) -> rec.MonitorRecord:
        root = roots.get(str(artist.get("rootFolderPath") or "").rstrip("/\\"))
        options: dict[str, Any] = {
            "monitor_new_items": _choice(artist.get("monitorNewItems"), MONITOR_NEW),
            "quality_profile_source_id": stable_id("quality", artist["qualityProfileId"])
            if to_int(artist.get("qualityProfileId")) else None,
            "metadata_profile_source_id": stable_id("metadata", artist["metadataProfileId"])
            if to_int(artist.get("metadataProfileId")) else None,
            "root_folder_source_id": stable_id("rootfolder", root) if root is not None else None,
            "tags": names(tags.get(t, "") for t in artist.get("tags") or [] if isinstance(t, int)),
            "added_at": iso(parse_time(artist.get("added"))),
            "artist_type": rec.text(artist.get("artistType"), 50),
            "status": rec.text(artist.get("status"), 50),
        }  # fmt: skip
        return rec.MonitorRecord(source_id=stable_id("artist", artist["id"]), kind="artist",
                                 name=rec.text(artist.get("artistName"), rec.NAME_MAX) or f"Artist {artist['id']}",
                                 source_user_id=user, musicbrainz_id=mbid(artist.get("foreignArtistId")),
                                 monitored=bool(artist.get("monitored")),
                                 profile_source_id=options["quality_profile_source_id"],
                                 options={k: v for k, v in options.items() if v not in (None, [], "")})  # fmt: skip

    @staticmethod
    def _album(album: dict[str, Any], artist: dict[str, Any], user: str) -> rec.MonitorRecord:
        options: dict[str, Any] = {
            "artist_source_id": stable_id("artist", artist["id"]),
            "artist_name": rec.text(artist.get("artistName"), rec.NAME_MAX),
            "artist_musicbrainz_id": mbid(artist.get("foreignArtistId")),
            "artist_monitored": bool(artist.get("monitored")),
            "album_type": rec.text(album.get("albumType"), 50),
            "secondary_types": names(s.get("name") if isinstance(s, dict) else s for s in album.get("secondaryTypes")
                                     or []),
            "release_date": iso(parse_time(album.get("releaseDate"))),
            "any_release_ok": album.get("anyReleaseOk") if isinstance(album.get("anyReleaseOk"), bool) else None,
        }  # fmt: skip
        return rec.MonitorRecord(source_id=stable_id("album", album["id"]), kind="release",
                                 name=rec.text(album.get("title")) or f"Album {album['id']}", source_user_id=user,
                                 musicbrainz_id=mbid(album.get("foreignAlbumId")), monitored=True,
                                 options={k: v for k, v in options.items() if v not in (None, [], "")})  # fmt: skip

    def iter_records(self, ctx: AdapterContext, category: str, cursor: dict[str, Any] | None, *,
                     source_user_id: str = "") -> Iterator[Page]:  # fmt: skip
        if category == "monitoring":
            yield from self._monitoring(ctx, cursor, source_user_id, since=None)
        elif category == "quality_profiles":
            yield Page(records=[self._quality(p) for p in _rows(get(ctx, "qualityprofile"))])
        elif category == "collections":
            yield Page(records=self._collections(ctx, source_user_id))
        else:
            yield from super().iter_records(ctx, category, cursor, source_user_id=source_user_id)

    def changes_since(self, ctx: AdapterContext, category: str, checkpoint: dict[str, Any] | None, *,
                      source_user_id: str = "") -> Iterator[Page]:  # fmt: skip
        since = parse_time((checkpoint or {}).get("since"))
        if category != "monitoring" or since is None:
            yield from super().changes_since(ctx, category, checkpoint, source_user_id=source_user_id)
            return
        yield from self._monitoring(ctx, None, source_user_id, since=since)

    def _monitoring(self, ctx: AdapterContext, cursor: dict[str, Any] | None, user: str, *,
                    since: datetime | None) -> Iterator[Page]:  # fmt: skip
        state = dict(cursor or {})
        started = state.get("started") or run_marker()
        checkpoint = {"since": started}
        artists = sorted(_rows(get(ctx, "artist")), key=lambda a: int(to_int(a["id"]) or 0))
        tags, roots = self._context(ctx)
        if since is not None:
            changed = {
                to_int(h.get("artistId")) for h in _rows(get(ctx, "history/since", [("date", iso(since))]))
            }
            album_artists = [a for a in artists if to_int(a["id"]) in changed
                             or (parse_time(a.get("added")) or utcnow()) >= since]  # fmt: skip
        else:
            album_artists = artists
        phase = state.get("phase", "artists")
        offset = int(state.get("offset", 0))
        yielded = False
        if phase == "artists":
            while offset < len(artists):
                chunk = artists[offset : offset + ARTIST_PAGE]
                offset += len(chunk)
                more = offset < len(artists)
                following: dict[str, Any] | None = {"phase": "artists" if more else "albums",
                                                    "offset": offset if more else 0, "started": started}  # fmt: skip
                yield Page(records=[self._artist(a, tags, roots, user) for a in chunk], cursor=following,
                           total=len(artists), checkpoint=checkpoint)  # fmt: skip
                yielded = True
            offset = 0
        while offset < len(album_artists):
            chunk = album_artists[offset : offset + ALBUM_ARTISTS_PER_PAGE]
            offset += len(chunk)
            records: list[Any] = []
            for artist in chunk:
                albums = sorted(_rows(get(ctx, "album", [("artistId", artist["id"])])),
                                key=lambda a: int(to_int(a["id"]) or 0))  # fmt: skip
                records += [self._album(a, artist, user) for a in albums if a.get("monitored")]
            following = {"phase": "albums", "offset": offset, "started": started} \
                if offset < len(album_artists) else None  # fmt: skip
            yield Page(records=records, cursor=following, checkpoint=checkpoint)
            yielded = True
        if not yielded:
            yield Page(records=[], checkpoint=checkpoint)

    @staticmethod
    def _quality(profile: dict[str, Any]) -> rec.QualityProfileRecord:
        """A quality profile's own structure, reduced to what describes the rules (names, order, cutoff, scores)."""

        def entry(item: dict[str, Any]) -> dict[str, Any]:
            quality = item.get("quality") if isinstance(item.get("quality"), dict) else None
            inner = [entry(i) for i in item.get("items") or [] if isinstance(i, dict)]
            return {k: v for k, v in (("id", to_int(item.get("id")) if item.get("id") is not None else None),
                                      ("name", rec.text((quality or {}).get("name") or item.get("name"), 100)),
                                      ("quality_id", to_int((quality or {}).get("id")) if quality else None),
                                      ("allowed", bool(item.get("allowed"))),
                                      ("items", inner or None)) if v is not None}  # fmt: skip

        raw = {
            "id": to_int(profile.get("id")),
            "name": rec.text(profile.get("name"), rec.NAME_MAX),
            "upgrade_allowed": bool(profile.get("upgradeAllowed")),
            "cutoff": to_int(profile.get("cutoff")),
            "items": [entry(i) for i in profile.get("items") or [] if isinstance(i, dict)][:100],
            "min_format_score": to_int(profile.get("minFormatScore")),
            "cutoff_format_score": to_int(profile.get("cutoffFormatScore")),
            "format_items": [{"name": rec.text(f.get("name"), 100), "score": to_int(f.get("score"))}
                             for f in profile.get("formatItems") or [] if isinstance(f, dict)][:100],
        }  # fmt: skip
        return rec.QualityProfileRecord(source_id=stable_id("quality", profile["id"]),
                                        name=rec.text(profile.get("name"), rec.NAME_MAX) or f"Profile {profile['id']}",
                                        raw={k: v for k, v in raw.items() if v is not None},
                                        upgrade_allowed=bool(profile.get("upgradeAllowed")))  # fmt: skip

    def _collections(self, ctx: AdapterContext, user: str) -> list[rec.MonitorRecord]:
        """Suggested monitoring profiles: each metadata profile (which release types and statuses Lidarr monitors)
        and each root folder's defaults for new artists (never the folder's path: that's a library)."""
        out: list[rec.MonitorRecord] = []
        for profile in _rows(get(ctx, "metadataprofile")):
            options: dict[str, Any] = {"suggestion": "metadata_profile",
                       "primary_album_types": _allowed_names(profile.get("primaryAlbumTypes"), "albumType"),
                       "secondary_album_types": _allowed_names(profile.get("secondaryAlbumTypes"), "albumType"),
                       "release_statuses": _allowed_names(profile.get("releaseStatuses"), "releaseStatus")}  # fmt: skip
            out.append(rec.MonitorRecord(source_id=stable_id("metadata", profile["id"]), kind="collection",
                                         name=rec.text(profile.get("name"), rec.NAME_MAX) or f"Profile {profile['id']}",
                                         source_user_id=user, monitored=False, options=options))  # fmt: skip
        tags = {int(t["id"]): str(t.get("label") or "")[:100] for t in _rows(get(ctx, "tag"))
                if to_int(t.get("id")) is not None}  # fmt: skip
        for root in self._root_folders(ctx):
            quality, metadata = (
                to_int(root.get("defaultQualityProfileId")),
                to_int(root.get("defaultMetadataProfileId")),
            )
            defaults: dict[str, Any] = {"suggestion": "root_folder_defaults",
                       "root_folder_source_id": stable_id("rootfolder", root["id"]),
                       "monitor": _choice(root.get("defaultMonitorOption"), MONITOR_OPTIONS),
                       "monitor_new_items": _choice(root.get("defaultNewItemMonitorOption"), MONITOR_NEW),
                       "quality_profile_source_id": stable_id("quality", quality) if quality else None,
                       "metadata_profile_source_id": stable_id("metadata", metadata) if metadata else None,
                       "tags": names(tags.get(t, "") for t in root.get("defaultTags") or [] if isinstance(t, int))}  # fmt: skip
            label = rec.text(root.get("name"), rec.NAME_MAX) or f"Root folder {root['id']}"
            out.append(rec.MonitorRecord(source_id=stable_id("rootfolder-defaults", root["id"]), kind="collection",
                                         name=f"{label} (defaults for new artists)"[: rec.NAME_MAX],
                                         source_user_id=user, monitored=False,
                                         profile_source_id=defaults["quality_profile_source_id"],
                                         options={k: v for k, v in defaults.items() if v not in (None, [], "")}))  # fmt: skip
        return out

    # --- previews --------------------------------------------------------------------------------------------

    def estimate(self, ctx: AdapterContext, category: str, options: dict[str, Any]) -> CategoryEstimate:
        if category == "monitoring":
            artists = _rows(get(ctx, "artist"))
            monitored = sum(1 for a in artists if a.get("monitored"))
            albums = sum(to_int((a.get("statistics") or {}).get("albumCount")) or 0 for a in artists
                         if isinstance(a.get("statistics"), dict))  # fmt: skip
            return CategoryEstimate(category=category, records=len(artists),
                                    details={"artists": len(artists), "monitored_artists": monitored,
                                             "albums": albums},
                                    warnings=["Monitoring is imported paused: you activate it after reviewing the "
                                              "expected requests."])  # fmt: skip
        if category == "quality_profiles":
            return CategoryEstimate(category=category, records=len(_rows(get(ctx, "qualityprofile"))))
        if category == "collections":
            count = len(_rows(get(ctx, "metadataprofile"))) + len(self._root_folders(ctx))
            return CategoryEstimate(category=category, records=count)
        return CategoryEstimate(category=category)


ADAPTERS = (LidarrAdapter(),)
