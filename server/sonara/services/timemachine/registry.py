"""Time Machine's shared vocabulary (decisions §3, §11): the names every builder, the API and the web use.

The table vocabularies live in ``models/timemachine.py`` (migration 0089 keeps frozen copies) and are re-exported
here, so services import them from one place.
"""

from __future__ import annotations

from dataclasses import dataclass

from sonara.models.timemachine import (
    ACTIVE_JOB_STATUSES,
    CHAPTER_PRECISIONS,
    ENTRY_KINDS,
    ERA_ORIGINS,
    ERA_STATUSES,
    EXCLUSION_KINDS,
    EXCLUSION_REASONS,
    FORGOTTEN_STATES,
    JOB_KINDS,
    JOB_ORIGINS,
    JOB_STATUSES,
    MEMORY_PRECISIONS,
    MILESTONE_KINDS,
    MILESTONE_SUBJECT_KINDS,
    MIX_ORIGINS,
    MIX_REFRESH,
    MIX_STRATEGIES,
    REF_KINDS,
    REF_OWNER_KINDS,
    SHARE_SUBJECT_KINDS,
    STATE_STATUSES,
    TIME_PRECISIONS,
)

__all__ = [
    "ACTIVE_JOB_STATUSES",
    "ALGORITHM_VERSIONS",
    "BUCKET_STATES",
    "CHAPTER_PRECISIONS",
    "COVERAGE_STATES",
    "ENTRY_KINDS",
    "ERA_ORIGINS",
    "ERA_SIGNALS",
    "ERA_STATUSES",
    "EVENTS",
    "EVIDENCE_KINDS",
    "EXCLUSION_KINDS",
    "EXCLUSION_REASONS",
    "FORGOTTEN_STATES",
    "JOB_KINDS",
    "JOB_ORIGINS",
    "JOB_OWNERS",
    "JOB_STATUSES",
    "MEMORY_PRECISIONS",
    "MILESTONE_KINDS",
    "MILESTONE_PLAY_COUNTS",
    "MILESTONE_SUBJECT_KINDS",
    "MIN_PLAYS",
    "MIX_ORIGINS",
    "MIX_REFRESH",
    "MIX_STRATEGIES",
    "REALTIME_TYPES",
    "REFERENCE_REASONS",
    "REF_KINDS",
    "REF_OWNER_KINDS",
    "SHARE_SUBJECT_KINDS",
    "STATE_STATUSES",
    "STRATEGIES",
    "SUBSTITUTION_MODES",
    "TIME_PRECISIONS",
    "UNAVAILABLE_MODES",
    "WARNINGS",
    "Event",
    "event",
    "warning",
]

# --- evidence (every item says what it rests on) --------------------------------------------------------------------

EVIDENCE_KINDS: dict[str, str] = {
    "played": "Played",  # listening events
    "aggregate": "Imported totals",  # imported play counts: totals without dates, never spread over days
    "playlist": "In a playlist",  # playlist membership, historical or current
    "owned": "In your library",  # library ownership (Track.added_at or a recovery point)
    "favorite": "Favorite",  # a current favorite whose date is known (favorites.date_known)
    "rating": "Your rating today",  # the current rating: no rating history exists
    "recommended": "Suggestion",  # inferred, never a memory
}

# --- coverage -------------------------------------------------------------------------------------------------------

MIN_PLAYS = 5  # counted plays a period needs for `sufficient` coverage (Rewind's MIN_PLAYS)
COVERAGE_STATES = ("sufficient", "partial", "aggregate_only", "none", "excluded")
BUCKET_STATES = ("activity", "silent", "no_data", "paused", "excluded", "aggregate_only")

WARNINGS: dict[str, str] = {
    "starts_before_history": "This period starts before the earliest listening Sonara knows about.",
    "ends_after_history": "This period reaches past the latest listening Sonara knows about.",
    "gaps": "Some months in this period have no recorded plays from any source.",
    "unknown_durations": "Some plays don't say how long they lasted, so listening time counts only plays with a "
    "known length.",
    "day_precision": "Some plays are known only to the day, not the time.",
    "aggregate_only_tracks": "Some imported play counts are totals without dates, so they aren't in this period.",
    "imported_excluded": "Imported history is left out of Time Machine, or some of its sources are.",
    "history_paused": "Listening history was paused during part of this period.",
    "recent_history_incomplete": "Your recent listening may not all be in Sonara.",
    "estimated_features": "Moods and audio features are estimates from analysis.",
    "restricted_hidden": "Some recordings are hidden by your library restrictions.",
    "revisions_start_1_12": "No earlier versions are recorded. Sonara keeps playlist versions from 1.12.0 on.",
    "no_recovery_points": "There are no recovery points from this period.",
}


def warning(code: str) -> dict[str, str]:
    """``{code, message}`` for a warning code (ValueError for unknown codes)."""
    if code not in WARNINGS:
        raise ValueError(f"unknown Time Machine warning {code!r}")
    return {"code": code, "message": WARNINGS[code]}


# --- mixes, items, identity -----------------------------------------------------------------------------------------

STRATEGIES = MIX_STRATEGIES
SUBSTITUTION_MODES = ("exact", "equivalent", "related_approved")
UNAVAILABLE_MODES = ("reference", "skip")
# Why an item is a reference (shown, not playable). items.resolve gives the first four; Missing recordings (BR) the
# rest.
REFERENCE_REASONS: dict[str, str] = {
    "deleted": "Deleted from your library",
    "file_missing": "The file is missing",
    "storage_unavailable": "Stored where Sonara can't read it right now",
    "not_imported": "Not in your library",
    "unmatched_reference": "Known from a reference, not matched to a library recording",
    "version_missing": "Another version is in your library, not this one",
}

