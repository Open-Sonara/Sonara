"""What can be found in the library, as one SQL condition on a track each (spec 58.21 to 58.24, audit "Metadata health").

A :class:`Check` has the words people read and a condition on ``Track``. The score, the counts, the lists, the query
engine's filters and playlists made of them all go through :func:`condition`, so a number always has exactly the tracks
behind it that opening it shows.

* **Missing** (``part``: what the completeness score is made of, with its weight). Something a person filled in or
  locked is settled, also when they left it empty: a locked empty field is a decision, not a gap. Lyrics are settled when
  there are some or the track is known to have none (instrumental).
* **Contradictions and relationships**: things that can't both be true, or that a person still has to confirm.
* **Files**: missing or unreadable ones. These lists also have tracks that can't be played.
* **Usage** (``personal``): what the person asking played. Never anybody else's plays.
* **Quality** (``quality.use``): what Sonara Quality found. A file nobody analyzed is "not analyzed", never "fine".

Conditions read tables directly (``Artist.__table__``) inside their subqueries: the track itself carries the person's
restrictions, so the inner reads don't have to pay for them again. Where another *track* is meant, the mapped class is
used, and what somebody may not see is not mentioned to them.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import cached_property
from typing import Any

from sqlalchemy import ColumnElement, and_, exists, extract, false, func, or_, select
from sqlalchemy.orm import Session, aliased

from sonara.core.errors import ValidationFailed
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Artist,
    AudioAnalysisResult,
    AudioFile,
    DownloadJob,
    DuplicateGroup,
    DuplicateMember,
    MetadataLock,
    RecommendationHide,
    RecordingQualityStatus,
    RecordingRelationship,
    Track,
    TrackArtist,
    TrackEnrichment,
    TrackLanguage,
    TrackLyrics,
    TrackSource,
    User,
)
from sonara.services.insights.library import plays, twins

__all__ = [
    "CHECKS",
    "FREQUENT_PLAYS",
    "GROUPS",
    "LARGE_BYTES",
    "PARTS",
    "Check",
    "Reader",
    "available",
    "condition",
    "get",
    "library_checks",
    "verdict",
]

Where = Callable[["Reader"], ColumnElement[bool]]

FREQUENT_PLAYS = 10
RARE_PLAYS = 2
LARGE_BYTES = 50 * 1024 * 1024
RECENT_DAYS = 30
NEW_DAYS = 90
LONG_DAYS = 365
OLDEST_YEAR = 1860  # the first recorded sound

GROUPS = {
    "missing": "Missing",
    "contradictions": "Contradictions",
    "relationships": "Relationships and duplicates",
    "files": "Files",
    "library": "Library",
    "usage": "What you play",
    "suggestions": "To explore",
    "quality": "Audio quality",
}


class Reader:
    """Who asks, and what their conditions need that has to be read first (read once). ``user`` None: the daily job,
    which counts the whole library and knows no plays."""

    def __init__(self, db: Session, user: User | None = None, *, now: datetime | None = None) -> None:
        self.db, self.user, self.now = db, user, now or utcnow()

    @property
    def person(self) -> User:
        if self.user is None:
            raise ValueError("this is counted for a person")
        return self.user

    @cached_property
    def own_plays(self) -> Any:
        """``(track_id, plays, last_at)`` of the tracks the person played, to be joined."""
        return plays.mine(self.db, self.person)

    @cached_property
    def heard(self) -> Any:
        """The same for conditions, under a name of its own: a statement may have both."""
        return self.own_plays.alias("heard_by_me")

    @cached_property
    def duplicate_artists(self) -> list[twins.Group]:
        return twins.artists(self.db)

    @cached_property
    def duplicate_albums(self) -> list[twins.Group]:
        return twins.albums(self.db)

    @cached_property
    def forgotten_known(self) -> bool:
        """Forgotten favorites are Time Machine's: there are none while it is off."""
        from sonara.services.timemachine import config, preferences

        return config.enabled(self.db) and preferences.enabled_for(self.db, self.person)

    @cached_property
    def forgotten(self) -> list[uuid.UUID]:
        """The library tracks among the person's forgotten favorites (Time Machine's list; reading it marks nothing as
        shown)."""
        from sonara.services.timemachine import forgotten

        if not self.forgotten_known:
            return []
        rows = forgotten.candidates(self.db, self.person, limit=forgotten.MAX_STORED)
        return [r.track_id for r in rows if r.track_id is not None]

    @cached_property
    def excluded_versions(self) -> Any:
        from sonara.services.versions import prefs

        return prefs.exclusion_filter(prefs.load(self.db, self.person))

    def since(self, days: int) -> datetime:
        return self.now - timedelta(days=days)


