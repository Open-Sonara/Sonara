"""What one listening event counts as (Phase 43, decisions §3): the one place that says what a play, a skip, a completed
play and a known outcome are. The rollups, the raw reads and everything built on them use these expressions, so the same
history gives the same numbers everywhere.

* **Start**: every event. **Play**: a ``counted`` event, unless it went on on another device (or after a reload:
  ``continued_by``) and that continuation is a play itself; the two are one play. **Completed**: a play heard to at least
  90 % (decided when it was recorded).
* **Skip**: ``skipped`` and not counted (a source may say "skipped" of a play that counts: it's a partial play then),
  unless the event went on elsewhere: it isn't over then.
* **Known outcome**: how it ended is known: it was completed or skipped, or both its end and the track's length are known.
  A play that went on elsewhere has no outcome of its own. Completion rate = completed / ``known_plays``; skip rate =
  skipped / ``known_outcome``.
* **Listening time**: ``played_ms`` of every event, those that went on elsewhere included. ``wall_ms`` is time at the
  clock, of the ``wall_events`` events that recorded it. ``covered_ms``: distinct parts of the track heard, of the
  ``covered_events`` events that recorded them (each part of a play that went on elsewhere counts what it added: what it
  repeats of the part before, because it went on from a little further back, is left out);
  ``equivalent_milli``: each one's share of its track added up, in thousandths, so 1,000 is one full play.
  ``unknown_plays`` are plays whose source gave no listening time, ``estimate_ms`` the lengths of their tracks: an
  estimate, only ever shown beside the listening time and labelled as one.
* **Hour**: the local hour it started, ``-1`` when only the day is known.
* **Client**: ``d:<device id>``, else ``l:<device label>`` (the Subsonic app's name, or a device that was removed), else
  ``c:<client>``, else ``""``. Quality: ``lossless``, ``lossy``, ``transcoded``; network: ``local``, ``remote``; ``""``
  when it wasn't recorded.

The SQL names the event row ``le``; :data:`EVENT_SQL` turns it into columns with plain names (``e``), which
:data:`COUNTS_SQL` adds up.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import ColumnElement, and_, exists, or_
from sqlalchemy.orm import aliased

from sonara.models import ListeningEvent
from sonara.services.timemachine import keys

__all__ = [
    "CLIENT_SQL",
    "COMPLETED_SQL",
    "COUNTS_SQL",
    "COUNT_NAMES",
    "DIMENSIONS",
    "EVENT_SQL",
    "HOUR_SQL",
    "KNOWN_SQL",
    "LOCAL_DAY_SQL",
    "NETWORK_SQL",
    "NO_HOUR",
    "PLAY_SQL",
    "QUALITY_SQL",
    "SKIP_SQL",
    "counts_sql",
    "is_completed",
    "is_play",
    "is_skip",
]

NO_HOUR = -1

# The local day of ``listening_events`` row ``le`` (bind ``:tz``); day-precision events keep their stored date.
LOCAL_DAY_SQL = ("(CASE WHEN le.time_precision = 'day' THEN (le.started_at AT TIME ZONE 'UTC')::date "
                 "ELSE (le.started_at AT TIME ZONE :tz)::date END)")  # fmt: skip
HOUR_SQL = ("(CASE WHEN le.time_precision = 'day' THEN -1 "
            "ELSE extract(hour FROM le.started_at AT TIME ZONE :tz)::int END)")  # fmt: skip

# The event went on elsewhere and the part that went on is a play (the two count once).
_CONTINUED = (
    "(le.continued_by IS NOT NULL AND EXISTS (SELECT 1 FROM listening_events nx WHERE nx.user_id = le.user_id "
    "AND nx.client_event_id = le.continued_by AND nx.id <> le.id AND nx.counted))"
)
PLAY_SQL = f"(le.counted AND NOT {_CONTINUED})"
COMPLETED_SQL = f"(le.completed AND le.counted AND NOT {_CONTINUED})"
SKIP_SQL = "(le.skipped AND NOT le.counted AND le.continued_by IS NULL)"
_OUTCOME = (
    "(le.continued_by IS NULL AND (le.skipped OR (le.ended_at IS NOT NULL AND le.duration_ms > 0 "
    "AND le.duration_source IS DISTINCT FROM 'unknown')))"
)
KNOWN_SQL = f"({_OUTCOME} OR {COMPLETED_SQL})"
_COVERED = "(le.covered_ms IS NOT NULL AND le.duration_ms > 0)"
# ``detail.before`` says where the part before this one ended (``services/play_reports.py``)
_REPEATED = (
    "(CASE WHEN jsonb_typeof(le.detail->'before'->'end_position_ms') = 'number' "
    "THEN coalesce(greatest((le.detail->'before'->>'end_position_ms')::numeric - le.start_position_ms, 0), 0) "
    "ELSE 0 END)"
)
_HEARD = f"greatest(least(le.covered_ms, le.duration_ms) - {_REPEATED}, 0)"

CLIENT_SQL = (
    "(CASE WHEN le.device_id IS NOT NULL THEN 'd:' || le.device_id::text "
    "WHEN le.device_label <> '' THEN 'l:' || le.device_label "
    "WHEN le.client <> '' THEN 'c:' || le.client ELSE '' END)"
)
QUALITY_SQL = (
    "(CASE WHEN le.delivered->>'transcoded' = 'true' THEN 'transcoded' WHEN le.delivered->>'lossless' = 'true' "
    "THEN 'lossless' WHEN le.delivered->>'lossless' = 'false' THEN 'lossy' ELSE '' END)"
)
NETWORK_SQL = (
    "(CASE WHEN le.delivered->>'network' IN ('local', 'remote') THEN le.delivered->>'network' ELSE '' END)"
)

# What a play says about itself: the columns of ``listening_hours`` beside day, hour and source.
DIMENSIONS = ("client_key", "context_type", "source_kind", "quality", "network")

EVENT_SQL = f"""le.id AS id, le.started_at AS started_at, le.track_id AS track_id,
  CASE WHEN le.track_id IS NULL THEN le.external_recording_id END AS ext_id,
  CASE WHEN le.track_id IS NULL THEN le.title_snapshot END AS title_s,
  CASE WHEN le.track_id IS NULL THEN le.artist_snapshot END AS artist_s,
  CASE WHEN le.track_id IS NULL THEN le.album_snapshot END AS album_s,
  {keys.SOURCE_KEY_SQL} AS source_key, {LOCAL_DAY_SQL} AS day, {HOUR_SQL} AS hour, {CLIENT_SQL} AS client_key,
  coalesce(le.context_type, '') AS context_type, coalesce(le.source_kind, '') AS source_kind,
  {QUALITY_SQL} AS quality, {NETWORK_SQL} AS network, le.time_precision AS precision, le.played_ms AS played_ms,
  coalesce(le.duration_source = 'unknown', false) AS unknown, coalesce(le.duration_ms, 0) AS length_ms,
  {PLAY_SQL} AS play, {COMPLETED_SQL} AS done,
  {SKIP_SQL} AS skip, {KNOWN_SQL} AS known, le.wall_ms AS wall_ms,
  CASE WHEN {_COVERED} THEN {_HEARD} END AS covered_ms,
  CASE WHEN {_COVERED} THEN round(1000.0 * {_HEARD} / le.duration_ms) END AS milli"""

# The counters of one group of events ``e`` (:data:`EVENT_SQL`), in the order of :data:`COUNT_NAMES`.
_COUNTERS: dict[str, str] = {
    "events": "count(*)",
    "plays": "count(*) FILTER (WHERE e.play)",
    "listened_ms": "coalesce(sum(e.played_ms), 0)",
    "unknown_duration": "count(*) FILTER (WHERE e.unknown)",
    "completed": "count(*) FILTER (WHERE e.done)",
    "skipped": "count(*) FILTER (WHERE e.skip)",
    "day_precision": "count(*) FILTER (WHERE e.precision = 'day')",
    "minute_precision": "count(*) FILTER (WHERE e.precision = 'minute')",
    "unmatched": "count(*) FILTER (WHERE e.track_id IS NULL)",
    "known_outcome": "count(*) FILTER (WHERE e.known)",
    "known_plays": "count(*) FILTER (WHERE e.known AND e.play)",
    "wall_ms": "coalesce(sum(e.wall_ms), 0)",
    "wall_events": "count(e.wall_ms)",
    "covered_ms": "coalesce(sum(e.covered_ms), 0)",
    "covered_events": "count(e.covered_ms)",
    "equivalent_milli": "coalesce(sum(e.milli), 0)",
    "unknown_plays": "count(*) FILTER (WHERE e.unknown AND e.play)",
    "estimate_ms": "coalesce(sum(e.length_ms) FILTER (WHERE e.unknown AND e.play), 0)",
}
COUNT_NAMES = tuple(_COUNTERS)
COUNTS_SQL = ", ".join(f"{sql} AS {name}" for name, sql in _COUNTERS.items())


def counts_sql(names: tuple[str, ...]) -> str:
    """The counters ``names`` of :data:`COUNT_NAMES`, in that order (for tables that hold only some)."""
    return ", ".join(f"{_COUNTERS[name]} AS {name}" for name in names)


def _continued(e: Any) -> ColumnElement[bool]:
    after = aliased(ListeningEvent)
    return and_(e.continued_by.is_not(None),
                exists().where(after.user_id == e.user_id, after.client_event_id == e.continued_by, after.id != e.id,
                               after.counted.is_(True)).correlate(e))  # fmt: skip


def is_play(e: Any = ListeningEvent) -> ColumnElement[bool]:
    """:data:`PLAY_SQL` for queries written with the model (``e``: ``ListeningEvent`` or an alias of it)."""
    return and_(e.counted.is_(True), or_(e.continued_by.is_(None), ~_continued(e)))


def is_completed(e: Any = ListeningEvent) -> ColumnElement[bool]:
    return and_(e.completed.is_(True), is_play(e))


def is_skip(e: Any = ListeningEvent) -> ColumnElement[bool]:
    return and_(e.skipped.is_(True), e.counted.is_(False), e.continued_by.is_(None))
