"""The built-in dashboard templates (spec 58.35): personal overview, music discovery, artist exploration, audio, library
health, storage and bandwidth, server administration.

A template is a list of :class:`Slot` in sections: a question or a ready-made widget each, several when one may do instead of
another (the first this server can answer is taken). :func:`build` makes the widgets this person can have; a slot over data this
server doesn't have, or that isn't for them, is left out with the reason. So a template needs nothing to be there when it is
written, and grows with what is registered: ``tests/unit/test_insights_templates.py`` checks every question whose data is there.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from sonara.core.errors import Forbidden, ValidationFailed
from sonara.services.insights import widgets
from sonara.services.insights.query import datasets
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.schema import Period
from sonara.services.insights.widgets import Frame

__all__ = ["TEMPLATES", "Built", "Slot", "Template", "ask", "build", "fill", "get", "questions"]


@dataclass(frozen=True)
class Slot:
    """``asks``: what it may show, the best first: a question without a period, or the key of a ready-made widget."""

    title: str
    type: str
    asks: tuple[Mapping[str, Any] | str, ...]
    size: tuple[int, int] = (2, 1)
    filters: Mapping[str, Any] | None = None
    options: Mapping[str, Any] = field(default_factory=dict)
    period: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class Template:
    key: str
    name: str
    description: str
    icon: str
    sections: tuple[tuple[str, tuple[Slot, ...]], ...]
    period: str | None = None
    compare: str | None = "previous"


@dataclass
class Built:
    config: dict[str, Any]
    widgets: list[dict[str, Any]] = field(default_factory=list)
    left_out: list[dict[str, str]] = field(default_factory=list)  # {title, reason}
    forbidden: bool = False  # something was left out because it isn't for this person


def ask(dataset: str, metrics: str, dimensions: str = "", *, limit: int | None = None, sort: str | None = None,
        filters: Mapping[str, Any] | None = None, other: bool = False) -> dict[str, Any]:  # fmt: skip
    """A question in short: names separated by spaces; ``sort``: ``"plays"`` or ``"plays asc"``."""
    out: dict[str, Any] = {"dataset": dataset, "metrics": metrics.split(), "dimensions": dimensions.split()}
    if limit is not None:
        out["limit"] = limit
    if sort is not None:
        by, _, direction = sort.partition(" ")
        out["sort"] = [{"by": by, "direction": direction or "desc"}]
    if filters is not None:
        out["filters"] = dict(filters)
    if other:
        out["other"] = True
    return out


def fill(ctx: Context, slot: Slot, frame: Frame, ident: str) -> tuple[dict[str, Any] | None, str, bool]:
    """The first widget of a slot this person can have: ``(widget, reason, forbidden)``."""
    reason, forbidden = "", False
    for choice in slot.asks:
        source = {"preset": choice} if isinstance(choice, str) else {"query": dict(choice)}
        raw = {"id": ident, "type": slot.type, "title": slot.title, "size": {"w": slot.size[0], "h": slot.size[1]},
               "options": dict(slot.options), **source}  # fmt: skip
        if slot.filters is not None:
            raw["filters"] = dict(slot.filters)
        if slot.period is not None:
            raw["period"] = dict(slot.period)
        widget = widgets.read(raw)
        try:
            widgets.check(ctx, widget, frame, "widget")
        except Forbidden as exc:
            reason, forbidden = reason or exc.message, True
            continue
        except ValidationFailed as exc:
            dataset = str(widgets.asked_or_none(widget).get("dataset") or choice)
            reason = reason or (widgets.no_data(dataset) if datasets.get(dataset) is None else exc.message)
            continue
        return widget.dump(), "", forbidden
    return None, reason, forbidden


def build(ctx: Context, template: Template) -> Built:
    """The template's definition for this person, and what had to be left out."""
    period = Period(preset=template.period) if template.period else None
    frame = Frame(period or Period(preset="last_30"))
    out = Built({"sections": [], "columns": 4})
    if period is not None:
        out.config["period"] = period.dump()
    if template.compare is not None:
        out.config["compare"] = template.compare
    number = 0
    for title, slots in template.sections:
        made = []
        for slot in slots:
            number += 1
            widget, reason, forbidden = fill(ctx, slot, frame, f"w{number}")
            if widget is None:
                out.left_out.append({"title": slot.title, "reason": reason})
                out.forbidden = out.forbidden or forbidden
            else:
                made.append(widget)
        if made:
            out.config["sections"].append({"title": title, "widgets": made})
            out.widgets += made
    return out