@dataclass(frozen=True)
class Check:
    """``sentence``: what is in the list, in a full sentence. ``part``, ``weight``: its place in the completeness score.
    ``applies``: the tracks it can be asked about (a part of a compilation has no file to analyze). ``only_playable``:
    false for lists that are about tracks which can't be played. ``repairs``: keys of ``repairs.REPAIRS``. ``sort``: the
    order its list opens in (``items.SORTS``)."""

    key: str
    label: str
    sentence: str
    group: str
    where: Where = field(repr=False)
    weight: int = 0
    part: str = ""  # what it is called when it's there: "Artist"
    applies: Where | None = field(default=None, repr=False)
    permission: str | None = None
    repairs: tuple[str, ...] = ()
    only_playable: bool = True
    sort: str = "added"

    @property
    def personal(self) -> bool:
        return self.group in ("usage", "suggestions")


# --- pieces ---------------------------------------------------------------------------------------------------------


def _locked(entity: str, entity_id: Any, *fields: str) -> ColumnElement[bool]:
    lock = MetadataLock.__table__.alias()
    return exists().where(
        lock.c.entity_type == entity, lock.c.entity_id == entity_id, lock.c.field.in_(fields)
    )


def _album(*where: Any) -> ColumnElement[bool]:
    return exists().where(Album.__table__.c.id == Track.album_id, *where)


def _file(*where: Any) -> ColumnElement[bool]:
    """Something about the file that plays."""
    return exists().where(AudioFile.__table__.c.id == Track.primary_audio_file_id, *where)


def _has_file(_: Reader) -> ColumnElement[bool]:
    return Track.primary_audio_file_id.is_not(None)


def _no_artist(_: Reader) -> ColumnElement[bool]:
    # a file without an artist gets the real artist "Unknown Artist" (services/library/catalog.py)
    from sonara.services.library.catalog import UNKNOWN_ARTIST
    from sonara.services.library.text import fold

    link, artist = TrackArtist.__table__, Artist.__table__
    named = exists().where(link.c.track_id == Track.id, link.c.role == "primary", artist.c.id == link.c.artist_id,
                           artist.c.name_normalized != fold(UNKNOWN_ARTIST))  # fmt: skip
    return and_(~named, ~_locked("track", Track.id, "artists"))


def _no_album(_: Reader) -> ColumnElement[bool]:
    return and_(Track.album_id.is_(None), ~_locked("track", Track.id, "album"))


def _no_artwork(_: Reader) -> ColumnElement[bool]:
    own, of_album = AudioFile.__table__.c.artwork_id, Album.__table__.c.artwork_id
    return and_(~_file(own.is_not(None)), ~_album(of_album.is_not(None)),
                ~_locked("album", Track.album_id, "artwork"))  # fmt: skip


def _no_date(_: Reader) -> ColumnElement[bool]:
    # the same years the library's decades are made of (services/metadata/eras.era_year)
    table = Album.__table__
    dated = func.coalesce(table.c.original_year, table.c.release_year).is_not(None)
    return and_(Track.release_year.is_(None), ~_album(dated), ~_locked("track", Track.id, "year"),
                ~_locked("album", Track.album_id, "release_year", "original_year", "release_date"))  # fmt: skip


def _no_genre(_: Reader) -> ColumnElement[bool]:
    from sonara.services.metadata import genres

    return and_(genres.uncategorized_filter(), ~_locked("track", Track.id, "genres"))


