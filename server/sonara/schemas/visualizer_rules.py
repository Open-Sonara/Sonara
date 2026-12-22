"""Shapes of rules and of what is chosen for a moment (Phase 44; ``api/v1/visualizer_rules.py``)."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import Field

from sonara.schemas.common import Schema, Storable, UTCDateTime, Written
from sonara.schemas.visualizer import VisualizerPresetBrief
from sonara.services.visualizer.collections import DeviceType

Screen = Literal["small", "tv", "vertical"]
Weekday = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
Reason = Literal["missing", "category", "strong", "empty", "unreadable"]


# --- rules ----------------------------------------------------------------------------------------------------------------


class VisualizerChoice(Schema):
    value: str
    label: str


class VisualizerRuleField(Schema):
    """Something a condition can ask. ``kind``: ``things`` (``value`` is a list of ids of ``of``), ``choices`` (a list of the
    values of ``choices``), ``number`` (one, or two with ``between``; ``min`` to ``max``), ``yes_no`` (true or false) or
    ``time`` (two times: ``["22:00", "06:00"]``). ``needs_song``: it never fits while nothing plays."""

    field: str
    label: str
    help: str
    kind: Literal["things", "choices", "number", "yes_no", "time"]
    ops: list[Literal["is", "is_not", "at_least", "at_most", "between"]]
    needs_song: bool
    of: (
        Literal[
            "track", "artist", "album", "genre", "mood", "playlist", "collection", "blend", "era", "device"
        ]
        | None
    )
    unit: str | None
    min: float | None
    max: float | None
    choices: list[VisualizerChoice] | None


class VisualizerRuleFields(Schema):
    """``limits``: ``rules`` of a person, ``conditions`` and ``depth`` of one rule, ``values`` of one condition."""

    fields: list[VisualizerRuleField]
    limits: dict[str, int]


class VisualizerRuleOut(Schema):
    """A rule. ``when`` and ``then``: what it says, in words. ``names``: id → name of the things its conditions name; one that
    is gone, or that you can't see any more, isn't in it. ``problem``: why it's passed over: ``missing`` (its preset or
    collection is gone or no longer shared), ``category`` (you switched its preset's kind off) or ``unreadable``."""

    id: uuid.UUID
    name: str
    enabled: bool
    position: int
    conditions: dict[str, Any]
    action: dict[str, Any]
    when: str | None
    then: str | None
    names: dict[str, str]
    preset: VisualizerPresetBrief | None
    collection: str | None
    problem: Literal["missing", "category", "unreadable"] | None
    created_at: UTCDateTime
    updated_at: UTCDateTime


class VisualizerRuleList(Schema):
    """In the order they are asked: the first that fits decides."""

    items: list[VisualizerRuleOut]


class VisualizerRuleCreate(Written):
    """``name``: without one it's called after its conditions. ``first``: before the others instead of behind them."""

    conditions: dict[str, Any]
    action: dict[str, Any]
    name: str | None = Field(default=None, max_length=1000)
    enabled: bool = True
    first: bool = False


class VisualizerRuleUpdate(Written):
    """``conditions`` and ``action`` are replaced as a whole. An empty name calls it after its conditions again."""

    conditions: dict[str, Any] | None = None
    action: dict[str, Any] | None = None
    name: str | None = Field(default=None, max_length=1000)
    enabled: bool | None = None


class VisualizerRuleOrder(Schema):
    ids: list[uuid.UUID] = Field(max_length=500)


# --- a moment -------------------------------------------------------------------------------------------------------------


class VisualizerContextIn(Schema):
    """What the song is played from, as the player keeps it: ``{"type": "playlist", "id": "…"}``."""

    type: Storable = Field(max_length=32)
    id: Storable | None = Field(default=None, max_length=100)


class VisualizerMoment(Schema):
    """What the player knows about now; all of it can be left out. ``device_type`` counts when ``device_id`` isn't one of
    your devices. ``theme``: the look this device shows, when it isn't the one of your account (``default``: Sonara's own).
    ``screen``: what fits of it. ``timezone`` counts while you saved none. ``time`` (``22:30``) and ``weekday``: another time
    than now."""

    track_id: uuid.UUID | None = None
    context: VisualizerContextIn | None = None
    device_id: uuid.UUID | None = None
    device_type: DeviceType | None = None
    theme: Storable | None = Field(default=None, max_length=64)
    screen: list[Screen] = Field(default_factory=list, max_length=3)
    timezone: Storable | None = Field(default=None, max_length=64)
    time: str | None = Field(default=None, pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
    weekday: Weekday | None = None


class VisualizerPickCollection(Schema):
    """``version``: ask ``GET /visualizer/collections/{id}/resolved`` again when it's another one."""

    id: uuid.UUID
    name: str
    version: int


class VisualizerPickRule(Schema):
    id: uuid.UUID
    name: str


class VisualizerPickPalette(Schema):
    source: Literal["preset", "artwork", "playlist", "theme", "custom", "genre", "time", "procedural"]
    colors: list[str]


class VisualizerPickSkipped(Schema):
    """What would have been shown. ``by``: which step chose it. ``reason``: ``missing``, ``category``, ``strong``, or
    ``empty`` (nothing of a collection can be shown here)."""

    by: Literal["rule", "blend", "placed", "rotation", "device", "start", "theme"]
    reason: Reason
    name: str | None
    ref: str | None
    rule_id: uuid.UUID | None


class VisualizerPick(Schema):
    """What shows now: a ``preset`` or a ``collection``, one of them. ``by`` says where it comes from (``blend``: the look the
    Blend it's played from shares), ``reason`` the same for a person. ``rule``: the one that fits, also when it only changes colors or strength. ``palette``, ``intensity``,
    ``brightness``: instead of your settings while this plays (null: your settings). ``mode`` ``video``: the music video when
    the song has one, else what is chosen here."""

    preset: VisualizerPresetBrief | None
    collection: VisualizerPickCollection | None
    by: Literal["rule", "blend", "placed", "rotation", "device", "start", "theme", "last", "default"]
    reason: str
    rule: VisualizerPickRule | None
    palette: VisualizerPickPalette | None
    palette_from: Literal["rule", "blend", "theme"] | None
    intensity: float | None
    brightness: float | None
    mode: Literal["video", "ambient"] | None
    transition: str | None
    skipped: list[VisualizerPickSkipped]


# --- trying rules out -----------------------------------------------------------------------------------------------------


class VisualizerRuleDraft(Written):
    conditions: dict[str, Any]
    action: dict[str, Any] | None = None


class VisualizerRuleTestIn(VisualizerMoment):
    """A moment, and with ``rule`` one that isn't saved: only that one is tried then."""

    rule: VisualizerRuleDraft | None = None


class VisualizerConditionTried(Schema):
    """``says``: the condition in words. ``known``: what is known about that here ("128 BPM"); null: nothing."""

    says: str
    fits: bool
    known: str | None


class VisualizerRuleTried(Schema):
    """``wins``: it's the one that decides. ``skipped``: it fits, but what it shows can't be shown here."""

    id: uuid.UUID | None
    name: str
    enabled: bool
    fits: bool
    wins: bool
    skipped: Reason | None
    conditions: list[VisualizerConditionTried]


class VisualizerRulesTried(Schema):
    items: list[VisualizerRuleTried]