def questions(slots: Sequence[Slot]) -> list[tuple[Slot, dict[str, Any]]]:
    """Every question written out in these slots (for the tests)."""
    return [(slot, dict(choice)) for slot in slots for choice in slot.asks if not isinstance(choice, str)]


# --- the seven ----------------------------------------------------------------------------------------------------------

L, D = "listening", "history_days"  # D: the days alone, where everything else is still being counted

PERSONAL = Template(
    "personal_overview", "Personal overview", "How much you listened, when, and to whom.", "chart-line",
    (
        ("At a glance", (
            Slot("Listening time", "stat", (ask(L, "listened_ms"), ask(D, "listened_ms")), (1, 1)),
            Slot("Plays", "stat", (ask(L, "plays"), ask(D, "plays")), (1, 1)),
            Slot("Different tracks", "stat", (ask(L, "unique_tracks"),), (1, 1)),
            Slot("Active days", "stat", (ask(L, "active_days"), ask(D, "active_days")), (1, 1)),
            Slot("Listening over time", "line", (ask(L, "listened_ms", "day"), ask(D, "listened_ms", "day")), (4, 1)),
        )),
        ("What you played", (
            Slot("Top artists", "bar", (ask(L, "plays", "artist", limit=10),)),
            Slot("Top tracks", "table", (ask(L, "plays listened_ms", "track", limit=10),)),
            Slot("Top albums", "table", (ask(L, "plays listened_ms", "album", limit=10),)),
            Slot("Top genres", "bar", (ask(L, "plays", "genre", limit=10),)),
        )),
        ("When", (
            Slot("Days of the week", "bar", (ask(L, "listened_ms", "weekday"), ask(D, "listened_ms", "weekday"))),
            Slot("Hours of the day", "bar", (ask(L, "listened_ms", "hour"),)),
            Slot("Listening calendar", "calendar", ("listening_calendar",), (4, 1), period={"preset": "year"}),
        )),
    ),
)  # fmt: skip

DISCOVERY = Template(
    "music_discovery", "Music discovery", "What you heard for the first time, and where you found it.", "sparkles",
    (
        ("New to you", (
            Slot("Tracks discovered", "stat", (ask("discovery", "tracks"),), (1, 1)),
            Slot("Artists discovered", "stat", (ask("discovery", "artists"),), (1, 1)),
            Slot("Discoveries over time", "line", (ask("discovery", "tracks", "week"),)),
            Slot("Where you found them", "bar", (ask("discovery", "tracks", "source_kind", limit=10),)),
            Slot("New artists", "table", (ask("discovery", "tracks", "artist", limit=10),)),
            Slot("Genres you discovered in", "bar", (ask("discovery", "tracks", "genre", limit=10),)),
        )),
        ("Recommendations", (
            Slot("Offered and played", "bar", (ask("recommendations", "offered played", "surface", limit=10),)),
            Slot("Heard to the end", "bar", (ask("recommendations", "completion_rate", "algorithm", limit=10),)),
        )),
    ),
)  # fmt: skip

ARTISTS = Template(
    "artist_exploration", "Artist exploration", "The artists you play most, and how far you went into their music.",
    "users",
    (
        ("Your artists", (
            Slot("Different artists", "stat", (ask(L, "unique_artists"),), (1, 1)),
            Slot("Different albums", "stat", (ask(L, "unique_albums"),), (1, 1)),
            Slot("Top artists", "bar", (ask(L, "listened_ms", "artist", limit=15),), (2, 2)),
            Slot("Artists over time", "area", (ask(L, "plays", "month artist", limit=5),
                                               ask(L, "plays", "week artist", limit=5)), (4, 1),
                 period={"preset": "last_365"}),
        )),
        ("How you listen to them", (
            Slot("Plays and different tracks", "scatter", (ask(L, "plays unique_tracks", "artist", limit=50),)),
            Slot("Heard to the end", "table", (ask(L, "plays completion_rate skip_rate", "artist", limit=20),)),
            Slot("Featured artists", "bar", (ask(L, "plays", "featured_artist", limit=10),)),
        )),
    ),
)  # fmt: skip