def _no_identifier(_: Reader) -> ColumnElement[bool]:
    return and_(Track.isrc.is_(None), Track.musicbrainz_recording_id.is_(None),
                ~_locked("track", Track.id, "isrc"))  # fmt: skip


def _has_words() -> ColumnElement[bool]:
    """Not known to be without: nobody marked it instrumental or settled its lyrics by hand, and its language isn't "no
    words"."""
    kept, language = TrackLyrics.__table__, TrackLanguage.__table__
    return and_(
        ~exists().where(kept.c.track_id == Track.id, or_(kept.c.status == "instrumental", kept.c.locked)),
        ~exists().where(language.c.track_id == Track.id, language.c.language == "zxx",
                        or_(language.c.source == "user", language.c.status == "known")),
    )  # fmt: skip


def _no_lyrics(_: Reader) -> ColumnElement[bool]:
    return and_(Track.lyrics_status.not_in(("available", "synced")), _has_words())


def _no_synced_lyrics(_: Reader) -> ColumnElement[bool]:
    return and_(Track.lyrics_status != "synced", _has_words())


def _no_fingerprint(reader: Reader) -> ColumnElement[bool]:
    from sonara.services.analysis import service

    return and_(_has_file(reader), ~service.fingerprinted())


def _no_analysis(reader: Reader) -> ColumnElement[bool]:
    from sonara.services.analysis import service

    return and_(_has_file(reader), ~service.analyzed())


# --- contradictions ---------------------------------------------------------------------------------------------------


def _same_number(_: Reader) -> ColumnElement[bool]:
    other = aliased(Track)
    twin = select(other.id).where(
        other.album_id == Track.album_id, other.track_number == Track.track_number, other.available.is_(True),
        func.coalesce(other.disc_number, 1) == func.coalesce(Track.disc_number, 1), other.id != Track.id)  # fmt: skip
    return twin.exists()


def _impossible_dates(reader: Reader) -> ColumnElement[bool]:
    table, latest = Album.__table__, reader.now.year + 1
    wrong = or_(
        table.c.original_year > table.c.release_year,
        extract("year", table.c.release_date) != table.c.release_year,
        table.c.release_year > latest,
        table.c.release_year < OLDEST_YEAR,
        table.c.original_year < OLDEST_YEAR,
    )
    return or_(Track.release_year > latest, Track.release_year < OLDEST_YEAR, _album(wrong))


def _sources_disagree(_: Reader) -> ColumnElement[bool]:
    tags, found = TrackSource.__table__.alias("tags"), TrackSource.__table__.alias("found")

    def differs(
        name: str,
    ) -> Any:  # "US-RC1-76-07839" and "usrc17607839" are the same; one that isn't there is no other
        one, two = (func.lower(func.replace(t.c["values"][name].astext, "-", "")) for t in (tags, found))
        return one != two

    return exists().where(
        tags.c.track_id == Track.id, tags.c.source == "embedded", found.c.track_id == Track.id,
        found.c.source == "musicbrainz", or_(differs("isrc"), differs("mb_recording_id")))  # fmt: skip


def _shared_identifier(_: Reader) -> ColumnElement[bool]:
    other = aliased(Track)
    mine = select(other.id).where(other.id != Track.id, other.available.is_(True))
    return or_(
        mine.where(other.isrc == Track.isrc).exists(),
        mine.where(other.musicbrainz_recording_id == Track.musicbrainz_recording_id).exists(),
    )


# --- relationships and duplicates ---------------------------------------------------------------------------------------


def _unconfirmed_relationships(_: Reader) -> ColumnElement[bool]:
    table = RecordingRelationship.__table__
    return exists().where(table.c.track_id == Track.id, table.c.status == "suggested")


def _unreviewed_match(_: Reader) -> ColumnElement[bool]:
    table = TrackEnrichment.__table__
    return exists().where(table.c.track_id == Track.id, table.c.status == "review")


def _duplicates(*tiers: int) -> Where:
    def where(_: Reader) -> ColumnElement[bool]:
        group, member = DuplicateGroup.__table__, DuplicateMember.__table__
        return exists().where(member.c.track_id == Track.id, group.c.id == member.c.group_id,
                              group.c.status == "open", group.c.tier.in_(tiers))  # fmt: skip

    return where


