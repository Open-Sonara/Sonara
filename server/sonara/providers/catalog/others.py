"""Providers built on Sonara's existing clients (MusicBrainz, Spotify, YouTube), ListenBrainz and the local library."""

from __future__ import annotations

import re
import uuid
from typing import Any

from sonara.providers.catalog import http
from sonara.providers.catalog.base import (
    AuthRequired,
    Capability,
    ExternalCollection,
    ExternalTrack,
    NotFoundError,
    Provider,
    ProviderError,
    Ref,
    Unavailable,
)
from sonara.providers.metadata import musicbrainz as mb

_MB_URL = re.compile(
    r"^https?://(?:beta\.)?musicbrainz\.org/(recording|release|artist)/([0-9a-f-]{36})", re.I
)
_SPOTIFY_URL = re.compile(
    r"^https?://open\.spotify\.com/(?:intl-[a-z]{2}/)?(track|album|artist|playlist)/([A-Za-z0-9]{22})", re.I
)


class MusicBrainz(Provider):
    id = "musicbrainz"
    name = "MusicBrainz"
    description = (
        "The open music encyclopedia: recordings, releases and artists with identifiers (ISRC, MBIDs)."
    )
    capabilities = frozenset(
        {Capability.TRACK_SEARCH, Capability.CATALOG_METADATA, Capability.PLAYLIST_IMPORT}
    )
    terms = "CC0 core data; one request per second with a descriptive User-Agent."
    url_hosts = ("musicbrainz.org",)

    def parse_url(self, url: str) -> Ref | None:
        m = _MB_URL.match(url.strip())
        if not m:
            return None
        kind = {"recording": "track", "release": "album", "artist": "artist"}[m[1].lower()]
        return Ref(self.id, kind, m[2].lower(), url.strip())

    @staticmethod
    def _track(rec: mb.Recording) -> ExternalTrack:
        release = rec.releases[0] if rec.releases else None
        return ExternalTrack(
            provider="musicbrainz", id=rec.id, title=rec.title, artists=[c.name for c in rec.credits],
            album=release.title if release else None, duration_ms=rec.length_ms,
            isrc=rec.isrcs[0] if rec.isrcs else None,
            release_year=int(rec.first_release_date[:4]) if rec.first_release_date and rec.first_release_date[:4].isdigit() else None,
            url=f"https://musicbrainz.org/recording/{rec.id}",
        )  # fmt: skip

    def search_tracks(self, query: str, *, limit: int = 20) -> list[ExternalTrack]:
        try:
            return [self._track(r) for r in mb.search_recordings(query, None, limit=limit)]
        except mb.Unavailable as exc:
            raise Unavailable(str(exc)) from exc

    def get_track(self, track_id: str) -> ExternalTrack:
        try:
            rec = mb.lookup_recording(track_id)
        except mb.Unavailable as exc:
            raise Unavailable(str(exc)) from exc
        if rec is None:
            raise NotFoundError("MusicBrainz has no such recording")
        return self._track(rec)

    def get_album(self, album_id: str) -> ExternalCollection:
        try:
            data = mb.get_json(f"release/{album_id}", {"inc": "recordings+artist-credits+isrcs"})
        except mb.Unavailable as exc:
            raise Unavailable(str(exc)) from exc
        if not isinstance(data, dict):
            raise NotFoundError("MusicBrainz has no such release")
        credit = "".join(c.get("name", "") + c.get("joinphrase", "") for c in data.get("artist-credit") or [])
        tracks = []
        for medium in data.get("media") or []:
            for item in medium.get("tracks") or []:
                rec = item.get("recording") or {}
                tracks.append(ExternalTrack(
                    provider=self.id, id=str(rec.get("id")), title=str(item.get("title") or rec.get("title") or ""),
                    artists=[c.get("name", "") for c in rec.get("artist-credit") or data.get("artist-credit") or []],
                    album=data.get("title"), duration_ms=item.get("length") or rec.get("length"),
                    isrc=(rec.get("isrcs") or [None])[0], url=f"https://musicbrainz.org/recording/{rec.get('id')}",
                ))  # fmt: skip
        return ExternalCollection(self.id, "album", album_id, data.get("title") or "", owner=credit.strip() or None,
                                  url=f"https://musicbrainz.org/release/{album_id}", tracks=tracks, total=len(tracks))  # fmt: skip


class ListenBrainz(Provider):
    id = "listenbrainz"
    name = "ListenBrainz"
    description = "Import your public listening history from ListenBrainz (matched against your library)."
    capabilities = frozenset({Capability.HISTORY_IMPORT})
    terms = "Public listens of the account you name; no password or token needed."
    url_hosts = ("listenbrainz.org",)
    API = "https://api.listenbrainz.org/1"

    def listens(self, username: str, *, max_ts: int | None = None, count: int = 100) -> list[dict[str, Any]]:
        if not re.fullmatch(r"[A-Za-z0-9_.\-]{1,64}", username):
            raise ProviderError("That is not a ListenBrainz user name.")
        params: dict[str, Any] = {"count": count}
        if max_ts is not None:
            params["max_ts"] = max_ts
        data = http.get_json(self.id, f"{self.API}/user/{username}/listens", params, interval_ms=250)
        payload = data.get("payload") if isinstance(data, dict) else None
        return [item for item in (payload or {}).get("listens") or [] if isinstance(item, dict)]


