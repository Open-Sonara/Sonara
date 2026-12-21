"""Shapes of the Visualizer's timelines (Phase 44, builder S2). A timeline's document is an object here on purpose: its shape
is the engine's (``services/visualizer/timeline_documents.py`` checks it)."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import Field

from sonara.schemas.common import Schema, Storable, UTCDateTime, Written
from sonara.schemas.visualizer import (
    Flashing,
    Visibility,
    VisualizerNoteOut,
    VisualizerPackageOut,
)

TrackState = Literal["linked", "unavailable", "none"]


class VisualizerTimelineTrack(Schema):
    """The song a timeline is for, as it is now."""

    id: uuid.UUID
    title: str
    artist: str
    duration_ms: int | None
    artwork_url: str | None
    available: bool


class VisualizerRecording(Schema):
    """The recording a timeline was made for."""

    title: str
    artist: str
    duration_ms: int | None
    isrc: str | None
    mbid: str | None


class VisualizerTimelineOut(Schema):
    """A timeline in a list. ``track`` null: ``track_state`` says whether the song is ``unavailable`` (in the bin, or hidden
    from you) or there is ``none``. ``needs_check``: the times may not fit (the song is ``off_ms`` longer now than what it was
    made for, or it was only probably this recording): it doesn't play by itself until ``timing_checked`` is said.
    ``flashing``: how much its changes alone can flash. ``package``: where an installed one comes from."""

    id: uuid.UUID
    name: str
    description: str
    author: str
    license: str
    mine: bool
    shared_by: str | None
    visibility: Visibility
    enabled: bool
    origin: Literal["own", "copy", "import", "template", "module"]
    package: VisualizerPackageOut | None
    track: VisualizerTimelineTrack | None
    track_state: TrackState
    recording: VisualizerRecording
    needs_check: bool
    off_ms: int | None
    markers: int
    tracks: int
    flashing: Flashing
    version: int
    created_at: UTCDateTime
    updated_at: UTCDateTime


class VisualizerTimelinePage(Schema):
    items: list[VisualizerTimelineOut]
    next_cursor: str | None


class VisualizerTimelinePreset(Schema):
    """A preset a timeline names. ``name`` null: it's gone, or you can't see it; nothing changes at that place."""

    ref: str
    name: str | None


class VisualizerTimelineDetail(VisualizerTimelineOut):
    """``document``: what the engine reads, with its recording."""

    document: dict[str, Any]
    presets: list[VisualizerTimelinePreset]


class VisualizerTimelineSaved(Schema):
    """``notes``: what was left out (``dropped``) or should be known (``missing_preset``, ``private_preset``, ``detached``)."""

    timeline: VisualizerTimelineDetail
    notes: list[VisualizerNoteOut]


class VisualizerTimelineCreate(Written):
    """``document``: without one an empty timeline. ``name``: without one the document's, else the song's title."""

    track_id: uuid.UUID
    document: dict[str, Any] | None = None
    name: str | None = Field(default=None, max_length=1000)
    enabled: bool = True
    visibility: Visibility = "private"


class VisualizerTimelineUpdate(Written):
    """``version``: the one the change was made from (409 when somebody saved in between). ``track_id``: the song it's for from
    now on. ``timing_checked`` true: somebody looked, the times fit the song as it is now."""

    version: int = Field(ge=1)
    document: dict[str, Any] | None = None
    name: str | None = Field(default=None, max_length=1000)
    enabled: bool | None = None
    visibility: Visibility | None = None
    track_id: uuid.UUID | None = None
    timing_checked: bool = False


class VisualizerTimelineCopyIn(Schema):
    name: Storable | None = Field(default=None, max_length=100)


# --- which one plays ------------------------------------------------------------------------------------------------------


class VisualizerTimelineRef(Schema):
    """A timeline of a song, without what is in it."""

    id: uuid.UUID
    name: str
    mine: bool
    shared_by: str | None
    enabled: bool
    needs_check: bool
    version: int
    updated_at: UTCDateTime


class VisualizerTrackTimelines(Schema):
    """``plays``: your own that runs by itself (on, and its timing fits). Shared ones are yours to choose."""

    track_id: uuid.UUID
    plays: uuid.UUID | None
    timelines: list[VisualizerTimelineRef]


class VisualizerTrackTimelinesList(Schema):
    items: list[VisualizerTrackTimelines]


# --- files ----------------------------------------------------------------------------------------------------------------


class VisualizerTimelineImport(Written):
    """``document``: a file as Sonara exports it. ``track_id``: the song it's for; without it the server looks for the
    recording the file names."""

    document: dict[str, Any]
    track_id: uuid.UUID | None = None
    name: str | None = Field(default=None, max_length=1000)


class VisualizerTimelineCandidate(Schema):
    """A song that could be it. ``problem``: why it isn't sure: ``version`` or ``edit`` (another recording), ``mastering``,
    ``length``, ``title``, ``unknown``; null: it is."""

    track: VisualizerTimelineTrack
    basis: Literal["file", "isrc", "musicbrainz", "title"]
    score: int
    problem: Literal["version", "edit", "mastering", "length", "title", "unknown"] | None


class VisualizerTimelineMatch(Schema):
    """``linked``: it's this song. ``check``: probably, look at the timing first. ``none``: nothing here is, choose a song.
    ``basis`` null: you said so."""

    state: Literal["linked", "check", "none"]
    basis: Literal["file", "isrc", "musicbrainz", "title"] | None
    candidates: list[VisualizerTimelineCandidate]


class VisualizerTimelineImported(VisualizerTimelineSaved):
    match: VisualizerTimelineMatch


# --- proposals ------------------------------------------------------------------------------------------------------------


class VisualizerProposalsIn(Schema):
    track_id: uuid.UUID


class VisualizerMarker(Schema):
    """A marker as a timeline's document has it. Times in seconds."""

    id: str
    time: float
    end: float
    kind: str
    label: str
    basis: Literal["estimated"]


class VisualizerProposal(Schema):
    """``confidence``: how clear its beginning is. ``energy``: how loud the part is next to the loudest one. Both 0 to 1."""

    marker: VisualizerMarker
    confidence: float
    energy: float


class VisualizerProposalsOut(Schema):
    """Worked out from the sound: always say "Estimated" where they're shown. ``covers_ms`` smaller than ``duration_ms``: the
    rest of the song wasn't analysed."""

    basis: Literal["estimated"]
    covers_ms: int
    duration_ms: int
    items: list[VisualizerProposal]
