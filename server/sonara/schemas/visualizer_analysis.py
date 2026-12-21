"""Shapes of the Visualizer's stored analysis and of cover colors (Phase 44, builder S2)."""

from __future__ import annotations

import uuid
from typing import Literal

from pydantic import Field

from sonara.schemas.common import Schema


class VisualizerSection(Schema):
    """A part of the song, worked out (estimated). Times in seconds."""

    start: float
    end: float
    kind: Literal["section", "quiet", "rise", "drop"]
    energy: float = Field(ge=0, le=1)
    confidence: float = Field(ge=0, le=1)


class VisualizerAnalysisOut(Schema):
    """What a song sounds like, 20 values a second, for a picture that can't hear it. ``bands`` to ``centroid`` and
    ``onset_levels`` are bytes in base64; docs/API.md, "Stored analysis", says what a byte stands for. ``covers_ms`` is
    smaller than ``duration_ms`` when only the beginning was analysed."""

    format: Literal["sonara.visualizer.analysis"]
    version: int
    algorithm: int
    track_id: uuid.UUID
    basis: Literal["stored"]
    beat_basis: Literal["estimated"]
    fps: int
    frames: int
    duration_ms: int
    covers_ms: int
    band_edges_hz: list[float]
    bands: str
    levels: str
    peaks: str
    balance: str
    width: str
    loudness: str
    flux: str
    centroid: str
    onsets: list[float]
    onset_levels: str
    bpm: float | None
    bpm_confidence: float
    beats: list[float]
    sections: list[VisualizerSection]


class VisualizerAnalysisPending(Schema):
    """202: it's being made (the event ``visualizer.analysis.ready`` follows), or the song's file is out of reach
    (``waiting``, with the reason)."""

    state: Literal["preparing", "waiting"]
    reason: str | None = None
    retry_after_ms: int


class VisualizerColors(Schema):
    """``basis``: ``artwork`` (its own cover), ``covers`` (those of what is in it) or ``none`` (no colors: take the
    theme's). ``palette``: at most 6, the most common first."""

    kind: Literal["track", "album", "artist", "playlist", "collection", "blend"]
    id: uuid.UUID
    basis: Literal["artwork", "covers", "none"]
    primary: str | None
    vivid: str | None
    palette: list[str]


class VisualizerPaletteOut(Schema):
    items: list[VisualizerColors]