class Spotify(Provider):
    id = "spotify"
    name = "Spotify"
    description = "Import and follow your Spotify playlists (metadata only, with your connected account)."
    capabilities = frozenset({Capability.PLAYLIST_IMPORT, Capability.PLAYLIST_SYNC, Capability.CATALOG_METADATA,
                              Capability.OAUTH})  # fmt: skip
    requires = "A Spotify client ID (Settings → Integrations) and each user connecting their account."
    terms = "Spotify Developer Terms: metadata only, Sonara never streams or downloads Spotify audio."
    url_hosts = ("open.spotify.com",)

    def __init__(self, user_id: uuid.UUID | None = None, db: Any = None) -> None:
        self.user_id, self.db = user_id, db

    def parse_url(self, url: str) -> Ref | None:
        m = _SPOTIFY_URL.match(url.strip())
        return Ref(self.id, m[1].lower(), m[2], url.strip()) if m else None

    def get_playlist(self, playlist_id: str) -> ExternalCollection:
        from sonara.providers import spotify
        from sonara.services import spotify as spotify_service

        if self.db is None or self.user_id is None:
            raise AuthRequired("Connect your Spotify account in Settings → Integrations first.")
        try:
            client = spotify_service.client_for(self.db, self.user_id)
            playlist = client.playlist(playlist_id)
        except spotify.SpotifyAuthError as exc:
            raise AuthRequired("Connect your Spotify account in Settings → Integrations first.") from exc
        except spotify.SpotifyError as exc:
            raise ProviderError(str(exc)) from exc
        except Exception as exc:  # no account connected, missing configuration
            raise AuthRequired(
                str(exc) or "Connect your Spotify account in Settings → Integrations first."
            ) from exc
        tracks = [ExternalTrack(provider=self.id, id=t.id or "", title=t.title, artists=list(t.artists), album=t.album,
                                duration_ms=t.duration_ms, isrc=t.isrc, explicit=t.explicit, url=t.url or None)
                  for t in playlist.tracks]  # fmt: skip
        return ExternalCollection(self.id, "playlist", playlist_id, playlist.name, owner=playlist.owner_name,
                                  url=playlist.url, artwork_url=playlist.image_url, tracks=tracks, total=len(tracks))  # fmt: skip


class YouTube(Provider):
    id = "youtube"
    name = "YouTube and YouTube Music"
    description = "Import and follow playlists and acquire audio from sources an administrator authorized."
    capabilities = frozenset({Capability.PLAYLIST_IMPORT, Capability.PLAYLIST_SYNC, Capability.TRACK_SEARCH,
                              Capability.MUSIC_VIDEOS, Capability.AUTHORIZED_ACQUISITION})  # fmt: skip
    requires = "yt-dlp (included in the Docker image); acquisition only from authorized sources."
    terms = "Platform terms apply; acquisition is limited to sources an administrator authorized."
    url_hosts = ("youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be")

    def parse_url(self, url: str) -> Ref | None:
        from sonara.providers.acquisition import youtube
        from sonara.providers.acquisition.base import InvalidSource

        try:
            ref = youtube.parse_source(url.strip())
        except InvalidSource:
            return None
        kind = {"video": "track", "playlist": "playlist", "channel": "artist"}.get(ref.kind, ref.kind)
        return Ref(self.id, kind, ref.id, url.strip())

    def fetch(self, ref: Ref) -> ExternalCollection:
        from sonara.providers.acquisition import registry, youtube
        from sonara.providers.acquisition.base import AcquisitionError

        provider = registry.get("youtube")
        try:
            if ref.kind == "track":
                media = provider.describe(youtube.video(ref.id))
                artist, title = youtube.guess_artist_title(media.title, media.uploader, artist=media.artist)
                track = ExternalTrack(provider=self.id, id=ref.id, title=title, artists=[artist] if artist else [],
                                      duration_ms=int(media.duration_s * 1000) if media.duration_s else None,
                                      url=media.ref.canonical_url)  # fmt: skip
                return ExternalCollection(
                    self.id, "track", ref.id, title, url=ref.url, tracks=[track], total=1
                )
            if ref.kind == "playlist":
                collection = provider.enumerate(youtube.playlist(ref.id), limit=2000)
                tracks = []
                for media in collection.entries:
                    artist, title = youtube.guess_artist_title(
                        media.title, media.uploader, artist=media.artist
                    )
                    tracks.append(ExternalTrack(provider=self.id, id=media.ref.id, title=title,
                                                artists=[artist] if artist else [],
                                                duration_ms=int(media.duration_s * 1000) if media.duration_s else None,
                                                url=media.ref.canonical_url))  # fmt: skip
                return ExternalCollection(self.id, "playlist", ref.id, collection.title or "YouTube playlist",
                                          owner=collection.uploader, url=ref.url, tracks=tracks, total=len(tracks))  # fmt: skip
        except AcquisitionError as exc:
            raise ProviderError(str(exc)) from exc
        raise self._unsupported(f"importing {ref.kind} links")


class Local(Provider):
    id = "local"
    name = "Your library"
    description = "The music in Sonara's own library folders: always available, the source of truth."
    capabilities = frozenset({Capability.TRACK_SEARCH, Capability.CATALOG_METADATA, Capability.ARTWORK,
                              Capability.AUTHORIZED_STREAMING})  # fmt: skip
