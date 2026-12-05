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
_PRIMARY = ("album", "single", "ep", "broadcast", "other")
_STATUSES = ("official", "promotion", "bootleg", "pseudo", "withdrawn", "cancelled")
_DATE = re.compile(r"^\d{4}(-\d{2}(-\d{2})?)?$")
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def _date(value: Any) -> str | None:
    text = str(value or "").strip()
    return text if _DATE.fullmatch(text) else None


def _date_after(value: str, today: str) -> bool:
    """Whether a YYYY[-MM[-DD]] date is after ``today`` (a partial date counts from its last day)."""
    if len(value) == 4:
        return value > today[:4]
    if len(value) == 7:
        return value > today[:7]
    return value > today


def _status(value: Any) -> str | None:
    word = mb.type_word(value).replace("pseudo_release", "pseudo")
    return word if word in _STATUSES else None


def _country(value: Any) -> str | None:
    text = str(value or "").strip().upper()
    return text if re.fullmatch(r"[A-Z]{2}|XW|XE", text) else None


class MusicBrainz(Provider):
    id = "musicbrainz"
    name = "MusicBrainz"
    description = (
        "The open music encyclopedia: recordings, releases and artists with identifiers (ISRC, MBIDs)."
    )
    capabilities = frozenset({Capability.TRACK_SEARCH, Capability.CATALOG_METADATA, Capability.PLAYLIST_IMPORT,
                              Capability.ARTIST_DISCOGRAPHY, Capability.RELEASE_GROUPS, Capability.RELEASE_TRACKLISTS,
                              Capability.UPCOMING_RELEASES, Capability.LABEL_RELEASES,
                              Capability.CATALOG_SEARCH})  # fmt: skip
    terms = "CC0 core data; one request per second with a descriptive User-Agent."
    MAX_EDITION_PAGES = (
        3  # a release group's editions: at most 300 (the biggest groups have more; most have few)
    )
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

    # --- catalog work (Phase 35): discographies, release groups and their editions, tracklists with positions ------
    # Each method says how many MusicBrainz requests it costs; callers budget them and store the answers.

    @staticmethod
    def _group(obj: dict[str, Any]) -> ExternalCollection:
        """A release group (browse or lookup object) without editions."""
        credit = mb.credit_text(obj.get("artist-credit"))
        primary = mb.type_word(obj.get("primary-type")) or None
        return ExternalCollection(
            "musicbrainz", "release_group", str(obj.get("id")), str(obj.get("title") or ""), owner=credit or None,
            url=f"https://musicbrainz.org/release-group/{obj.get('id')}",
            release_date=_date(obj.get("first-release-date")),
            release_type=primary if primary in _PRIMARY else ("other" if primary else None),
            secondary_types=[w for w in (mb.type_word(t) for t in obj.get("secondary-types") or []) if w][:10],
            edition_label=(str(obj.get("disambiguation") or "").strip() or None), genres=mb.genre_names(obj),
        )  # fmt: skip

    @staticmethod
    def _release(obj: dict[str, Any], *, tracks: bool) -> ExternalCollection:
        """A release (an edition), with its tracklist when ``tracks``."""
        group = obj.get("release-group") or {}
        media = [m for m in obj.get("media") or [] if isinstance(m, dict)]
        primary = mb.type_word(group.get("primary-type")) or None
        cover = obj.get("cover-art-archive") or {}
        release_id = str(obj.get("id"))
        label, catalog_number = mb.label_info(obj)
        found = ExternalCollection(
            "musicbrainz", "album", release_id, str(obj.get("title") or ""),
            owner=mb.credit_text(obj.get("artist-credit")) or None, url=f"https://musicbrainz.org/release/{release_id}",
            artwork_url=f"https://coverartarchive.org/release/{release_id}/front-250" if cover.get("front") is True else None,
            total=sum(int(m.get("track-count") or 0) for m in media) or None, release_date=_date(obj.get("date")),
            release_type=primary if primary in _PRIMARY else ("other" if primary else None),
            secondary_types=[w for w in (mb.type_word(t) for t in group.get("secondary-types") or []) if w][:10],
            status=_status(obj.get("status")), country=_country(obj.get("country")),
            barcode=(str(obj.get("barcode") or "").strip()[:32] or None), release_group_id=group.get("id"),
            disc_count=len(media) or None, edition_label=(str(obj.get("disambiguation") or "").strip()[:200] or None),
            label=label, catalog_number=catalog_number, release_events=mb.release_events(obj),
            genres=mb.genre_names(obj) or mb.genre_names(group),
        )  # fmt: skip
        if not tracks:
            return found
        release_credit = [c.get("name", "") for c in obj.get("artist-credit") or [] if isinstance(c, dict)]
        for index, medium in enumerate(media, start=1):
            disc = mb.int_or_none(medium.get("position")) or index
            for order, item in enumerate(medium.get("tracks") or [], start=1):
                if not isinstance(item, dict):
                    continue
                rec = item.get("recording") or {}
                isrcs = sorted({str(i).upper() for i in rec.get("isrcs") or [] if isinstance(i, str)})
                credit = [c.get("name", "") for c in item.get("artist-credit") or rec.get("artist-credit") or []
                          if isinstance(c, dict)] or release_credit  # fmt: skip
                found.tracks.append(ExternalTrack(
                    provider="musicbrainz", id=str(rec.get("id") or item.get("id")),
                    title=str(item.get("title") or rec.get("title") or ""), artists=[a for a in credit if a],
                    album=found.name, duration_ms=mb.int_or_none(item.get("length")) or mb.int_or_none(rec.get("length")),
                    isrc=isrcs[0] if isrcs else None, url=f"https://musicbrainz.org/recording/{rec.get('id')}",
                    disc_number=disc, position=mb.int_or_none(item.get("position")) or order,
                    musicbrainz_recording_id=str(rec["id"]) if rec.get("id") else None, isrcs=isrcs,
                    musicbrainz_track_id=str(item["id"]) if item.get("id") else None,
                    number_text=(str(item.get("number") or "").strip()[:16] or None),
                ))  # fmt: skip
        found.total = len(found.tracks) or found.total
        return found

    def get_artist_discography(self, artist_id: str, *, release_types: list[str] | None = None,
                               limit: int = 100, offset: int = 0) -> list[ExternalCollection]:  # fmt: skip
        """One browse page of the artist's release groups (``artist_id`` is a MusicBrainz artist id). One request;
        ``release_types`` filters on MusicBrainz's side (primary and secondary types)."""
        try:
            items, _ = mb.browse_release_groups(
                artist_id, release_types=release_types, offset=offset, limit=limit
            )
        except mb.Unavailable as exc:
            raise Unavailable(str(exc)) from exc
        except mb.MusicBrainzError as exc:
            raise ProviderError(str(exc)) from exc
        return [self._group(g) for g in items]

    def get_release_group(self, group_id: str) -> ExternalCollection:
        """The group and its editions (without tracklists). One request per hundred editions (at most three); one
        more for a group without any release yet."""
        editions: list[ExternalCollection] = []
        group: dict[str, Any] | None = None
        try:
            offset, total = 0, 1
            for _ in range(self.MAX_EDITION_PAGES):
                if offset >= total:
                    break
                items, total = mb.browse_releases(group_id, offset=offset)
                if not items:
                    break
                for item in items:
                    group = group or (
                        item.get("release-group") if isinstance(item.get("release-group"), dict) else None
                    )
                    editions.append(self._release(item, tracks=False))
                offset += len(items)
            if group is None:
                group = mb.lookup_release_group(group_id)
        except mb.Unavailable as exc:
            raise Unavailable(str(exc)) from exc
        except mb.MusicBrainzError as exc:
            raise ProviderError(str(exc)) from exc
        if group is None:
            raise NotFoundError("MusicBrainz has no such release group")
        found = self._group({**group, "id": group.get("id") or group_id})
        found.editions = editions
        found.total = len(editions)
        return found

    def get_release(self, release_id: str) -> ExternalCollection:
        """An edition with its whole tracklist (discs, positions, release-track and recording ids, every ISRC).
        One request."""
        try:
            data = mb.lookup_release_tracklist(release_id)
        except mb.Unavailable as exc:
            raise Unavailable(str(exc)) from exc
        except mb.MusicBrainzError as exc:
            raise ProviderError(str(exc)) from exc
        if data is None:
            raise NotFoundError("MusicBrainz has no such release")
        return self._release(data, tracks=True)

    def get_upcoming_releases(self, artist_id: str, *, limit: int = 50) -> list[ExternalCollection]:
        """Release groups dated after today (editors enter announced releases; they're placeholders, never
        recordings). Browses the artist's release groups: one request per hundred groups (at most five)."""
        from sonara.services.watch import clock

        today = clock.today_utc().isoformat()
        found: list[ExternalCollection] = []
        offset = 0
        for _ in range(5):
            page = self.get_artist_discography(artist_id, limit=100, offset=offset)
            found += [g for g in page if g.release_date and _date_after(g.release_date, today)]
            if len(page) < 100 or len(found) >= limit:
                break
            offset += 100
        return found[:limit]

    # --- Sonara Watch (Phase 37, WS): labels, discovery searches and an artist's credits -------------------------
    # Each method is one request (MusicBrainz's documented search, browse and lookup calls with page caps); the
    # monitoring pass budgets them and stores the answers. Ids are checked before they go into a query.

    @staticmethod
    def _mbid(value: str) -> str:
        text = str(value or "").strip().lower()
        if not _UUID.fullmatch(text):
            raise NotFoundError("Not a MusicBrainz id")
        return text

    @staticmethod
    def _label(obj: dict[str, Any]) -> dict[str, Any]:
        return {"id": str(obj.get("id")), "name": str(obj.get("name") or "")[:300],
                "country": _country(obj.get("country")), "type": (str(obj.get("type") or "").strip()[:40] or None),
                "disambiguation": (str(obj.get("disambiguation") or "").strip()[:200] or None)}  # fmt: skip

    def _search(
        self, entity: str, query: str, *, limit: int, offset: int
    ) -> tuple[list[dict[str, Any]], int]:
        try:
            return mb.search_entities(entity, query, limit=limit, offset=offset)
        except mb.Unavailable as exc:
            raise Unavailable(str(exc)) from exc
        except mb.MusicBrainzError as exc:
            raise ProviderError(str(exc)) from exc

    def search_labels(self, query: str, *, limit: int = 10) -> list[dict[str, Any]]:
        """Labels matching ``query``: ``[{id, name, country, type, disambiguation}]``. One request."""
        items, _ = self._search("label", f"label:{mb.lucene(query.strip()[:200])}", limit=limit, offset=0)
        return [self._label(i) for i in items][:limit]

    def get_label(self, label_id: str) -> dict[str, Any]:
        """One label (``{id, name, country, type, disambiguation}``). One request."""
        try:
            data = mb.lookup_label(self._mbid(label_id))
        except mb.Unavailable as exc:
            raise Unavailable(str(exc)) from exc
        except mb.MusicBrainzError as exc:
            raise ProviderError(str(exc)) from exc
        if data is None:
            raise NotFoundError("MusicBrainz has no such label")
        return self._label(data)

    def search_editions(self, query: str, *, limit: int = 100,
                        offset: int = 0) -> tuple[list[ExternalCollection], int]:  # fmt: skip
        """Releases (editions, kind ``album``, each with its ``release_group_id``) matching a Lucene query of
        MusicBrainz's release search (``laid``, ``tag``, ``primarytype``, ``secondarytype``, ``country``, ``date`` …)
        and the total count. One request."""
        items, total = self._search("release", query, limit=limit, offset=offset)
        return [self._release(i, tracks=False) for i in items], total

    def search_release_groups(self, query: str, *, limit: int = 100,
                              offset: int = 0) -> tuple[list[ExternalCollection], int]:  # fmt: skip
        """Release groups (kind ``release_group`` with their first release date and types, no editions) matching a
        Lucene query of MusicBrainz's release-group search (``tag``, ``primarytype``, ``secondarytype``,
        ``firstreleasedate`` …) and the total count. One request."""
        items, total = self._search("release-group", query, limit=limit, offset=offset)
        return [self._group(i) for i in items], total

    def label_releases(self, label_id: str, *, since: str, limit: int = 100,
                       offset: int = 0) -> tuple[list[ExternalCollection], int]:  # fmt: skip
        """A label's releases dated on or after ``since`` (YYYY, YYYY-MM or YYYY-MM-DD; announced ones included) and
        the total count. One request: MusicBrainz's release search by label id and date, so a big label's back
        catalog is never walked."""
        since = since if _DATE.fullmatch(since or "") else "1900"
        return self.search_editions(f"laid:{self._mbid(label_id)} AND date:[{since} TO 9999]", limit=limit,
                                    offset=offset)  # fmt: skip

    def search_recordings_query(self, query: str, *, limit: int = 25,
                                offset: int = 0) -> tuple[list[ExternalTrack], int]:  # fmt: skip
        """Recordings matching a Lucene query of MusicBrainz's recording search and the total count. One request."""
        items, total = self._search("recording", query, limit=limit, offset=offset)
        return [self._track(mb.parse_recording(i)) for i in items], total

    def release_group_info(self, group_id: str) -> ExternalCollection:
        """A release group with its first release date and types, without editions. One request."""
        try:
            data = mb.lookup_release_group(self._mbid(group_id))
        except mb.Unavailable as exc:
            raise Unavailable(str(exc)) from exc
        except mb.MusicBrainzError as exc:
            raise ProviderError(str(exc)) from exc
        if data is None:
            raise NotFoundError("MusicBrainz has no such release group")
        return self._group(data)

    def artist_relations(self, artist_id: str) -> list[dict[str, Any]]:
        """An artist's credits on recordings, releases and works: ``[{type, target_type, id, title, date,
        attributes}]`` with MusicBrainz's relationship type (producer, remixer, mix, engineer, vocal, instrument,
        performer, arranger, conductor, composer, lyricist, writer …). One request."""
        try:
            data = mb.artist_relations(self._mbid(artist_id))
        except mb.Unavailable as exc:
            raise Unavailable(str(exc)) from exc
        except mb.MusicBrainzError as exc:
            raise ProviderError(str(exc)) from exc
        if data is None:
            raise NotFoundError("MusicBrainz has no such artist")
        out: list[dict[str, Any]] = []
        for rel in data.get("relations") or []:
            if not isinstance(rel, dict):
                continue
            target_type = str(rel.get("target-type") or "").replace("_", "-")
            target = (
                rel.get(target_type)
                if target_type in ("recording", "release", "release-group", "work")
                else None
            )
            if not isinstance(target, dict) or not target.get("id") or rel.get("direction") == "backward":
                continue
            out.append({"type": str(rel.get("type") or "").strip().lower()[:40], "target_type": target_type,
                        "id": str(target["id"]), "title": str(target.get("title") or "")[:500],
                        "date": _date(target.get("date") or target.get("first-release-date") or rel.get("begin")),
                        "attributes": [str(a)[:40] for a in rel.get("attributes") or [] if isinstance(a, str)][:5]})  # fmt: skip
        return out

    def artist_appearances(self, artist_id: str, *, limit: int = 100,
                           offset: int = 0) -> tuple[list[dict[str, Any]], int]:  # fmt: skip
        """Releases the artist appears on as a track artist and the total count, each ``{release, group, credit}``:
        the edition (kind ``album``), its release group (kind ``release_group`` with its first release date and
        types, no editions) and the release's artist credit (``[{id, name}]``). One request."""
        try:
            items, total = mb.browse_track_artist_releases(self._mbid(artist_id), offset=offset, limit=limit)
        except mb.Unavailable as exc:
            raise Unavailable(str(exc)) from exc
        except mb.MusicBrainzError as exc:
            raise ProviderError(str(exc)) from exc
        out: list[dict[str, Any]] = []
        for item in items:
            group = item.get("release-group")
            if not isinstance(group, dict) or not group.get("id"):
                continue
            credit = [{"id": str((c.get("artist") or {}).get("id") or "") or None,
                       "name": str(c.get("name") or (c.get("artist") or {}).get("name") or "")[:300]}
                      for c in item.get("artist-credit") or [] if isinstance(c, dict)]  # fmt: skip
            out.append({"release": self._release(item, tracks=False), "group": self._group(group),
                        "credit": [c for c in credit if c["name"]]})  # fmt: skip
        return out, total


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
