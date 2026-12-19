"""Sonara Insights' shared vocabulary (decisions §3, §9): what every number means, the units, widget types, events and
job kinds, with the plain words people see.

**Definitions** are what ``GET /insights/methodology`` answers and the website shows behind "How this is calculated".
A number has the same definition wherever it appears. Builders add theirs at import time, in the module that computes
the number::

    registry.define(Definition("utilization", "Library utilization", "percent", "Available recordings with …"))

**Calculation version.** :data:`CALCULATION_VERSION` is written into every answer, stored report and cache key. Raise it
when the same plays would give a different number; a definition's own ``version`` says which one changed.

The table vocabularies live in ``models/insights.py`` and are re-exported here. ``tests/unit/test_insights_foundation.py``
compares all of them.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sonara.models.insights import (
    ACHIEVEMENT_BASES,
    ACTIVE_JOB_STATUSES,
    EXPORT_FORMATS,
    EXPORT_KINDS,
    EXPORT_STATUSES,
    EXTENSION_KINDS,
    JOB_KINDS,
    JOB_ORIGINS,
    JOB_STATUSES,
    LINK_KINDS,
    LINK_MODES,
    PROFILE_VISIBILITIES,
    RECIPIENT_STATUSES,
    REPORT_SCOPES,
    RUN_STATUSES,
    SHARE_KINDS,
)

__all__ = [
    "ACHIEVEMENT_BASES",
    "ACTIVE_JOB_STATUSES",
    "BASES",
    "CALCULATION_VERSION",
    "DEFINITIONS",
    "EVENTS",
    "EXPORT_FORMATS",
    "EXPORT_KINDS",
    "EXPORT_STATUSES",
    "EXTENSION_KINDS",
    "GROUPS",
    "JOB_KINDS",
    "JOB_LABELS",
    "JOB_ORIGINS",
    "JOB_OWNERS",
    "JOB_STATUSES",
    "LINK_KINDS",
    "LINK_MODES",
    "MIN_PLAYS",
    "NOTIFICATION_KINDS",
    "PLACEHOLDERS",
    "PROFILE_VISIBILITIES",
    "REALTIME_TYPES",
    "RECIPIENT_STATUSES",
    "REPORT_SCOPES",
    "RUN_STATUSES",
    "SHARE_KINDS",
    "SIGNALS",
    "UNITS",
    "USE",
    "WARNINGS",
    "WIDGET_TYPES",
    "Definition",
    "Event",
    "Label",
    "WidgetType",
    "define",
    "definition",
    "event",
    "warning",
]

CALCULATION_VERSION = 1
MIN_PLAYS = 20  # a period with fewer plays has "Not enough data" for percentages, shares and changes
USE = "insights.use"  # dashboards, reports, exports, sharing; reading one's own numbers needs only library.stream


@dataclass(frozen=True)
class Label:
    """What people see for a code: a name and one sentence about it."""

    label: str
    description: str = ""

    def out(self, code: str) -> dict[str, str]:
        return {"id": code, "label": self.label, "description": self.description}


# --- units ----------------------------------------------------------------------------------------------------------

# how a client writes a value (``web/src/lib/insights/chart/units.ts`` knows the same keys)
UNITS: dict[str, Label] = {
    "count": Label("Number"),
    "ms": Label("Time", "Milliseconds, shown as hours and minutes."),
    "percent": Label("Percent", "0 to 100."),
    "ratio": Label("Ratio", "A number with decimals, such as plays per active day."),
    "score": Label("Score", "0 to 100."),
    "days": Label("Days"),
    "date": Label("Date"),
    "bytes": Label("Size", "Bytes, shown in KB, MB, GB."),
    "bytes_per_second": Label("Speed"),
    "money": Label("Money", "In the currency the answer names."),
    "bpm": Label("Tempo", "Beats per minute."),
    "lufs": Label("Loudness", "LUFS."),
    "hz": Label("Sample rate"),
    "kbps": Label("Bitrate"),
    "rating": Label("Rating", "1 to 5."),
    "text": Label("Text"),
}

BASES: dict[str, Label] = {
    "measured": Label("Measured", "Counted from what Sonara recorded."),
    "estimated": Label("Estimated", "Worked out from something related, such as the sound of a track."),
    "incomplete": Label("Incomplete", "Counted, but a part of what it rests on wasn't recorded."),
}


# --- definitions (decisions §3) -------------------------------------------------------------------------------------

GROUPS: dict[str, str] = {
    "listening": "Plays and listening time",
    "time": "Days, streaks and sessions",
    "taste": "Taste and discovery",
    "library": "Library",
    "server": "Server",
    "comparing": "Comparing",
}


# what a definition's sentence may hold: settings of the group ``insights`` and the person's session gap
PLACEHOLDERS = ("play_min_seconds", "play_min_percent", "complete_percent", "session_gap_min")


@dataclass(frozen=True)
class Definition:
    """One term: what it is called, its unit, one plain sentence, and what it needs to be known (``needs``; empty:
    nothing more than a recorded play). ``version`` grows when the way it is calculated changes. ``sentence`` may hold
    the server's and the person's own values, written ``{play_min_seconds}`` (:data:`PLACEHOLDERS`)."""

    key: str
    label: str
    unit: str
    sentence: str
    needs: str = ""
    group: str = "listening"
    version: int = 1

    def out(self, values: dict[str, Any]) -> dict[str, Any]:
        """For a person: ``values`` has every one of :data:`PLACEHOLDERS`."""
        return {"key": self.key, "label": self.label, "unit": self.unit, "sentence": self.sentence.format_map(values),
                "needs": self.needs, "group": self.group, "version": self.version}  # fmt: skip


DEFINITIONS: dict[str, Definition] = {}


def define(*definitions: Definition) -> None:
    """Add definitions (a key again must be the same definition: a term means one thing)."""
    for item in definitions:
        if item.unit not in UNITS:
            raise ValueError(f"unknown unit {item.unit!r}")
        if item.group not in GROUPS:
            raise ValueError(f"unknown group of definitions {item.group!r}")
        item.sentence.format_map(dict.fromkeys(PLACEHOLDERS, ""))  # KeyError: an unknown placeholder
        if DEFINITIONS.get(item.key, item) != item:
            raise ValueError(f"{item.key!r} is defined already, as something else")
        DEFINITIONS[item.key] = item


def definition(key: str) -> Definition:
    try:
        return DEFINITIONS[key]
    except KeyError:
        raise ValueError(f"unknown definition {key!r}") from None


_OUTCOME = "Plays whose end and length are known; many imported plays have neither."
_SINCE = "Only plays recorded since Sonara 1.15."
_CLOCK = "Plays with a time of day; some imports only have the day."

define(
    Definition("starts", "Starts", "count", "Every time a track began to play, however short."),
    Definition("plays", "Plays", "count",
               "Starts that were heard for at least {play_min_seconds} seconds or {play_min_percent}% of the track, "
               "whichever is less. The server's administrator can change both; a change counts for new plays only."),
    Definition("completed", "Completed plays", "count", "Plays that were heard to at least {complete_percent}% of the track.",
               _OUTCOME),
    Definition("partial", "Partly heard", "count", "Plays with a known end that weren't completed.", _OUTCOME),
    Definition("skips", "Skips", "count",
               "Tracks left before they counted as a play. A track that went on somewhere else, on another device or "
               "after a reload, is no skip.", _OUTCOME),
    Definition("known_outcome", "Known outcome", "count", "Starts whose end and length are known.", _OUTCOME),
    Definition("completion_rate", "Completion rate", "percent",
               "Completed plays as a share of the plays with a known outcome.", _OUTCOME),
    Definition("skip_rate", "Skip rate", "percent", "Skips as a share of the starts with a known outcome.", _OUTCOME),
    Definition("listened_ms", "Listening time", "ms",
               "The music actually heard, without pauses, loading and parts skipped over. A part played twice counts "
               "twice.", "Imported plays without a length count as a play but add no time."),
    Definition("wall_ms", "Time at the clock", "ms",
               "How long playing took, without pauses. It differs from listening time at other speeds.", _SINCE),
    Definition("equivalent_plays", "Equivalent plays", "ratio",
               "The distinct parts of tracks that were heard, divided by the tracks' length: hearing two halves makes "
               "one.", _SINCE),
    Definition("unique_tracks", "Different tracks", "count",
               "Recordings with at least one play. Imported plays Sonara couldn't match to the library count, and are "
               "labeled."),
    Definition("artist_plays", "Artists of a play", "count",
               "A play counts for every credited artist, so the shares of several artists can add up to more than all "
               "plays."),
    Definition("replay_rate", "Replay rate", "percent",
               "Plays that weren't the track's first in the period, as a share of all plays."),
    Definition("active_days", "Active days", "days",
               "Days with at least one play, in your time zone. A play belongs to the day it started on.", group="time"),
    Definition("average_per_active_day", "Average per active day", "ms",
               "Listening time divided by the days with at least one play.", group="time"),
    Definition("plays_per_active_day", "Plays per active day", "ratio",
               "Plays divided by the days with at least one play.", group="time"),
    Definition("hour", "Hour of the day", "count", "The hour a play started in, in your time zone.", _CLOCK,
               group="time"),
    Definition("streak", "Streak", "days",
               "Days in a row with at least one play. It goes on as long as yesterday had one.", group="time"),
    Definition("session", "Listening session", "count",
               "Plays on one device with at most {session_gap_min} minutes between the end of one and the start of the "
               "next. You can change the number of minutes in your preferences.", _CLOCK, group="time"),
    Definition("most_active_day", "Most active day", "date", "The day with the most listening time.", group="time"),
    Definition("consistency", "Consistency", "percent", "The share of weeks in the period with at least one play.",
               group="time"),
    Definition("discovery", "Discovery", "count",
               "The first known play of a track, an artist or an album, imported plays included. The page always says "
               "which of the three it counts.", group="taste"),
    Definition("new_music", "New music", "count",
               "Discoveries whose release came out within the 12 months before you first played them.",
               "A known release date.", group="taste"),
    Definition("utilization", "Library utilization", "percent",
               "Recordings you can play that were played at least once, as a share of all recordings you can play.",
               group="library"),
    Definition("change", "Change", "count",
               "The difference to the earlier period. The percentage is left out when the earlier value is 0.",
               f"At least {MIN_PLAYS} plays in both periods, or it says “Not enough data”.", group="comparing"),
    Definition("running_period", "Periods that aren't over", "days",
               "A period that isn't over is compared with the same part of the earlier one: the first 18 days of this "
               "month with the first 18 days of the last.", group="comparing"),
    Definition("rank_change", "Change of rank", "count",
               "Places gained or lost since the earlier period. Both are ranked with the names and credits your library "
               "has today.", group="comparing"),
)  # fmt: skip


# --- what an answer may warn about ----------------------------------------------------------------------------------

WARNINGS: dict[str, str] = {
    "too_little_data": "There are fewer than 20 plays in this period, so percentages say little.",
    "comparison_too_little_data": "One of the two periods has fewer than 20 plays, so there are no percentages.",
    "comparison_before_history": "The earlier period starts before your first known play.",
    "day_not_over": "Today isn't over yet.",
    "before_history": "The period starts before your first known play.",
    "before_recording": "The period starts before Sonara recorded this.",
    "summarized": "The older plays of this period were summarized, and this isn't known for them any more.",
    "comparison_before_recording": "The earlier period starts before Sonara recorded this.",
    "comparison_summarized": "The plays of the earlier period were summarized, and this isn't known for them any more.",
    "other_overlaps": "There is no “Other” here: one play can count in several rows.",
    "truncated": "There are more rows than can be shown. Choose a shorter period or a filter.",
    "entity_gone": "Something this was made with is no longer in your library.",
    "hidden": "Some entries aren't shown because of your account's library restrictions.",
    "stale": "Newer plays aren't counted yet.",
    "module_failed": "A module didn't answer, so its part is missing.",
    "not_counted": "The library hasn't been counted yet. It is once a day, and whenever somebody checks it again.",
}


def warning(code: str, **details: Any) -> dict[str, Any]:
    """``{code, message, …details}`` for a warning (ValueError for unknown codes)."""
    if code not in WARNINGS:
        raise ValueError(f"unknown Insights warning {code!r}")
    return {"code": code, "message": WARNINGS[code], **details}


# --- widgets (decisions §14.1; dashboards, reports and shares) --------------------------------------------------------


@dataclass(frozen=True)
class WidgetType:
    """How a result can be drawn. ``dimensions`` and ``metrics`` are how many it takes (fewest, most; a chart of one
    measure draws the first, or the one the widget names); ``parts``: the rows must be parts of one whole (a metric that
    can be added up, over a dimension where each thing counts once); ``time``: something runs in order along it (days,
    hours of the day; a timeline and a calendar need real dates); ``query``: whether it shows a query at all. The rest of
    the rules is in ``widgets.reasons``."""

    label: str
    dimensions: tuple[int, int] = (1, 1)
    metrics: tuple[int, int] = (1, 1)
    parts: bool = False
    time: bool = False
    query: bool = True

    def out(self, code: str) -> dict[str, Any]:
        return {"id": code, "label": self.label, "dimensions": list(self.dimensions), "metrics": list(self.metrics),
                "parts": self.parts, "time": self.time, "query": self.query}  # fmt: skip


WIDGET_TYPES: dict[str, WidgetType] = {
    "stat": WidgetType("Number", (0, 1), (1, 6)),
    "line": WidgetType("Line chart", (1, 2), (1, 6), time=True),
    "area": WidgetType("Area chart", (1, 2), (1, 6), time=True),
    "bar": WidgetType("Bar chart", (1, 2), (1, 6)),
    "stacked": WidgetType("Stacked bars", (2, 2), (1, 6), parts=True),
    "donut": WidgetType("Donut", (1, 1), (1, 6), parts=True),
    "scatter": WidgetType("Scatter plot", (1, 2), (2, 6)),
    "histogram": WidgetType("Histogram"),
    "heatmap": WidgetType("Heatmap", (2, 2)),
    "treemap": WidgetType("Treemap", (1, 2), (1, 6), parts=True),
    "radar": WidgetType("Radar", (0, 2), (1, 6)),
    "sankey": WidgetType("Flow between groups", (2, 3), (1, 6), parts=True),
    "table": WidgetType("Table", (0, 3), (1, 6)),
    "timeline": WidgetType("Timeline", (1, 2), (1, 6), time=True),
    "calendar": WidgetType("Calendar", (1, 1), (1, 1), time=True),
    "progress": WidgetType("Progress", (0, 1), (1, 6)),
    "text": WidgetType("Text", (0, 0), (0, 0), query=False),
    "module": WidgetType("From a module", (0, 0), (0, 0), query=False),
}


# --- jobs -------------------------------------------------------------------------------------------------------------

JOB_LABELS: dict[str, str] = {
    "query": "Counting a large query",
    "report": "Making a report",
    "export": "Making an export",
    "recount": "Counting plays again",
    "achievements": "Looking for achievements",
    "extension": "Asking a module",
    "snapshot": "Counting the library",
    "playlist": "Making a playlist",
    "cleanup": "Deleting what is no longer kept",
    "validate": "Checking the numbers",
}
JOB_OWNERS: dict[str, str] = {  # the module (under services/insights) that registers the handler
    "query": "query.job",
    "report": "reports",
    "export": "exports",
    "recount": "recount",
    "achievements": "achievements",
    "extension": "extensions",
    "snapshot": "library.snapshots",
    "playlist": "playlists",
    "cleanup": "retention",
    "validate": "validation",
}


# --- signals and events (decisions §9) --------------------------------------------------------------------------------

SIGNALS = (
    "updated",
    "aggregated",
    "milestone",
    "streak",
    "favorite_artist",
    "genre_discovered",
    "dashboard_updated",
    "report_started",
    "report_finished",
    "report_failed",
    "export_finished",
    "export_failed",
    "threshold",
    "completeness_dropped",
)

REALTIME_TYPES = (
    "insights.updated",  # {data_version, again_in_s}: newer numbers, at most every 5 minutes per person
    "insights.aggregation_completed",  # {months}: older months were counted (again)
    "insights.milestone_reached",  # {achievement_id, key}
    "insights.dashboard_updated",  # {dashboard_id, version, deleted}
    "insights.report_started",  # {run_id, report_id}
    "insights.report_completed",  # {run_id, report_id, warnings}
    "insights.report_failed",  # {run_id, report_id, code}
    "insights.export_completed",  # {export_id, status}
    "insights.threshold_reached",  # {source, percent, scope, scope_id}: only to who may see its numbers
    "insights.job_updated",  # {job_id, kind, status, step, waiting_for, percent}
)

T, N, D, B = "text", "number", "date", "boolean"


@dataclass(frozen=True)
class Event:
    """An ``insights.*`` hook event: its label and description in Sonara Flow, its payload keys with their Flow types,
    and whether it is about a person (``user``: their own workflows and modules they share statistics with) or the
    server (``system``). ``listening``: it says something about what they listened to, so in Flow it only reaches a personal
    workflow the person made (decisions IX9). Payloads carry ids, counts, codes and days only (``events.clean`` refuses
    anything else)."""

    name: str
    label: str
    description: str
    payload: dict[str, str]
    audience: str = "user"
    listening: bool = False


EVENTS: dict[str, Event] = {
    e.name: e
    for e in (
        Event("insights.milestone_reached", "Achievement reached",
              "You reached one of your listening achievements (only with achievements on).",
              {"key": T, "value": N, "achievement_id": T, "date": D}, listening=True),
        Event("insights.streak_reached", "Listening streak",
              "You listened on 7, 30, 100 or 365 days in a row.", {"days": N, "date": D}, listening=True),
        Event("insights.favorite_artist_changed", "Favorite artist changed",
              "Another artist is your most played one of the last 90 days.",
              {"artist_id": T, "previous_artist_id": T, "plays": N}, listening=True),
        Event("insights.genre_discovered", "New genre discovered",
              "You played music of a genre for the first time.", {"genre_id": T, "track_id": T, "date": D}, listening=True),
        Event("insights.report_ready", "Report ready", "One of your Insights reports is finished.",
              {"run_id": T, "report_id": T, "scope": T, "warnings": N}),
        Event("insights.report_failed", "Report failed", "One of your Insights reports couldn't be made.",
              {"run_id": T, "report_id": T, "scope": T, "code": T}),
        Event("insights.export_ready", "Export ready", "A file you asked Insights for is ready.",
              {"export_id": T, "kind": T, "format": T}),
        Event("insights.completeness_dropped", "Library completeness dropped",
              "The completeness score of the library fell by the points an administrator set.",
              {"check": T, "before": N, "after": N, "missing": N}, "system"),
    )
}  # fmt: skip


def event(name: str) -> Event:
    try:
        return EVENTS[name]
    except KeyError:
        raise ValueError(f"unknown Insights event {name!r}") from None


# --- notifications ------------------------------------------------------------------------------------------------------

# The category's kinds (``services/insights/notify.py``). Their texts never name music and give no numbers about
# listening: they can reach Discord and webhooks.
NOTIFICATION_KINDS: dict[str, Label] = {
    "report_ready": Label("Reports", "A report you made or get is finished."),
    "report_failed": Label("Reports that failed", "A report couldn't be made, and what to do."),
    "export_ready": Label("Exports", "A file you asked for is ready or couldn't be made."),
    "achievement": Label("Achievements", "You reached a listening achievement. Off until you turn it on."),
}