AUDIO = Template(
    "audio", "Audio", "Tempo, energy and loudness of what you play, estimated from the sound.", "audio-waveform",
    (
        ("How it sounds", (
            Slot("Tempo", "bar", (ask(L, "listened_ms", "bpm"), ask(L, "listened_ms", "bpm_bucket"))),
            Slot("Energy", "bar", (ask(L, "listened_ms", "energy"), ask(L, "listened_ms", "energy_bucket"))),
            Slot("Danceability", "bar", (ask(L, "listened_ms", "danceability"),
                                         ask(L, "listened_ms", "danceability_bucket"))),
            Slot("Loudness", "bar", (ask(L, "listened_ms", "loudness"), ask(L, "listened_ms", "loudness_bucket"))),
            Slot("Moods", "bar", (ask(L, "listened_ms", "mood", limit=10),)),
            Slot("Keys", "bar", (ask(L, "listened_ms", "key", limit=12),)),
        )),
        ("Versions and quality", (
            Slot("Versions", "bar", (ask(L, "plays", "version_type", limit=12),)),
            Slot("Decades", "bar", (ask(L, "listened_ms", "decade", limit=12),)),
            Slot("Streaming quality", "bar", (ask(L, "listened_ms", "quality", limit=10),)),
        )),
    ),
)  # fmt: skip

LIBRARY = Template(
    "library_health", "Library health", "What the library holds, what is missing and how good the files are.", "library",
    (
        ("The library", (
            Slot("Tracks", "stat", (ask("library", "tracks"),), (1, 1)),
            Slot("Albums", "stat", (ask("library", "albums"),), (1, 1)),
            Slot("Artists", "stat", (ask("library", "artists"),), (1, 1)),
            Slot("Growth", "line", (ask("growth", "added", "month"), ask("growth", "tracks", "month")), (4, 1),
                 period={"preset": "last_365"}),
            Slot("Genres", "bar", (ask("library", "tracks", "genre", limit=10),)),
            Slot("Decades", "bar", (ask("library", "tracks", "decade", limit=12),)),
        )),
        ("Files and their details", (
            Slot("Formats", "donut", (ask("files", "files", "codec", limit=7, other=True),)),
            Slot("Space by format", "bar", (ask("files", "bytes", "codec", limit=10),
                                            ask("files", "size", "codec", limit=10))),
            Slot("Details that are filled in", "bar", (ask("metadata", "complete_percent", "check", limit=20),
                                                       ask("metadata", "known_percent", "field", limit=20))),
        )),
    ),
    compare=None,
)  # fmt: skip

STORAGE = Template(
    "storage_and_bandwidth", "Storage and bandwidth", "Where the files are, what was transferred and what it may cost.",
    "hard-drive",
    (
        ("Storage", (
            Slot("Stored", "stat", (ask("storage", "bytes"), ask("storage", "stored_bytes")), (1, 1)),
            Slot("By location", "bar", (ask("storage", "bytes", "location", limit=10),
                                        ask("storage", "stored_bytes", "location", limit=10))),
            Slot("By kind of file", "bar", (ask("storage", "bytes", "category", limit=10),)),
        )),
        ("Bandwidth", (
            Slot("Transferred", "line", (ask("traffic", "bytes", "day"), ask("traffic", "sent_bytes", "day")), (4, 1)),
            Slot("By location", "bar", (ask("traffic", "bytes", "location", limit=10),)),
            Slot("By kind of file", "bar", (ask("traffic", "bytes", "media_kind", limit=10),
                                            ask("traffic", "bytes", "category", limit=10))),
        )),
        ("Costs", (
            Slot("Estimated costs", "line", (ask("costs", "cost", "month"), ask("costs", "estimated", "month")), (4, 1),
                 period={"preset": "last_365"}),
        )),
    ),
)  # fmt: skip

SERVER = Template(
    "server_administration", "Server administration", "Jobs, conversions, downloads and workflows of the server.", "server",
    (
        ("Work", (
            Slot("Conversions", "line", (ask("server", "transcodes", "day"), ask("server", "count", "day"))),
            Slot("Failed tasks", "bar", (ask("server", "failed", "task", limit=10),)),
            Slot("Workflow runs", "line", (ask("flow", "runs", "day"),)),
            Slot("Workflows that fail", "bar", (ask("flow", "failed", "workflow", limit=10),)),
        )),
        ("Getting music", (
            Slot("Downloads", "line", (ask("acquisition", "completed failed", "day"),
                                       ask("acquisition", "completed", "day"))),
            Slot("By provider", "table", (ask("acquisition", "completed failed success_rate", "provider", limit=10),)),
        )),
        ("Playback", (
            Slot("Streams at once", "line", (ask("server", "streams", "day"), ask("server", "peak_streams", "day"))),
            Slot("Playback errors", "bar", (ask("server", "errors", "code", limit=10),)),
        )),
    ),
)  # fmt: skip

TEMPLATES: tuple[Template, ...] = (PERSONAL, DISCOVERY, ARTISTS, AUDIO, LIBRARY, STORAGE, SERVER)


def get(key: str) -> Template | None:
    return next((t for t in TEMPLATES if t.key == key), None)
