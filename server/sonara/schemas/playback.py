"""What players report about plays (``services/play_reports.py``): one event, a batch that waited on the device, and
how playing went."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BeforeValidator, ConfigDict, Field, TypeAdapter, ValidationError, WithJsonSchema

from sonara.schemas.common import Schema, Storable, UTCDateTime
from sonara.schemas.playlists import QueueContext
from sonara.services.play_reports import MAX_MS, REPORT_FIELDS, PlayReport, whole_number

MAX_EVENTS = 100  # in one batch

_DATE = TypeAdapter(datetime)
_UUID = TypeAdapter(uuid.UUID)


# Optional fields never cost the play: a value that can't be read is dropped here, one out of range is moved into it or
# dropped by ``PlayReport.clean``. Hence the loose validators.


def _loosely(adapter: TypeAdapter[Any]) -> BeforeValidator:
    def read(value: Any) -> Any:
        try:
            return adapter.validate_python(value) if value is not None else None
        except ValidationError:
            return None

    return BeforeValidator(read)


def _only(*types: type) -> BeforeValidator:
    return BeforeValidator(
        lambda v: v if isinstance(v, types) and not (isinstance(v, bool) and bool not in types) else None
    )


Number = Annotated[float | None, _only(int, float), WithJsonSchema({"type": "number", "nullable": True})]
Text = Annotated[str | None, _only(str)]
Flag = Annotated[bool | None, _only(bool)]
Moment = Annotated[datetime | None, _loosely(_DATE)]
Id = Annotated[uuid.UUID | None, _loosely(_UUID)]


def _known_context(value: Any) -> Any:
    """A context this server doesn't know (a newer client's) is left out; a known one keeps its type at least."""
    if value is None or isinstance(value, QueueContext):
        return value
    for candidate in (value, {"type": value.get("type")} if isinstance(value, dict) else None):
        try:
            return QueueContext.model_validate(candidate)
        except ValidationError:
            continue
    return None


class ListeningEventIn(Schema):
    """One play, reported again and again under the same ``client_event_id``. Fields this server doesn't know are
    ignored, so a newer client's plays aren't lost."""

    model_config = ConfigDict(from_attributes=True, extra="ignore")

    client_event_id: Storable = Field(min_length=1, max_length=64)
    track_id: uuid.UUID
    started_at: UTCDateTime
    played_ms: Annotated[int, BeforeValidator(lambda v: min(v, MAX_MS) if isinstance(v, int | float) else v)] = Field(
        ge=0, description="Media time heard, replayed parts again; without pauses, buffering and skipped-over parts")  # fmt: skip
    final: bool = False
    context: Annotated[QueueContext | None, BeforeValidator(_known_context)] = None
    # the client played its own cached copy (Phase 34; for Sonara Flow's "client has cached media")
    cached: Flag = None

    # From here on only clients that saw ``features.playback_events`` >= 2 (Phase 43)
    schema_version: Number = None
    client_time: Moment = Field(default=None, description="The client's clock when it sends this")
    ended_at: Moment = Field(default=None, description="The client's clock when the play last moved")
    client: Text = Field(default=None, description="web, desktop, or a short name of another client")
    device_id: Id = None
    source_kind: Text = Field(
        default=None, description="What started this track (mix, radio, autoplay, search…)"
    )
    source_ref: Text = None
    wall_ms: Number = Field(default=None, description="Time at the clock while it played")
    covered_ms: Number = Field(default=None, description="Distinct parts of the track heard")
    crossfade_ms: Number = Field(default=None, description="How long its end went on under the next song")
    start_position_ms: Number = None
    end_position_ms: Number = None
    speed: Number = Field(default=None, description="Average playback speed of the play")
    offline: Flag = None
    shuffle: Flag = None
    repeat_mode: Text = None
    continues: Text = Field(default=None, description="The client_event_id this play goes on from")
    interrupted: Flag = Field(default=None, description="Over here, but it may go on elsewhere")
    pauses: Number = None
    seeks: Number = None

    def report(self) -> PlayReport:
        return PlayReport(**{name: getattr(self, name) for name in REPORT_FIELDS})


class ListeningEventOut(Schema):
    recorded: bool
    counted: bool
    completed: bool
    skipped: bool
    # why it wasn't recorded (history_off, shared, deleted); left out when it was, as before
    reason: str | None = Field(default=None, exclude_if=lambda value: value is None)


class ListeningEventBatchIn(Schema):
    model_config = ConfigDict(extra="ignore")

    client_time: Moment = Field(default=None, description="The client's clock when it sends the batch")
    events: list[dict[str, Any]] = Field(
        max_length=MAX_EVENTS, description="Bodies of POST /playback/events; each is judged on its own"
    )


class ListeningEventResult(Schema):
    client_event_id: str | None
    status: Literal["recorded", "duplicate", "refused"]
    # refused: history_off, shared (only passed on to the person's services), deleted, invalid, too_old,
    # track_not_found, id_in_use
    reason: str | None = None
    counted: bool = False
    completed: bool = False
    skipped: bool = False


class ListeningEventBatchOut(Schema):
    results: list[ListeningEventResult]


class PlaybackDiagnosticsIn(Schema):
    """How playing a song went, without saying which. Odd values are dropped like a play's."""

    model_config = ConfigDict(extra="ignore")

    client: Text = None
    delivery: Text = Field(default=None, description="stream, or offline (a copy on the device)")
    startup_ms: Number = Field(default=None, description="From asking for the song to hearing it")
    stalls: Number = Field(default=None, description="How often it stopped to load")
    stalled_ms: Number = None
    errors: Annotated[list[str], BeforeValidator(lambda v: [x for x in v[:5] if isinstance(x, str)]
                                                 if isinstance(v, list) else [])] = Field(default_factory=list)  # fmt: skip

    def whole(self, name: str, high: int = 10 * 60 * 1000) -> int | None:
        return whole_number(getattr(self, name), 0, high)


class PlaybackDiagnosticsOut(Schema):
    recorded: bool