# --- milestones and eras --------------------------------------------------------------------------------------------

MILESTONE_PLAY_COUNTS: dict[str, int] = {
    "plays_100": 100,
    "plays_1000": 1_000,
    "plays_10000": 10_000,
    "plays_100000": 100_000,
}
ERA_SIGNALS = (
    "top_artists", "genres", "release_decades", "version_types", "release_types", "languages", "repeat_share",
    "discovery_rate", "intensity", "artist_diversity", "moods", "audio_features",
)  # fmt: skip

# --- jobs -----------------------------------------------------------------------------------------------------------

JOB_OWNERS: dict[str, str] = {  # the module of this package that registers the kind's handler (its builder)
    "aggregate": "aggregates",  # F
    "eras": "eras",  # BE
    "mix": "mixes",  # BM
    "forgotten": "forgotten",  # BR
    "milestones": "milestones",  # BR
    "missing": "missing",  # BR
    "rewind": "rewind",  # BV
    "daily": "daily",  # BA
    "delete_data": "privacy",  # BP
}
assert set(JOB_OWNERS) == set(JOB_KINDS)

# Bump an area's version when its algorithm changes what it produces: derived rows store the version that made them.
ALGORITHM_VERSIONS: dict[str, int] = {
    "aggregate": 2,  # rollups (a change rebuilds everyone's rollups); 2: completed plays, days, hours, sessions
    "coverage": 1,
    "eras": 1,
    "mixes": 1,
    "forgotten": 1,
    "milestones": 1,
    "compare": 1,
    "recommend": 1,
}

# --- events (hook events, decisions §11.1) --------------------------------------------------------------------------

T, N, B, D, L = "text", "number", "boolean", "date", "list"


@dataclass(frozen=True)
class Event:
    """A ``timemachine.*`` hook event (user scope, module permission ``statistics:read``): its trigger label and
    description in Sonara Flow, and the payload keys with their Flow types. Payloads carry ids, dates (day precision
    at most) and counts only: ``events.emit`` refuses keys not listed here and values that aren't ids, codes, day
    dates, numbers or booleans."""

    name: str
    label: str
    description: str
    payload: dict[str, str]


EVENTS: dict[str, Event] = {
    e.name: e
    for e in (
        Event("timemachine.memory_available", "Memories available today",
              "Earlier years have plays on today's date (sent at most once a day, when Time Machine automation is "
              "on).", {"date": D, "years": L, "recordings": N}),
        Event("timemachine.anniversary_reached", "Musical anniversary",
              "A milestone happened on this date in an earlier year: your very first known listen every year, every "
              "other milestone (first listens of artists and genres included) every fifth year; at most three a day.",
              {"kind": T, "subject_id": T, "milestone_id": T, "date": D, "years": N}),
        Event("timemachine.forgotten_favorite_discovered", "Forgotten favorite found",
              "A recording you played a lot is now a forgotten favorite (at most three per run; never on the "
              "first computation or after an import).",
              {"forgotten_id": T, "track_id": T, "recording_key": T, "plays": N, "last_played_on": D}),
        Event("timemachine.era_detected", "Listening eras detected",
              "Listening-era detection proposed new eras (once per analysis).",
              {"analysis_id": T, "era_ids": L, "count": N}),
        Event("timemachine.chapter_created", "Life chapter created", "You created a life chapter.",
              {"chapter_id": T, "start_day": D, "end_day": D}),
        Event("timemachine.milestone_discovered", "Listening milestone reached",
              "Plays of the last two days reached a listening milestone (at most three per run).",
              {"milestone_id": T, "kind": T, "subject_id": T, "date": D}),
        Event("timemachine.historical_mix_generated", "Historical soundtrack generated",
              "A historical soundtrack was generated.",
              {"mix_id": T, "snapshot_id": T, "strategy": T, "entries": N, "references": N, "origin": T}),
        Event("timemachine.historical_recording_missing", "Historical recordings missing",
              "Recordings you played aren't playable in your library now (one event per run, with a count).",
              {"count": N, "recording_keys": L, "track_ids": L}),
        Event("timemachine.history_import_completed", "Listening history imported",
              "A Migration job finished importing your listening history (one event per person and job).",
              {"job_id": T, "source_ids": L, "events": N, "aggregates": N, "first_day": D, "last_day": D}),
        Event("timemachine.memory_rediscovered", "Forgotten favorite played again",
              "You played a forgotten favorite again after Time Machine showed it.",
              {"forgotten_id": T, "track_id": T, "recording_key": T, "date": D}),
    )
}  # fmt: skip
assert len(EVENTS) == 10


def event(name: str) -> Event:
    try:
        return EVENTS[name]
    except KeyError:
        raise ValueError(f"unknown Time Machine event {name!r}") from None


# --- realtime (channel ``timemachine``, delivered to the owner only) ------------------------------------------------

REALTIME_TYPES = (
    "timemachine.job.updated",  # {job_id, kind, status, step, progress}
    "timemachine.job.progress",  # the same, throttled to one per job every 2 s
    "timemachine.coverage.updated",  # {data_version, status}
    "timemachine.mix.ready",  # {mix_id, snapshot_id}
    "timemachine.era.detected",  # {analysis_id, era_ids}
    "timemachine.memory.updated",  # {memory_id, action}
)