def _twin_artists(reader: Reader) -> ColumnElement[bool]:
    ids = [i for g in reader.duplicate_artists for i in g.ids]
    link = TrackArtist.__table__
    return exists().where(link.c.track_id == Track.id, in_values(link.c.artist_id, ids)) if ids else false()


def _twin_albums(reader: Reader) -> ColumnElement[bool]:
    ids = [i for g in reader.duplicate_albums for i in g.ids]
    return in_values(Track.album_id, ids) if ids else false()


# --- files ----------------------------------------------------------------------------------------------------------------


def _files(status: str) -> Where:
    def where(_: Reader) -> ColumnElement[bool]:
        table = AudioFile.__table__
        return exists().where(table.c.track_id == Track.id, table.c.status == status)

    return where


# --- what the person plays --------------------------------------------------------------------------------------------------


def _played(reader: Reader, *where: Any) -> ColumnElement[bool]:
    return exists().where(reader.heard.c.track_id == Track.id, *where)


def _recently_added(reader: Reader) -> ColumnElement[bool]:
    return Track.added_at >= reader.since(RECENT_DAYS)


def _never_played(reader: Reader) -> ColumnElement[bool]:
    return ~_played(reader)


def _new_never_played(reader: Reader) -> ColumnElement[bool]:
    return and_(Track.added_at >= reader.since(NEW_DAYS), ~_played(reader))


def _rarely_played(reader: Reader) -> ColumnElement[bool]:
    few = reader.heard.c.plays <= RARE_PLAYS
    return and_(Track.added_at < reader.since(NEW_DAYS), _played(reader, few))


def _frequently_played(reader: Reader) -> ColumnElement[bool]:
    return _played(reader, reader.heard.c.plays >= FREQUENT_PLAYS)


def _long_ago(reader: Reader) -> ColumnElement[bool]:
    return _played(reader, reader.heard.c.last_at < reader.since(LONG_DAYS))


def _large_rarely_played(reader: Reader) -> ColumnElement[bool]:
    return and_(Track.added_at < reader.since(NEW_DAYS), _file(AudioFile.__table__.c.size_bytes >= LARGE_BYTES),
                ~_played(reader, reader.heard.c.plays > RARE_PLAYS))  # fmt: skip


def _unheard_artists(reader: Reader) -> ColumnElement[bool]:
    """None of the track's artists was ever played, in any of their tracks."""
    link, heard, own = TrackArtist.__table__, TrackArtist.__table__.alias("heard"), reader.heard
    known = select(heard.c.artist_id).where(heard.c.track_id == own.c.track_id)
    return and_(exists().where(link.c.track_id == Track.id),
                ~exists().where(link.c.track_id == Track.id, link.c.artist_id.in_(known)))  # fmt: skip


def _heard_albums(reader: Reader) -> Any:
    heard, own = Track.__table__.alias("heard_track"), reader.heard
    return select(heard.c.album_id).where(heard.c.id == own.c.track_id, heard.c.album_id.is_not(None))


def _unheard_albums(reader: Reader) -> ColumnElement[bool]:
    return and_(Track.album_id.is_not(None), Track.album_id.not_in(_heard_albums(reader)))


def _forgotten(reader: Reader) -> ColumnElement[bool]:
    return in_values(Track.id, reader.forgotten) if reader.forgotten else false()


def _got_never_played(reader: Reader) -> ColumnElement[bool]:
    job = DownloadJob.__table__
    got = exists().where(job.c.result_track_id == Track.id, job.c.state == "completed",
                         job.c.requested_by_id == reader.person.id, job.c.media == "audio")  # fmt: skip
    return and_(got, ~_played(reader))


# --- suggestions: the same, without what the person doesn't want suggested --------------------------------------------------


