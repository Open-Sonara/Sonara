"""Discovery actions: find the original of a version, other versions, music videos, related artists, similar tracks
and an album's missing tracks, and add a recording to a wishlist.

Every action calls the service its API route calls (``api/v1/external_discovery.py``, ``versions.py``,
``videos.py``, ``recommendations.py``, ``providers.py``). Lists come out as ``items`` (plain dicts) and ``count``,
ready for For Each. Library tracks carry ``track_id``; recordings found on music services carry ``recording_id``
(an external recording), which "Add to wishlist" and "Queue authorized acquisition" (search mode) accept.

Actions that also ask music services have ``dry_run = "simulated"``; their dry run still returns the part that only
reads the library (or what was found earlier), so a test run shows real items without contacting anyone.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from sonara.models import Album, Artist, DiscoveryCandidate, ExternalRecording, Track
from sonara.services.flow import expr
from sonara.services.flow.entities import as_uuid
from sonara.services.flow.nodes import Field, NodeResult, NodeType, Option, Produced, StepError, node
from sonara.services.flow.nodes._common import (
    AS_USER,
    TRACK,
    check_person,
    person,
    quote,
    service_errors,
    title,
    track,
)

if TYPE_CHECKING:
    from sonara.models import User
    from sonara.services.flow.runtime import RunContext

LIST_PRODUCES = (Produced("items", "list", "Found"), Produced("count", "number", "How many"))
SOURCES = (
    Option("library", "The library only"),
    Option("services", "Music services only"),
    Option("both", "The library and music services"),
)
# catalog services that can look an album up by name (providers.search kind "album" + providers.preview)
ALBUM_SERVICES = (
    Option("none", "None: track numbers in the library only"),
    Option("deezer", "Deezer"),
    Option("apple_music", "Apple Music"),
    Option("tidal", "TIDAL"),
    Option("jamendo", "Jamendo"),
    Option("soundcloud", "SoundCloud"),
)
LIMIT = Field("limit", "At most", "number", default=10, min=1, max=50, expressions=False)


def _version_options() -> tuple[Option, ...]:
    from sonara.services.versions.detect import NAMES

    return tuple(Option(slug, name) for slug, name in NAMES.items() if slug not in ("original", "unknown"))


def _optional_person(config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
    """``as_user`` may be given in system workflows (then it's used where a person is needed), never elsewhere."""
    if scope != "system" and config.get("as_user") not in (None, ""):
        return [("as_user", "Only system workflows choose a person: this workflow acts for its owner.")]
    return []


def _maybe_person(ctx: RunContext, config: dict[str, Any], permission: str | None = None) -> User | None:
    if not ctx.is_system or config.get("as_user") not in (None, ""):
        return person(ctx, config, permission=permission)
    return None


def _visible_tracks(ctx: RunContext, ids: list[uuid.UUID]) -> list[uuid.UUID]:
    """The ids the acting person may see, in order (the step's session has their content restrictions)."""
    if not ids:
        return []
    seen = set(ctx.db.scalars(select(Track.id).where(Track.id.in_(ids))))
    return [i for i in ids if i in seen and ctx.entity("track", i) is not None]


def _track_item(ctx: RunContext, track_id: uuid.UUID, **extra: Any) -> dict[str, Any]:
    info = ctx.entity("track", track_id) or {}
    return {"track_id": str(track_id), "title": info.get("title"), "artist": info.get("artist"),
            "album": info.get("album"), "source": "library", **extra}  # fmt: skip


def _recording_item(row: ExternalRecording, **extra: Any) -> dict[str, Any]:
    return {"recording_id": str(row.id), "title": row.title, "artists": list(row.artists or []),
            "artist": row.artists[0] if row.artists else None, "album": row.album, "duration_ms": row.duration_ms,
            "isrc": row.isrc, "local_track_id": str(row.local_track_id) if row.local_track_id else None,
            "source": "services", **extra}  # fmt: skip


def _artist(ctx: RunContext, config: dict[str, Any]) -> Artist:
    """The artist chosen, or the first primary artist of the chosen track (as the owner sees them)."""
    artist_id = as_uuid(config.get("artist_id"))
    if artist_id is None and config.get("track_id") not in (None, ""):
        found = track(ctx, config.get("track_id"))
        artist_id = found.primary_artists[0].id if found.primary_artists else None
    if artist_id is None:
        raise StepError("config_invalid", "Choose an artist or a track.", retry=False)
    artist = ctx.db.scalar(select(Artist).where(Artist.id == artist_id))
    if artist is None:
        raise StepError(
            "not_found", "The artist doesn't exist, or the workflow's owner can't see it.", retry=False
        )
    return artist


def _sources(ctx: RunContext, user: User | None) -> list[Any]:
    from sonara.services.external_discovery import engine
    from sonara.services.external_discovery import sources as src

    prefs = engine.preferences(ctx.db, user) if user is not None else None
    return src.available(ctx.db, list(prefs.providers or []) if prefs is not None else None)


def _result(items: list[dict[str, Any]], **extra: Any) -> NodeResult:
    return NodeResult(output={"items": items, "count": len(items), **extra})


# --- original recordings -----------------------------------------------------------------------------------------


@node
class FindOriginal(NodeType):
    type = "action.discover.find_original"
    category = "action"
    group = "Discovery"
    label = "Find original recording"
    description = "For a cover, remix, nightcore edit or other version: is its original in the library? If not, " \
                  "search the enabled music services for it (Sonara's original-recording search) and list the " \
                  "candidates (their recording ids work with Add to wishlist and Queue acquisition)."  # fmt: skip
    icon = "search"
    fields = (
        TRACK,
        Field("search", "Search the music services", "boolean", default=True, expressions=False,
              help="Off: only list the candidates found earlier."),
    )  # fmt: skip
    produces = (
        Produced("status", "text", "in_library, missing or not_a_version"),
        Produced("original_track_id", "text", "The original in the library"),
        Produced("title", "text", "The original's title"),
        Produced("artist", "text", "The original artist"),
        *LIST_PRODUCES,
    )
    permission = "library.stream"
    idempotent = True  # candidates are stored in the step's transaction; the searches only read
    dry_run = "simulated"
    lease_s = 900

    def _outcome(self, ctx: RunContext, found: Track, search: bool) -> NodeResult:
        from sonara.services.external_discovery import originals

        with service_errors():
            if search:
                from sonara.services import demo

                if ctx.owner is not None:
                    demo.refuse(ctx.owner, "shared_changes")
                originals.search(ctx.db, found)
            info = originals.original_info(ctx.db, found)
            state = "not_a_version" if not info["is_version"] else (
                "missing" if info["missing"] or info["original"] is None else "in_library")  # fmt: skip
            rows = originals.candidates(ctx.db, found) if state == "missing" else []
            recs = {r.id: r for r in ctx.db.scalars(select(ExternalRecording).where(
                ExternalRecording.id.in_([c.recording_id for c in rows])))} if rows else {}  # fmt: skip
        items = [_recording_item(recs[c.recording_id], candidate_id=str(c.id), confidence=c.confidence,
                                 providers=list(c.providers or []))
                 for c in rows if c.recording_id in recs]  # fmt: skip
        original = info["original"]
        original_id = original.id if original is not None and _visible_tracks(ctx, [original.id]) else None
        return _result(items, status=state, original_track_id=str(original_id) if original_id else None,
                       title=info["title"], artist=info["artist"])  # fmt: skip

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        if not config.get("search", True):
            return f"List the original-recording candidates found earlier for {quote(title(ctx, config.get('track_id')))}"
        return f"Search the enabled music services for the original of {quote(title(ctx, config.get('track_id')))}"

    def simulate(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        result = self._outcome(ctx, track(ctx, config.get("track_id")), search=False)
        result.output = {"simulated": True, "would": self.describe(ctx, config), **result.output}
        result.simulated = True
        return result

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        return self._outcome(ctx, track(ctx, config.get("track_id")), search=bool(config.get("search", True)))


# --- other versions ------------------------------------------------------------------------------------------------


@node
class FindVersions(NodeType):
    type = "action.discover.find_versions"
    category = "action"
    group = "Discovery"
    label = "Find covers, nightcore versions and remixes"
    description = "Other versions of the song: those in the library (recording relationships and version types) " \
                  "and those Sonara's reverse discovery found on music services for this track (the track page's " \
                  "list). With “Search the music services now” on, the enabled music services are searched for " \
                  "this track's versions first (Sonara's reverse discovery search; nothing is downloaded). Library " \
                  "items carry track_id (for Add to playlist), found ones recording_id (for Add to wishlist and " \
                  "Queue acquisition)."  # fmt: skip
    icon = "copy"
    fields = (
        TRACK,
        Field("version_types", "Kinds", "multiselect", default=["cover", "nightcore", "remix"],
              options=_version_options(), expressions=False, help="Empty: every kind of version."),
        Field("source", "Where", "select", default="both", options=SOURCES, expressions=False),
        Field("search", "Search the music services now", "boolean", default=False, expressions=False,
              help="Off: only versions found earlier are listed. On: the services are searched first (it counts "
                   "against the music services' limits)."),
        Field("limit", "At most (searched now)", "number", default=10, min=1, max=50, expressions=False,
              show_if={"field": "search", "equals": True}),
        AS_USER,
    )  # fmt: skip
    produces = (*LIST_PRODUCES, Produced("library_count", "number", "In the library"),
                Produced("suggested_count", "number", "Found on music services"),
                Produced("searched", "number", "Found by this search"))  # fmt: skip
    permission = "library.view"
    idempotent = True  # suggestions are stored in the step's transaction; the searches only read
    dry_run = "simulated"  # a dry run lists what's known without searching
    lease_s = 900

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        return _optional_person(config, scope)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        name = quote(title(ctx, config.get("track_id")))
        if config.get("search") and (config.get("source") or "both") != "library":
            return f"Search the enabled music services for other versions of {name}, then list them"
        return f"List other versions of {name}"

    def simulate(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        result = self.run(ctx, {**config, "search": False})
        result.output = {"simulated": True, "would": self.describe(ctx, config), **result.output}
        result.simulated = True
        return result

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.versions import detect, views
        from sonara.services.versions.service import active_types

        found = track(ctx, config.get("track_id"))
        wanted = {str(v) for v in config.get("version_types") or []}
        source = config.get("source") or "both"
        user = _maybe_person(ctx, config)
        searched = 0
        if config.get("search") and source in ("services", "both"):
            from sonara.services import demo

            if ctx.owner is not None:
                demo.refuse(ctx.owner, "shared_changes")
            limit = max(1, min(50, int(config.get("limit") or 10)))
            with service_errors():
                searched = find_versions_on_services(ctx.db, found, user=user, limit=limit)

        def keep(kinds: list[str] | set[str]) -> bool:
            return not wanted or bool(wanted & set(kinds))

        library: list[dict[str, Any]] = []
        if source in ("library", "both"):
            with service_errors():
                v = views.track_versions(ctx.db, found)
                derived = {t.id: t for _, t in v.derivatives}
                kinds = active_types(ctx.db, list(derived))
            entries: list[tuple[uuid.UUID, list[str], str, str]] = [
                (e.track.id, list(e.types), e.relation, e.status) for e in v.others
            ]
            entries += [(t.id, kinds.get(t.id, []), "derivative", r.status) for r, t in v.derivatives]
            visible = set(_visible_tracks(ctx, [e[0] for e in entries]))
            seen: set[uuid.UUID] = set()
            for track_id, types, relation, status in entries:
                if track_id in seen or track_id not in visible or not keep(types):
                    continue
                seen.add(track_id)
                library.append(
                    _track_item(ctx, track_id, version_types=types, relation=relation, status=status)
                )
        suggested: list[dict[str, Any]] = []
        if source in ("services", "both") and user is not None:
            rows = list(ctx.db.scalars(select(DiscoveryCandidate).where(
                DiscoveryCandidate.user_id == user.id, DiscoveryCandidate.section == "alternative_versions",
                DiscoveryCandidate.related_track_id == found.id).order_by(DiscoveryCandidate.score.desc())))  # fmt: skip
            recs = {r.id: r for r in ctx.db.scalars(select(ExternalRecording).where(
                ExternalRecording.id.in_([c.recording_id for c in rows])))} if rows else {}  # fmt: skip
            for c in rows:
                rec = recs.get(c.recording_id)
                slugs = sorted(detect.parse(rec.title).slugs) if rec is not None else []
                if rec is not None and keep(slugs):
                    suggested.append(_recording_item(rec, version_types=slugs, candidate_id=str(c.id)))
        return _result(
            [*library, *suggested],
            library_count=len(library),
            suggested_count=len(suggested),
            searched=searched,
        )


def find_versions_on_services(db: Any, found: Track, *, user: User | None, limit: int) -> int:
    """Search the enabled music services for other versions of ``found`` for a person (reverse discovery's
    per-track search, ``external_discovery.reverse.find_versions``); what it finds is listed from
    ``discovery_candidates``. Returns how many it found."""
    from sonara.services.external_discovery import reverse

    if user is None:
        raise StepError("needs_person", "Searching music services for versions is done for a person: run the "
                        "workflow as someone (system workflows: choose who it runs as).", retry=False)  # fmt: skip
    return len(reverse.find_versions(db, found, user=user, limit=limit))


# --- music videos ------------------------------------------------------------------------------------------------


@node
class FindVideos(NodeType):
    type = "action.discover.find_videos"
    category = "action"
    group = "Discovery"
    label = "Find music videos"
    description = "Searches for the track's music videos the way Sonara's own matching does (MusicBrainz links, " \
                  "a YouTube search, music video modules): a clear official video is linked, everything else " \
                  "waits in Videos → Review. Lists the track's videos afterwards; their watch links work with " \
                  "Queue acquisition (video)."  # fmt: skip
    icon = "video"
    fields = (TRACK,)
    produces = (*LIST_PRODUCES, Produced("found", "number", "New suggestions or links"),
                Produced("confirmed_video_id", "text", "The linked (confirmed) video"))  # fmt: skip
    permission = "metadata.edit"
    idempotent = True  # links are stored in the step's transaction; the searches only read
    dry_run = "simulated"
    lease_s = 900

    def _items(self, ctx: RunContext, track_id: uuid.UUID) -> list[dict[str, Any]]:
        from sonara.services.videos import service as videos

        out = []
        for link in videos.links_for(ctx.db, track_id):
            video, playback = link["video"], link["video"].get("playback") or {}
            out.append({"video_id": video["id"], "title": video["title"], "kind": video["kind"],
                        "official": video["official"], "source": video["source"], "channel": video["channel"],
                        "url": playback.get("watch_url"), "status": link["status"],
                        "confidence": link["confidence"], "local_copy": video["local_copy"]})  # fmt: skip
        return out

    def _result(self, ctx: RunContext, track_id: uuid.UUID, found: int) -> NodeResult:
        items = self._items(ctx, track_id)
        confirmed = next((i["video_id"] for i in items if i["status"] == "confirmed"), None)
        return _result(items, found=found, confirmed_video_id=confirmed)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Search for music videos of {quote(title(ctx, config.get('track_id')))} (suggestions go to review)"

    def simulate(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        result = self._result(ctx, track(ctx, config.get("track_id")).id, 0)
        result.output = {"simulated": True, "would": self.describe(ctx, config), **result.output}
        result.simulated = True
        return result

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.videos import service as videos

        found = track(ctx, config.get("track_id"))
        with service_errors():
            links = videos.match_track(ctx.db, found)
        return self._result(ctx, found.id, len(links))


# --- related artists ---------------------------------------------------------------------------------------------


@node
class FindRelatedArtists(NodeType):
    type = "action.discover.related_artists"
    category = "action"
    group = "Discovery"
    label = "Find related artists"
    description = "Artists like this one: in the library (alike in genre and mood, played by the same people, " \
                  "credited together) and, if chosen, similar artists the enabled discovery services know."  # fmt: skip
    icon = "users"
    fields = (
        Field("artist_id", "Artist", "artist", help="Or leave empty to use the track's artist."),
        Field("track_id", "Track", "track", default="{{trigger.track.id}}"),
        Field("source", "Where", "select", default="library", options=SOURCES, expressions=False),
        LIMIT,
        AS_USER,
    )  # fmt: skip
    produces = (*LIST_PRODUCES, Produced("artist", "text", "The artist"))
    permission = "library.view"
    idempotent = True
    dry_run = "simulated"  # the library part runs in dry runs too; services are only asked for real

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        return _optional_person(config, scope)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        where = {"library": "in the library", "services": "on music services"}.get(
            str(config.get("source")), "in the library and on music services"
        )
        return f"Find artists related to the chosen artist {where}"

    def _library(self, ctx: RunContext, artist: Artist, limit: int) -> list[dict[str, Any]]:
        from sonara.services.discovery import recommend

        with service_errors():
            found = recommend.related_artists(ctx.db, artist.id, limit=limit)
        ids = [a for a, _, _ in found]
        names = (
            dict(ctx.db.execute(select(Artist.id, Artist.name).where(Artist.id.in_(ids))).all())
            if ids
            else {}
        )
        return [{"artist_id": str(a), "name": names[a], "score": round(s, 3), "reasons": list(r), "source": "library"}
                for a, s, r in found if a in names]  # fmt: skip

    def _limit(self, config: dict[str, Any]) -> int:
        return int(expr.to_number(config.get("limit")) or 10)

    def simulate(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        artist = _artist(ctx, config)
        items = self._library(ctx, artist, self._limit(config)) if config.get("source") != "services" else []
        result = _result(items, artist=artist.name)
        result.output = {"simulated": True, "would": self.describe(ctx, config), **result.output}
        result.simulated = True
        return result

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        artist, limit, source = _artist(ctx, config), self._limit(config), config.get("source") or "library"
        items = self._library(ctx, artist, limit) if source in ("library", "both") else []
        if source in ("services", "both"):
            known = {str(i["name"]).casefold() for i in items} | {artist.name.casefold()}
            for src in _sources(ctx, _maybe_person(ctx, config)):
                for ext in src.similar_artists(artist.name, limit=limit):
                    if ext.name.casefold() in known:
                        continue
                    known.add(ext.name.casefold())
                    items.append({"name": ext.name, "provider": ext.provider, "url": ext.url,
                                  "external_id": ext.external_id, "relation": ext.relation, "source": "services"})  # fmt: skip
        return _result(items, artist=artist.name)


# --- similar tracks ----------------------------------------------------------------------------------------------


@node
class FindSimilarTracks(NodeType):
    type = "action.discover.similar_tracks"
    category = "action"
    group = "Discovery"
    label = "Find similar tracks"
    description = "Tracks like this one: from the library (the same picks as track radio, tuned to the person's " \
                  "taste) and, if chosen, similar songs the enabled discovery services know (recordings outside " \
                  "the library, usable with Add to wishlist)."  # fmt: skip
    icon = "radio"
    fields = (
        TRACK,
        Field("source", "Where", "select", default="library", options=SOURCES, expressions=False),
        LIMIT,
        AS_USER,
    )  # fmt: skip
    produces = LIST_PRODUCES
    permission = "library.stream"
    idempotent = True  # recordings found on services are stored in the step's transaction
    dry_run = "simulated"  # the library part runs in dry runs too

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        return check_person(config, scope)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Find tracks similar to {quote(title(ctx, config.get('track_id')))}"

    def _library(self, ctx: RunContext, user: User, found: Track, limit: int) -> list[dict[str, Any]]:
        from sonara.services.discovery import recommend

        with service_errors():
            ids = recommend.track_radio(ctx.db, user, found.id, limit=limit, exclude={found.id})
        return [_track_item(ctx, i) for i in _visible_tracks(ctx, ids)[:limit]]

    def simulate(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        user, found = person(ctx, config), track(ctx, config.get("track_id"))
        limit = int(expr.to_number(config.get("limit")) or 10)
        items = self._library(ctx, user, found, limit) if config.get("source") != "services" else []
        result = _result(items)
        result.output = {"simulated": True, "would": self.describe(ctx, config), **result.output}
        result.simulated = True
        return result

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.external_discovery import engine

        user, found = person(ctx, config), track(ctx, config.get("track_id"))
        limit, source = int(expr.to_number(config.get("limit")) or 10), config.get("source") or "library"
        items = self._library(ctx, user, found, limit) if source in ("library", "both") else []
        if source in ("services", "both"):
            artist = found.primary_artists[0].name if found.primary_artists else ""
            seen: set[uuid.UUID] = set()
            for src in _sources(ctx, user):
                for ext in src.similar_tracks(artist, found.title, limit=limit):
                    with service_errors():
                        row = engine.upsert_recording(ctx.db, ext)
                    if row.id in seen:
                        continue
                    seen.add(row.id)
                    items.append(_recording_item(row, provider=ext.provider, url=ext.url))
        return _result(items)


# --- missing album tracks ----------------------------------------------------------------------------------------


@node
class FindMissingAlbumTracks(NodeType):
    type = "action.discover.missing_album_tracks"
    category = "action"
    group = "Discovery"
    label = "Find missing album tracks"
    description = "Which tracks of an album aren't in the library: the positions of its edition's tracklist no " \
                  "owned recording satisfies when Sonara Collections knows the album (source collections), " \
                  "otherwise track numbers missing below the album's track count (source tags); and, with a music " \
                  "service chosen, the songs of the album's tracklist on that service that don't match a library " \
                  "track (Sonara's link preview and matching)."  # fmt: skip
    icon = "disc"
    fields = (
        Field("album_id", "Album", "album", required=True, default="{{trigger.track.album_id}}"),
        Field("service", "Compare with", "select", default="none", options=ALBUM_SERVICES, expressions=False),
        AS_USER,
    )  # fmt: skip
    produces = (*LIST_PRODUCES, Produced("missing_numbers", "list", "Missing track numbers"),
                Produced("missing_positions", "list", "Missing positions (disc, position, title)"),
                Produced("source", "text", "Counted from (collections or tags)"),
                Produced("album", "text", "Album"), Produced("service_album_url", "text", "Album on the service"))  # fmt: skip
    permission = "library.view"
    idempotent = True
    dry_run = "simulated"  # the library part runs in dry runs too

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        problems = _optional_person(config, scope)
        if (
            scope == "system"
            and config.get("service") not in (None, "", "none")
            and not config.get("as_user")
        ):
            problems.append(("as_user", "Comparing with a music service needs a person in system workflows."))
        return problems

    def _album(self, ctx: RunContext, config: dict[str, Any]) -> Album:
        album_id = as_uuid(config.get("album_id"))
        if album_id is None:
            raise StepError("config_invalid", "Choose an album.", retry=False)
        album = ctx.db.scalar(select(Album).where(Album.id == album_id))
        if album is None:
            raise StepError(
                "not_found", "The album doesn't exist, or the workflow's owner can't see it.", retry=False
            )
        return album

    def _numbers(self, ctx: RunContext, album: Album) -> list[int]:
        """Track numbers below the album's track count that no library track of a single-disc album has."""
        if not album.total_tracks or (album.total_discs or 1) > 1:
            return []
        have = set(ctx.db.scalars(select(Track.track_number).where(Track.album_id == album.id,
                                                                   Track.available.is_(True))))  # fmt: skip
        return [n for n in range(1, min(album.total_tracks, 999) + 1) if n not in have]

    def _missing(self, ctx: RunContext, config: dict[str, Any], album: Album) -> dict[str, Any]:
        """Phase 35: Sonara Collections' missing positions when it knows the album's tracklist (``source``
        ``collections``), otherwise the tagged track numbers (``tags``)."""
        from sonara.models import User as Person
        from sonara.services.collections import flow as collections_flow

        viewer = ctx.owner
        if viewer is None and as_uuid(config.get("as_user")) is not None:
            viewer = ctx.db.get(Person, as_uuid(config.get("as_user")))
        if viewer is None and ctx.workflow.created_by_id is not None:
            viewer = ctx.db.get(Person, ctx.workflow.created_by_id)
        positions = collections_flow.album_missing(ctx.db, viewer, album)
        if positions is not None:
            numbers = [p["position"] for p in positions if p["disc_number"] == 1 and p["position"]]
            return {"missing_numbers": numbers, "missing_positions": positions, "source": "collections"}
        numbers = self._numbers(ctx, album)
        return {"missing_numbers": numbers, "source": "tags" if album.total_tracks else None,
                "missing_positions": [{"disc_number": 1, "position": n, "title": None} for n in numbers]}  # fmt: skip

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        service = next((o.label for o in ALBUM_SERVICES if o.value == config.get("service")), None)
        tail = (
            f" and compare it with its tracklist on {service}"
            if service and config.get("service") != "none"
            else ""
        )
        return f"List the chosen album's missing track numbers{tail}"

    def simulate(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        album = self._album(ctx, config)
        return NodeResult(output={"simulated": True, "would": self.describe(ctx, config), "items": [], "count": 0,
                                  **self._missing(ctx, config, album), "album": album.title,
                                  "service_album_url": None}, simulated=True)  # fmt: skip

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.providers.catalog.base import ExternalTrack
        from sonara.services import providers
        from sonara.services.external_discovery import engine
        from sonara.services.library.text import fold

        album = self._album(ctx, config)
        missing = self._missing(ctx, config, album)
        service = str(config.get("service") or "none")
        if service == "apple":  # workflows saved before the option named the provider's id (apple_music)
            service = "apple_music"
        if service == "none":
            return _result([], **missing, album=album.title, service_album_url=None)
        user = person(ctx, config)
        artist = album.album_artist.name if album.album_artist else ""
        try:
            hits = providers.search(ctx.db, user, service, f"{artist} {album.title}".strip(), "album", 5)
            best = next((h for h in hits if fold(str(h.get("name") or "")) == fold(album.title)), None)
            if best is None or not best.get("url"):
                return _result([], **missing, album=album.title, service_album_url=None)
            preview = providers.preview(ctx.db, user, str(best["url"]))
        except providers.ProviderProblem as exc:
            raise StepError(f"provider_{exc.code}", exc.message,
                            retry=exc.code not in ("disabled", "unknown_provider", "unsupported", "auth_required")) from exc  # fmt: skip
        items = []
        for entry in preview["items"]:
            if entry["match"]["status"] != "unmatched":
                continue
            data = entry["track"]
            ext = ExternalTrack(**{k: data.get(k) for k in ExternalTrack.__slots__ if k in data})
            with service_errors():
                row = engine.upsert_recording(ctx.db, ext)
            items.append(_recording_item(row, provider=ext.provider, url=ext.url))
        return _result(items, **missing, album=album.title, service_album_url=best["url"])


# --- wishlist ----------------------------------------------------------------------------------------------------


@node
class AddToWishlist(NodeType):
    type = "action.discover.add_to_wishlist"
    category = "action"
    group = "Discovery"
    label = "Add recording to wishlist"
    description = "Adds a recording found by discovery (its recording id), or a title and artist, to the " \
                  "person's wishlist. Sonara follows it until it arrives in the library; nothing is downloaded."  # fmt: skip
    icon = "heart"
    fields = (
        Field("recording_id", "Recording (from discovery)", "text", placeholder="{{item.recording_id}}"),
        Field("title", "Or a title", "template"),
        Field("artist", "and its artist", "template"),
        Field("album", "Album", "template"),
        Field("note", "Note", "template"),
        AS_USER,
    )
    produces = (Produced("item_id", "text", "Wishlist entry"), Produced("status", "text", "Its status"),
                Produced("created", "boolean", "Newly added"), Produced("title", "text", "Title"))  # fmt: skip
    permission = "library.stream"
    idempotent = True  # the entry is written in the step's transaction (and never added twice)

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        problems = check_person(config, scope)
        if not config.get("recording_id") and not (config.get("title") and config.get("artist")):
            problems.append(("recording_id", "Give a recording id, or a title and an artist."))
        return problems

    def _what(self, ctx: RunContext, config: dict[str, Any]) -> tuple[uuid.UUID | None, str, list[str]]:
        recording_id = as_uuid(config.get("recording_id"))
        if config.get("recording_id") not in (None, "") and recording_id is None:
            raise StepError("config_invalid", "The recording id isn't valid.", retry=False)
        if recording_id is not None:
            rec = ctx.db.get(ExternalRecording, recording_id)
            if rec is None:
                raise StepError("not_found", "That recording isn't known (it comes from discovery results).",
                                retry=False)  # fmt: skip
            return recording_id, rec.title, list(rec.artists or [])
        artists = config.get("artist")
        names = (
            [expr.to_text(a).strip() for a in artists]
            if isinstance(artists, list)
            else [expr.to_text(artists).strip()]
        )
        return None, expr.to_text(config.get("title")).strip(), [n for n in names if n]

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        _, name, artists = self._what(ctx, config)
        return f"Add {quote(name)}{' by ' + ', '.join(artists) if artists else ''} to the wishlist"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.models import WishlistItem
        from sonara.services.external_discovery import wishlist

        user = person(ctx, config, permission=self.permission)
        recording_id, name, artists = self._what(ctx, config)
        before = (
            ctx.db.scalar(select(WishlistItem.id).where(WishlistItem.user_id == user.id,
                                                        WishlistItem.recording_id == recording_id))
            if recording_id is not None else None
        )  # fmt: skip
        album, note = expr.to_text(config.get("album")).strip(), expr.to_text(config.get("note")).strip()
        with service_errors():
            item = wishlist.add(ctx.db, user, recording_id=recording_id, title=name or None, artists=artists,
                                album=album or None, note=note or None)  # fmt: skip
        return NodeResult(output={"item_id": str(item.id), "status": item.status, "created": before is None,
                                  "title": item.title})  # fmt: skip
