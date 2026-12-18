"""What can be done about what a check finds (spec 58.23, 58.24): the jobs, routes and pages the library has already.

Insights starts nothing itself. A :class:`Repair` says which existing route to call, with what and with which
permission; the route checks it again. ``kind``:

* ``start``: a job for the whole library, one request without choosing tracks;
* ``tracks``: the same for chosen tracks, ``{"track_ids": […]}``, at most ``max_tracks`` at once;
* ``track``: one request per track, its id is in the path;
* ``page``: a page where a person decides.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy.orm import Session

from sonara.models import User

__all__ = ["REPAIRS", "Repair", "Switches", "offered", "switches"]


@dataclass(frozen=True)
class Repair:
    key: str
    label: str
    sentence: str
    kind: Literal["start", "tracks", "track", "page"]
    permission: str
    path: str
    body: dict[str, Any] = field(default_factory=dict)
    max_tracks: int | None = None
    needs: str | None = None  # a field of Switches: what has to be on for it


_ALL = (
    Repair("enrich", "Look up metadata", "Looks tracks up on MusicBrainz that haven't been yet, and gets missing covers.",
           "start", "metadata.edit", "/metadata/enrichment/run", needs="musicbrainz"),
    Repair("enrich_again", "Look these up again", "Asks MusicBrainz about these tracks again.", "tracks", "metadata.edit",
           "/metadata/enrichment/refresh", max_tracks=5000, needs="musicbrainz"),
    Repair("recognize", "Recognize by sound",
           "Compares fingerprints to find out what unidentified tracks are.", "start", "metadata.edit",
           "/recognition/queue", {"all_unidentified": True}, needs="recognition"),
    Repair("analyze", "Analyze audio", "Analyzes and fingerprints the files that are due.", "start", "metadata.edit",
           "/metadata/analysis/run", needs="some_analysis"),
    Repair("find_duplicates", "Look for duplicates", "Compares the whole library again.", "start", "library.manage",
           "/library/duplicates/scan"),
    Repair("scan", "Scan the library", "Reads the library folders again and finds files that moved.", "start",
           "library.scan", "/library/scan", {"kind": "incremental"}),
    Repair("verify", "Verify files", "Decodes the files to see whether they are damaged.", "tracks", "quality.manage",
           "/quality/verify", max_tracks=1000),
    Repair("find_better", "Look for a better file", "Searches for a better file of this track.", "track", "quality.use",
           "/tracks/{track_id}/quality/search-upgrades"),
    Repair("analyze_quality", "Analyze quality", "Analyzes this track's files in depth.", "track", "quality.use",
           "/tracks/{track_id}/quality/analyze"),
    Repair("edit", "Edit", "Open a track and correct it.", "page", "metadata.edit", "/tracks/{track_id}"),
    Repair("review_versions", "Review relationships", "Confirm or reject what Sonara found.", "page", "metadata.edit",
           "/library/version-review"),
    Repair("review_matches", "Review matches", "Choose the right MusicBrainz match.", "page", "metadata.edit", "/review"),
    Repair("review_duplicates", "Review duplicates", "Compare duplicates and decide which to keep.", "page",
           "library.manage", "/library/duplicates"),
    Repair("merge_artists", "Compare and merge artists", "Compare artists that may be one.", "page", "metadata.edit",
           "/insights/library"),
    Repair("merge_albums", "Compare and merge albums", "Compare albums that may be one.", "page", "metadata.edit",
           "/insights/library"),
    Repair("review_conversions", "Review suspected conversions", "See what the analysis found in each file.", "page",
           "quality.use", "/quality/suspected-transcodes"),
)  # fmt: skip
REPAIRS: dict[str, Repair] = {r.key: r for r in _ALL}


@dataclass(frozen=True)
class Switches:
    """What this server may and can do. A part of the score whose switch is off isn't counted as missing."""

    musicbrainz: bool
    recognition: bool
    analysis: bool
    fingerprints: bool
    lyrics: bool

    @property
    def some_analysis(self) -> bool:
        """The job does what this server can: the sound, the fingerprints, or both."""
        return self.analysis or self.fingerprints


def switches(db: Session) -> Switches:
    from sonara.services.analysis import decode, fingerprint
    from sonara.services.metadata import enrichment
    from sonara.services.settings import AnalysisSettings, LyricsSettings, RecognitionSettings, get_group

    analysis = get_group(db, "analysis", AnalysisSettings).enabled
    lyrics = get_group(db, "lyrics", LyricsSettings)
    return Switches(
        musicbrainz=enrichment.config(db).musicbrainz,
        recognition=get_group(db, "recognition", RecognitionSettings).enabled,
        analysis=analysis and decode.ffmpeg_binary() is not None,
        fingerprints=analysis and fingerprint.fpcalc_binary() is not None,
        lyrics=lyrics.lrclib_enabled or lyrics.lrcred_enabled,
    )


def offered(db: Session, user: User) -> list[tuple[Repair, bool]]:
    """What this person may start, and whether it can work now."""
    on = switches(db)
    return [
        (r, r.needs is None or bool(getattr(on, r.needs))) for r in _ALL if user.has_permission(r.permission)
    ]
