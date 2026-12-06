"""Spotify data export (``spotify_export``; builder MH, decisions §13).

An uploaded ZIP (or its JSON files) from Spotify's "Download your data", read through ``archives.open_archive`` and
streamed (``parsing.iter_json_array``), never loaded whole:

* **Extended streaming history** (``Streaming_History_Audio_*.json``, older ``endsong_*.json``): one
  ``ListenRecord`` per entry. ``ts`` is when the stream **ended**, so ``started_at = ts - ms_played`` (exact to the
  millisecond); ``played_ms`` is ``ms_played``; ``counted`` is left to Sonara's own rule; ``skipped`` only when the
  entry says so; ``spotify_track_uri`` becomes the ``spotify`` provider id; ``platform`` the device label. The IP
  address, user agent, country and username are dropped and never stored. Podcast episodes, audiobooks, entries
  without track details and the video history (``Streaming_History_Video_*.json``) are skipped with their reason.
* **Account data** streaming history (``StreamingHistory*.json``, ``StreamingHistory_music_*.json``): names only,
  ``endTime`` to the minute (UTC), so ``time_precision='minute'`` and ``started_at = endTime - msPlayed``. When the
  same uploads hold the extended history too, these plays are skipped as superseded (the extended history has them
  with exact times and Spotify ids). Podcast files are skipped.
* ``Playlist*.json`` → ``PlaylistRecord`` (local files kept by name, episodes left out); ``YourLibrary.json`` saved
  tracks and albums → ``FavoriteRecord``, followed artists → ``FollowRecord``, for ML's writers.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import timedelta
from typing import IO, Any, ClassVar
from urllib.parse import unquote_plus

from sonara.services.library.text import search_key
from sonara.services.migrate import parsing
from sonara.services.migrate import records as rec
from sonara.services.migrate.adapters import export_common as ec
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

DEVICE_MAX = 120
_SPOTIFY_ID = re.compile(r"(?:spotify:(?:track|album|artist):|open\.spotify\.com/(?:intl-[a-z-]+/)?"
                         r"(?:track|album|artist)/)([A-Za-z0-9]{22})")  # fmt: skip
_EXTENDED = re.compile(r"^(streaming_history_audio_.*|endsong.*)\.json$")
_VIDEO = re.compile(r"^streaming_history_video_.*\.json$")
_ACCOUNT_MUSIC = re.compile(r"^streaminghistory(_music_)?\d*\.json$")
_ACCOUNT_PODCAST = re.compile(r"^streaminghistory_podcast_\d*\.json$")
_PLAYLISTS = re.compile(r"^playlist\d*\.json$")
_LIBRARY = "yourlibrary.json"

PARTIAL_ACCOUNT_ONLY = (
    "Only track and artist names to the minute: request the extended streaming history for exact times and "
    "Spotify ids."
)
PARTIAL_EXTENDED = "Podcast episodes, audiobooks, videos and plays without track details are left out."


def _base(name: str) -> str:
    return ec.basename(name).lower()


def _spotify_id(value: Any) -> str | None:
    match = _SPOTIFY_ID.search(str(value or ""))
    return match.group(1) if match else None


def _is_history(name: str) -> bool:
    base = _base(name)
    return bool(_EXTENDED.match(base) or _VIDEO.match(base) or _ACCOUNT_MUSIC.match(base)
                or _ACCOUNT_PODCAST.match(base))  # fmt: skip


def _is_extended(name: str) -> bool:
    return bool(_EXTENDED.match(_base(name)))


def _is_playlists(name: str) -> bool:
    return bool(_PLAYLISTS.match(_base(name)))


def _is_library(name: str) -> bool:
    return _base(name) == _LIBRARY


def _extended_listen(entry: dict[str, Any], source_user_id: str) -> Any:
    """One extended-history entry as a ``ListenRecord`` or a ``SkippedItem`` (personal fields never read)."""
    ended = hc.utc_from_iso(entry.get("ts"))
    track_uri = entry.get("spotify_track_uri")
    title = entry.get("master_metadata_track_name")
    artist = entry.get("master_metadata_album_artist_name")
    played = hc.to_int(entry.get("ms_played"))
    event_id = hc.stable_id("ext", entry.get("ts"), track_uri or hc.name_key(hc.text(title), hc.text(artist)),
                            entry.get("ms_played"))  # fmt: skip
    if entry.get("spotify_episode_uri") or entry.get("episode_name") or entry.get("episode_show_name"):
        return hc.SkippedItem(event_id, "episode")
    if any(entry.get(k) for k in ("audiobook_uri", "audiobook_title", "audiobook_chapter_uri",
                                  "audiobook_chapter_title")):  # fmt: skip
        return hc.SkippedItem(event_id, "audiobook")
    if not hc.text(title):
        return hc.SkippedItem(event_id, "no_metadata")
    if ended is None:
        return hc.SkippedItem(event_id, "no_time")
    spotify_id = _spotify_id(track_uri)
    track = hc.track(title, [artist] if artist else [], entry.get("master_metadata_album_album_name"),
                     provider_ids={"spotify": spotify_id} if spotify_id else None)  # fmt: skip
    started = ended - timedelta(milliseconds=played) if played is not None else ended
    return rec.ListenRecord(source_event_id=event_id, started_at=started, track=track,
                            source_user_id=source_user_id, time_precision="second", played_ms=played,
                            skipped=True if entry.get("skipped") is True else None,
                            device_label=hc.text(entry.get("platform"), DEVICE_MAX))  # fmt: skip


def _account_listen(entry: dict[str, Any], source_user_id: str, superseded: bool) -> Any:
    end_raw = entry.get("endTime")
    title, artist = entry.get("trackName"), entry.get("artistName")
    event_id = hc.stable_id("acct", end_raw, artist, title, entry.get("msPlayed"))
    if superseded:
        return hc.SkippedItem(event_id, "superseded")
    if not hc.text(title):
        return hc.SkippedItem(event_id, "no_metadata")
    ended = hc.utc_from_iso(end_raw)
    if ended is None:
        return hc.SkippedItem(event_id, "no_time")
    played = hc.to_int(entry.get("msPlayed"))
    started = ended - timedelta(milliseconds=played) if played is not None else ended
    return rec.ListenRecord(source_event_id=event_id, started_at=started, track=hc.track(title, [artist] if artist
                            else []), source_user_id=source_user_id, time_precision="minute",
                            played_ms=played)  # fmt: skip


def _history_parser(source_user_id: str, superseded: bool) -> hc.ParseFn:
    def parse(name: str, stream: IO[bytes]) -> Iterator[Any]:
        base = _base(name)
        video = bool(_VIDEO.match(base))
        podcast = bool(_ACCOUNT_PODCAST.match(base))
        extended = video or bool(_EXTENDED.match(base))
        for entry in parsing.iter_json_array(stream, "item"):
            if not isinstance(entry, dict):
                yield ValueError(f"{base}: an entry isn't an object")
                continue
            if extended:
                item = _extended_listen(entry, source_user_id)
                if video and not isinstance(item, hc.SkippedItem):
                    item = hc.SkippedItem(item.source_event_id, "video")
                yield item
            elif podcast:
                yield hc.SkippedItem(hc.stable_id("acct", entry.get("endTime"), entry.get("podcastName"),
                                                  entry.get("episodeName"), entry.get("msPlayed")), "episode")  # fmt: skip
            else:
                yield _account_listen(entry, source_user_id, superseded)

    return parse


def _local_track(uri: Any) -> rec.TrackRecord | None:
    """A ``spotify:local:<artist>:<album>:<title>:<seconds>`` entry (a file on the person's device) by name."""
    raw = str(uri or "")
    if not raw.startswith("spotify:local:"):
        return None
    fields = [unquote_plus(p) for p in raw[len("spotify:local:") :].split(":")]
    fields += [""] * (4 - len(fields))
    artist, album, title, seconds = fields[:4]
    if not hc.text(title):
        return None
    length = hc.to_int(seconds)
    return hc.track(title, [artist] if artist else [], album or None,
                    duration_ms=length * 1000 if length else None)  # fmt: skip


def _playlist_parser(source_user_id: str, episodes: list[int] | None = None) -> hc.ParseFn:
    def parse(name: str, stream: IO[bytes]) -> Iterator[Any]:
        seen: dict[str, int] = {}
        for raw in parsing.iter_json_array(stream, "playlists.item"):
            if not isinstance(raw, dict):
                yield ValueError(f"{_base(name)}: a playlist isn't an object")
                continue
            title = hc.text(raw.get("name"), rec.NAME_MAX) or "Spotify playlist"
            key = search_key(title) or "untitled"
            seen[key] = seen.get(key, 0) + 1
            items: list[rec.PlaylistItem] = []
            for entry in raw.get("items") or []:
                if not isinstance(entry, dict):
                    continue
                added = hc.utc_from_iso(entry.get("addedDate"))
                track_data = entry.get("track")
                local = entry.get("localTrack")
                track: rec.TrackRecord | None = None
                if isinstance(track_data, dict) and hc.text(track_data.get("trackName")):
                    spotify_id = _spotify_id(track_data.get("trackUri"))
                    artist = track_data.get("artistName")
                    track = hc.track(track_data.get("trackName"), [artist] if artist else [],
                                     track_data.get("albumName"),
                                     provider_ids={"spotify": spotify_id} if spotify_id else None)  # fmt: skip
                elif isinstance(local, dict):
                    track = _local_track(local.get("uri"))
                elif (entry.get("episode") or entry.get("audiobook")) and episodes is not None:
                    episodes[0] += 1
                if track is not None:
                    items.append(rec.PlaylistItem(track=track, position=len(items), added_at=added))
            suffix = f"#{seen[key]}" if seen[key] > 1 else ""
            yield rec.PlaylistRecord(source_id=rec.source_key(f"playlist:{key}{suffix}"), name=title,
                                     source_user_id=source_user_id,
                                     description=hc.text(raw.get("description"), rec.DESCRIPTION_MAX),
                                     items=items, visibility="unknown",
                                     updated_at=hc.utc_from_iso(raw.get("lastModifiedDate")))  # fmt: skip

    return parse


def _library_parser(category: str, source_user_id: str) -> hc.ParseFn:
    prefixes = ("artists.item",) if category == "follows" else ("tracks.item", "albums.item")

    def parse(name: str, stream: IO[bytes]) -> Iterator[Any]:
        for prefix, raw in ec.iter_json_prefixes(stream, prefixes):
            if not isinstance(raw, dict):
                continue
            if prefix == "tracks.item":
                title, artist = raw.get("track"), raw.get("artist")
                if not hc.text(title):
                    continue
                spotify_id = _spotify_id(raw.get("uri"))
                track = hc.track(title, [artist] if artist else [], raw.get("album"),
                                 provider_ids={"spotify": spotify_id} if spotify_id else None)  # fmt: skip
                yield rec.FavoriteRecord(source_id=track.source_id, kind="track", source_user_id=source_user_id,
                                         track=track)  # fmt: skip
            elif prefix == "albums.item":
                album, artist = hc.text(raw.get("album")), hc.text(raw.get("artist"), rec.NAME_MAX)
                if not album:
                    continue
                spotify_id = _spotify_id(raw.get("uri"))
                key = f"spotify:album:{spotify_id}" if spotify_id else hc.name_key(album, artist)
                yield rec.FavoriteRecord(source_id=rec.source_key(key), kind="album", source_user_id=source_user_id,
                                         name=album, artist=artist)  # fmt: skip
            else:
                artist_name = hc.text(raw.get("name"), rec.NAME_MAX)
                if not artist_name:
                    continue
                spotify_id = _spotify_id(raw.get("uri"))
                key = f"spotify:artist:{spotify_id}" if spotify_id else f"name:{search_key(artist_name)}"
                yield rec.FollowRecord(source_id=rec.source_key(key), name=artist_name,
                                       source_user_id=source_user_id,
                                       provider_ids={"spotify": spotify_id} if spotify_id else {})  # fmt: skip

    return parse


class SpotifyExportAdapter(BaseAdapter):
    id: ClassVar[str] = "spotify_export"
    name: ClassVar[str] = "Spotify data export"
    scopes: ClassVar[tuple[Scope, ...]] = ("personal",)
    auth_methods: ClassVar[tuple[str, ...]] = ("upload",)
    supported_versions: ClassVar[str | None] = "Account data and extended streaming history exports (ZIP)"
    categories: ClassVar[dict[str, Support]] = {
        "history": partial(
            "The extended streaming history has every play; the account data export has only the last year, by name."
        ),
        "playlists": full(),
        "favorites": full(),
        "follows": full(),
    }
    export_formats: ClassVar[tuple[str, ...]] = ("zip", "json")
    limitations: ClassVar[tuple[str, ...]] = (
        "Spotify takes up to 30 days to prepare an extended streaming history.",
        "Podcast episodes, audiobooks and the video history aren't imported.",
        "The IP address, user agent, country and username in the extended history are dropped, never stored.",
        "Saved albums are reported; Sonara keeps track favorites.",
    )
    requirements: ClassVar[tuple[str, ...]] = (
        'The ZIP from Spotify\'s "Download your data" (account data, extended streaming history, or both), or its '
        "JSON files with their original names.",
    )
    built: ClassVar[bool] = True

    # --- what the uploads hold ----------------------------------------------------------------------------------

    def _found(self, ctx: AdapterContext) -> dict[str, list[str]]:
        found: dict[str, list[str]] = {"extended": [], "video": [], "account": [], "podcast": [], "playlists": [],
                                       "library": []}  # fmt: skip
        for name in ec.parts(ctx):
            base = _base(name)
            if _EXTENDED.match(base):
                found["extended"].append(name)
            elif _VIDEO.match(base):
                found["video"].append(name)
            elif _ACCOUNT_PODCAST.match(base):
                found["podcast"].append(name)
            elif _ACCOUNT_MUSIC.match(base):
                found["account"].append(name)
            elif _PLAYLISTS.match(base):
                found["playlists"].append(name)
            elif base == _LIBRARY:
                found["library"].append(name)
        return found

    def test(self, ctx: AdapterContext) -> ConnectionResult:
        if not ctx.uploads:
            return ConnectionResult(
                ok=False, detail="Upload your Spotify data export (the ZIP from Spotify)."
            )
        found = self._found(ctx)
        parts = []
        if found["extended"]:
            parts.append(f"extended streaming history ({len(found['extended'])} files)")
        if found["account"]:
            parts.append(f"account data streaming history ({len(found['account'])} files)")
        if found["playlists"]:
            parts.append("playlists")
        if found["library"]:
            parts.append("your library")
        if not parts:
            return ConnectionResult(ok=False, detail=(
                "No Spotify export files found. Expected Streaming_History_Audio_*.json, StreamingHistory*.json, "
                "Playlist*.json or YourLibrary.json."))  # fmt: skip
        return ConnectionResult(
            ok=True, detail="Found " + ", ".join(parts) + ".", version=self._version(found)
        )

    def _version(self, found: dict[str, list[str]]) -> str | None:
        account = bool(found["account"] or found["podcast"] or found["playlists"] or found["library"])
        if found["extended"] and account:
            return "Account data and extended streaming history"
        if found["extended"]:
            return "Extended streaming history"
        return "Account data" if account else None

    def detect_version(self, ctx: AdapterContext) -> str | None:
        return self._version(self._found(ctx)) if ctx.uploads else None

    def capabilities(self, ctx: AdapterContext) -> CapabilityReport:
        report = super().capabilities(ctx)
        if not ctx.uploads:
            return report
        found = self._found(ctx)
        if found["extended"]:
            report.categories["history"] = partial(PARTIAL_EXTENDED)
        elif found["account"]:
            report.categories["history"] = partial(PARTIAL_ACCOUNT_ONLY)
        else:
            report.categories["history"] = unsupported(
                "This export has no streaming history (request the extended streaming history or account data)."
            )
        if not found["playlists"]:
            report.categories["playlists"] = unsupported(
                "This export has no playlists (they're in the account data package)."
            )
        if not found["library"]:
            reason = "This export has no YourLibrary.json (it's in the account data package)."
            report.categories["favorites"] = unsupported(reason)
            report.categories["follows"] = unsupported(reason)
        report.version = self._version(found)
        return report

    # --- reading --------------------------------------------------------------------------------------------------

    def _reader(self, ctx: AdapterContext, category: str, source_user_id: str,
                episodes: list[int] | None = None) -> tuple[hc.SelectFn, hc.ParseFn] | None:  # fmt: skip
        if category == "history":
            superseded = any(_is_extended(n) for n in ec.parts(ctx))
            return _is_history, _history_parser(source_user_id, superseded)
        if category == "playlists":
            return _is_playlists, _playlist_parser(source_user_id, episodes)
        if category in ("favorites", "follows"):
            return _is_library, _library_parser(category, source_user_id)
        return None

    def estimate(self, ctx: AdapterContext, category: str, options: dict[str, Any]) -> CategoryEstimate:
        episodes = [0]
        reader = self._reader(ctx, category, "", episodes)
        if reader is None:
            return CategoryEstimate(category=category, unavailable="A Spotify export doesn't hold this.")
        select, parse = reader
        files = [n for n in ec.parts(ctx) if select(n)]
        counts = ec.tally(ctx, select, parse)
        estimate = ec.tally_estimate(category, counts, files)
        if episodes[0]:
            estimate.warnings.append(
                f"{episodes[0]:,} podcast episodes and audiobooks in playlists aren't imported."
            )
        return estimate

    def iter_records(self, ctx: AdapterContext, category: str, cursor: dict[str, Any] | None, *,
                     source_user_id: str = "") -> Iterator[Page]:  # fmt: skip
        reader = self._reader(ctx, category, source_user_id)
        if reader is None:
            yield from super().iter_records(ctx, category, cursor, source_user_id=source_user_id)
            return
        select, parse = reader
        yield from hc.walk_files(ctx, cursor, select, parse)


ADAPTERS = (SpotifyExportAdapter(),)