def _suggested(reader: Reader) -> ColumnElement[bool]:
    """Not hidden from recommendations (the track or one of its artists), and of no version type they excluded."""
    hide, link = RecommendationHide.__table__, TrackArtist.__table__
    hidden = select(hide.c.entity_id).where(hide.c.user_id == reader.person.id)
    artists = hidden.where(hide.c.entity_type == "artist")
    parts = [
        Track.id.not_in(hidden.where(hide.c.entity_type == "track")),
        ~exists().where(link.c.track_id == Track.id, link.c.artist_id.in_(artists)),
    ]
    if reader.excluded_versions is not None:
        parts.append(reader.excluded_versions)
    return and_(*parts)


def _suggest(where: Where) -> Where:
    return lambda reader: and_(where(reader), _suggested(reader))


def _started_albums(reader: Reader) -> ColumnElement[bool]:
    return and_(Track.album_id.in_(_heard_albums(reader)), ~_played(reader))


# --- quality ------------------------------------------------------------------------------------------------------------------

_status_row = RecordingQualityStatus.__table__.c


def _status(*where: Any) -> Where:
    return lambda _: exists().where(_status_row.track_id == Track.id, *where)


def _deep_analysis(*where: Any) -> ColumnElement[bool]:
    """Sonara Quality analyzed the playing file as it is now (``quality.analysis.current``)."""
    from sonara.services.quality.analysis import ALGORITHM_VERSION

    result, file = AudioAnalysisResult.__table__, AudioFile.__table__
    return exists().where(
        file.c.id == Track.primary_audio_file_id, result.c.audio_file_id == file.c.id, result.c.status == "ok",
        result.c.algorithm_version == ALGORITHM_VERSION,
        result.c.content_version.is_not_distinct_from(file.c.media_version), *where)  # fmt: skip


def verdict() -> Any:
    """What Quality says about where the sound came from; a manager's word comes first."""
    result = AudioAnalysisResult.__table__
    return func.coalesce(result.c.authenticity_override, result.c.authenticity)


def _suspected(_: Reader) -> ColumnElement[bool]:
    lossless = AudioFile.__table__.c.lossless.is_(True)
    return _deep_analysis(lossless, verdict().in_(("possible_lossy_origin", "likely_lossy_origin")))


def _not_analyzed(reader: Reader) -> ColumnElement[bool]:
    return and_(_has_file(reader), ~_deep_analysis())


def _not_assessed(reader: Reader) -> ColumnElement[bool]:
    return ~_status()(reader)


# --- the list ------------------------------------------------------------------------------------------------------------------

_ENRICH = ("enrich", "edit")
_LARGE = f"{LARGE_BYTES // 1024**2} MB"
_MISSING = (
    Check("artist", "No artist", "Tracks whose artist isn't known.", "missing", _no_artist, 10, "Artist",
          repairs=("recognize", *_ENRICH)),
    Check("album", "No album", "Tracks that belong to no album.", "missing", _no_album, 10, "Album", repairs=_ENRICH),
    Check("artwork", "No cover", "Tracks that have no picture, neither their own nor their album's.", "missing",
          _no_artwork, 10, "Cover", repairs=_ENRICH),
    Check("date", "No release year", "Tracks without a year, so they are in no decade.", "missing", _no_date, 10,
          "Release year", repairs=_ENRICH),
    Check("genre", "No genre", "Tracks without a genre.", "missing", _no_genre, 15, "Genre", repairs=_ENRICH),
    Check("identifier", "No ISRC or MusicBrainz ID",
          "Tracks without a number that says which recording they are. Finding duplicates, lyrics and better files "
          "works better with one.", "missing", _no_identifier, 15, "ISRC or MusicBrainz ID",
          repairs=("enrich", "recognize")),
    Check("lyrics", "No lyrics", "Tracks without lyrics that aren't known to be instrumental.", "missing", _no_lyrics,
          10, "Lyrics, or instrumental"),
    Check("fingerprint", "No fingerprint",
          "Tracks whose file has no acoustic fingerprint, or one from before the file changed.", "missing",
          _no_fingerprint, 10, "Fingerprint", applies=_has_file, repairs=("analyze",)),
    Check("analysis", "Not analyzed",
          "Tracks whose sound hasn't been analyzed, so their tempo, key, loudness and energy aren't known.", "missing",
          _no_analysis, 10, "Audio analysis", applies=_has_file, repairs=("analyze",)),
    Check("synced_lyrics", "No synced lyrics",
          "Tracks without lyrics that follow the song. Those with plain text only are in it, instrumental ones aren't.",
          "missing", _no_synced_lyrics),
)  # fmt: skip
_TO_LOOK_AT = (
    Check("same_number", "The same track number twice",
          "Tracks whose album has another track with the same disc and number.", "contradictions", _same_number,
          repairs=("edit",), sort="album"),
    Check("impossible_dates", "Impossible dates",
          "Tracks from the future or from before sound was recorded, and albums whose original year is after their "
          "release or whose release date has another year than their release year.", "contradictions",
          _impossible_dates, repairs=("edit",)),
    Check("sources_disagree", "Tags and MusicBrainz disagree",
          "Tracks whose file names another ISRC or MusicBrainz recording than the one Sonara matched.",
          "contradictions", _sources_disagree, repairs=("edit",)),
    Check("shared_identifier", "One ISRC or MusicBrainz ID on several tracks",
          "Tracks that share their ISRC or MusicBrainz recording ID with another one. They are the same recording, or "
          "one of the numbers is wrong.", "contradictions", _shared_identifier, repairs=("edit", "find_duplicates"),
          sort="title"),
    Check("relationships", "Relationships to confirm",
          "Tracks Sonara thinks belong to a song or were made from another recording, which nobody has confirmed.",
          "relationships", _unconfirmed_relationships, repairs=("review_versions",)),
    Check("match_review", "Matches to confirm", "Tracks with a MusicBrainz match that isn't certain enough to use.",
          "relationships", _unreviewed_match, repairs=("review_matches",)),
    Check("duplicate_files", "Duplicate files",
          "Tracks with the same file contents or the same fingerprint as another one.", "relationships",
          _duplicates(1, 2), repairs=("review_duplicates", "find_duplicates"), sort="title"),
    Check("possible_duplicates", "Possible duplicates",
          "Tracks that are probably the same recording as another one. Other versions of a song aren't in it.",
          "relationships", _duplicates(3), repairs=("review_duplicates", "find_duplicates"), sort="title"),
    Check("duplicate_artists", "Artists that may be one", "Tracks by artists who may be in the library twice.",
          "relationships", _twin_artists, repairs=("merge_artists",), sort="title"),
    Check("duplicate_albums", "Albums that may be one", "Tracks on albums that may be in the library twice.",
          "relationships", _twin_albums, repairs=("merge_albums",), sort="album"),
    Check("missing_files", "Missing files", "Tracks with a file that isn't where it was.", "files", _files("missing"),
          repairs=("scan",), only_playable=False),
    Check("unreadable_files", "Unreadable files", "Tracks with a file Sonara can't read.", "files",
          _files("unreadable"), repairs=("scan", "verify"), only_playable=False),
    Check("recently_added", "Added lately", f"Tracks added in the last {RECENT_DAYS} days.", "library",
          _recently_added),
)  # fmt: skip
_USAGE = (
    Check("never_played", "Never played", "Tracks you never played.", "usage", _never_played),
    Check("new_never_played", "New and not played yet",
          f"Tracks added in the last {NEW_DAYS} days that you haven't played.", "usage", _new_never_played),
    Check("rarely_played", "Rarely played",
          f"Tracks you played once or twice, and that have been here for more than {NEW_DAYS} days.", "usage",
          _rarely_played),
    Check("frequently_played", "Played often", f"Tracks you played at least {FREQUENT_PLAYS} times.", "usage",
          _frequently_played, sort="plays"),
    Check("not_played_lately", "Not played for a year", "Tracks you played before, but not in the last 12 months.",
          "usage", _long_ago, sort="plays"),
    Check("large_rarely_played", "Large and rarely played",
          f"Files of at least {_LARGE} that you played twice at most, and that have been here for more than {NEW_DAYS} "
          "days. Sonara deletes nothing because of it.", "usage", _large_rarely_played, sort="size"),
    Check("artists_never_played", "Artists you never heard", "Tracks by artists of whom you never played anything.",
          "usage", _unheard_artists, sort="spread"),
    Check("albums_never_played", "Albums you never opened", "Tracks on albums of which you never played anything.",
          "usage", _unheard_albums, sort="album"),
    Check("forgotten_favorites", "Forgotten favorites",
          "Tracks you played a lot once and haven't played for long, as Time Machine found them.", "usage", _forgotten,
          sort="plays"),
    Check("got_never_played", "Downloaded for you, never played",
          "Tracks Sonara downloaded because you asked for them, and that you haven't played.", "usage",
          _got_never_played),
    # made for playlists: without what somebody doesn't want suggested
    Check("explore_artists", "Artists to discover",
          "Tracks by artists of your library you never heard, taking turns between the artists.", "suggestions",
          _suggest(_unheard_artists), sort="spread"),
    Check("explore_albums", "Albums you know in part",
          "Tracks you never played, on albums you played something of.", "suggestions", _suggest(_started_albums),
          sort="spread"),
    Check("explore_new", "New and waiting", f"Tracks added in the last {NEW_DAYS} days that you haven't played.",
          "suggestions", _suggest(_new_never_played)),
    Check("explore_again", "Favorites to play again",
          "Forgotten favorites, without what you don't want suggested.", "suggestions", _suggest(_forgotten),
          sort="plays"),
)  # fmt: skip
_QUALITY = (
    Check("below_quality", "Below the wanted quality",
          "Tracks whose file is below what their quality profile asks for.", "quality",
          _status(_status_row.compliance == "below_minimum"), permission="quality.use", repairs=("find_better",)),
    Check("temporary_quality", "Only until something better comes",
          "Tracks with a file that is meant to be replaced by a better one.", "quality",
          _status(or_(_status_row.compliance == "temporary", _status_row.temporary)), permission="quality.use",
          repairs=("find_better",)),
    Check("upgrade_available", "Better file available", "Tracks for which Sonara Quality found a better file.",
          "quality", _status(_status_row.upgrade_available), permission="quality.use", repairs=("find_better",)),
    Check("suspected_conversion", "Lossless in name only",
          "Tracks in a lossless format whose sound shows traces of a lossy file they were probably made from.",
          "quality", _suspected, permission="quality.use", repairs=("find_better", "review_conversions")),
    Check("quality_not_analyzed", "Quality not analyzed",
          "Tracks whose file hasn't been analyzed in depth, so nothing can be said about where its sound came from.",
          "quality", _not_analyzed, permission="quality.use", repairs=("analyze_quality",)),
    Check("no_quality_profile", "No quality profile",
          "Tracks no quality profile applies to. Without one, nothing is above or below what is wanted.", "quality",
          _status(_status_row.compliance == "no_profile"), permission="quality.use"),
    Check("quality_not_assessed", "Quality not looked at yet",
          "Tracks Sonara Quality hasn't compared with their quality profile yet.", "quality", _not_assessed,
          permission="quality.use"),
)  # fmt: skip

_ALL = (*_MISSING, *_TO_LOOK_AT, *_USAGE, *_QUALITY)
CHECKS: dict[str, Check] = {c.key: c for c in _ALL}
PARTS: tuple[Check, ...] = tuple(c for c in _ALL if c.weight)


def get(key: str) -> Check:
    found = CHECKS.get(key)
    if found is None:
        raise ValidationFailed(
            {"check": [f"there is no check called {key!r}; there are {', '.join(CHECKS)}"]}
        )
    return found


def library_checks() -> list[Check]:
    """The checks that say the same to everybody who sees the whole library."""
    return [c for c in _ALL if not c.personal]


def available(check: Check) -> ColumnElement[bool]:
    """The tracks a check is about: those that can be played, or every track that isn't in the recycle bin."""
    return Track.available.is_(True) if check.only_playable else Track.deleted_at.is_(None)


def condition(reader: Reader, check: Check) -> ColumnElement[bool]:
    """The tracks a check finds, as one condition on ``Track``."""
    return and_(available(check), check.where(reader))
