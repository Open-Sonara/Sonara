"""Sonara Time Machine (Phase 41) foundation: history reads give the same answers from raw events and from rollups.

The same data read twice (``timemachine_helpers.both_ways``: raw only, then after a full rollup build): day totals,
months, recordings over whole and partial months, all-time totals, artists, albums and genres, with day-precision
events in a western time zone, a local evening that is the next UTC day, imported sources left out by preference,
exclusions (a track, a date range, a snapshot recording), unmatched plays (``x:`` and ``s:`` keys) and a person whose
restrictions hide a track. Then ``items.resolve``: order, duplicates, references with reasons, hidden counts.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.models import TimeMachineDay, TimeMachineExclusion, TimeMachineMonth, Track, TrackArtist, User
from sonara.services import imported_history
from sonara.services.timemachine import history, items, keys
from tests.timemachine_helpers import (
    WEST,
    Play,
    both_ways,
    make_external,
    make_source,
    make_track,
    make_user,
    rebuild_now,
    seed_events,
)

pytestmark = pytest.mark.integration

NOW = datetime(2026, 6, 15, 12, tzinfo=UTC)
FIRST, LAST = date(2025, 1, 1), date(2026, 6, 15)


def west(y: int, m: int, d: int, h: int = 12, minute: int = 0) -> datetime:
    return datetime(y, m, d, h, minute, tzinfo=ZoneInfo(WEST))


@dataclass
class World:
    user: User
    a: Track
    b: Track
    c: Track
    lost_key: str
    ext_key: str
    spotify: Any
    lastfm: Any


@pytest.fixture
def world(db: Session) -> World:
    user = make_user(db, "listener", tz=WEST)
    a = make_track(db, "Song A", artist="Alpha", album="First", duration_ms=200_000)
    b = make_track(db, "Song B", artist="Beta", album="Second", featured=["Gamma"])
    c = make_track(db, "Song C", artist="Alpha", explicit=True)
    spotify, lastfm = make_source(db, user, "Spotify"), make_source(db, user, "Last.fm", "lastfm")
    ext = make_external(db, "Far Away", ["Distant"], album="Elsewhere")
    plays = [
        *(Play(west(2025, 1, d), a, played_ms=150_000) for d in (3, 3, 9, 20)),
        Play(west(2025, 1, 31, 23, 30), a),  # 31 January locally, 1 February in UTC
        *(Play(west(2025, 2, d), b, played_ms=None, source=spotify) for d in (2, 12, 15, 27)),
        *(
            Play(date(2025, 3, 1), a, played_ms=None, source=lastfm) for _ in range(3)
        ),  # day precision: stays 1 March
        Play(west(2025, 3, 31, 23, 30), a),
        *(
            Play(west(2025, 4, d), None, external=ext, title="Far away", artist="Distant", source=spotify)
            for d in (4, 5)
        ),
        Play(west(2025, 4, 6), None, title="Lost Song", artist="Nobody", album="Gone", source=lastfm),
        Play(west(2025, 5, 7), None, title="lost  song", artist="NOBODY", source=lastfm),
        Play(west(2025, 5, 8), a, counted=False, skipped=True, played_ms=4_000),
        *(Play(west(2025, 6, d), c) for d in (1, 2, 3)),
        Play(west(2025, 6, 4), b, source="imported"),  # its source row is gone
        Play(west(2026, 5, 20), a),
        Play(west(2026, 6, 14, 22), b),
    ]
    seed_events(db, user, plays)
    return World(user, a, b, c, keys.snapshot_key("Lost Song", "Nobody"), f"x:{ext.id}", spotify, lastfm)


def _days(db: Session, sc: history.HistoryScope) -> list[tuple[Any, ...]]:
    return [(d.day, d.source_key, d.events, d.plays, d.listened_ms, d.unknown_duration, d.completed, d.skipped,
             d.day_precision, d.unmatched) for d in history.days(db, sc, FIRST, LAST)]  # fmt: skip


def _recs(db: Session, sc: history.HistoryScope, first: date = FIRST, last: date = LAST,
          **kwargs: Any) -> list[tuple[Any, ...]]:  # fmt: skip
    return [(r.key, r.plays, r.events, r.listened_ms, r.unknown_duration, r.skipped, r.first_at, r.last_at,
             sorted(r.sources)) for r in history.recordings(db, sc, first, last, **kwargs)]  # fmt: skip


def _everything(db: Session, sc: history.HistoryScope) -> dict[str, Any]:
    months = history.months(db, sc, FIRST, LAST)
    ranked = {name: getattr(history, name)(db, sc, FIRST, LAST) for name in ("artists", "albums", "genres")}
    return {
        "days": _days(db, sc),
        "months": sorted((m, t.plays, t.events, t.listened_ms) for m, t in months.items()),
        "recordings": _recs(db, sc),
        "partial": _recs(db, sc, date(2025, 1, 15), date(2025, 3, 31)),
        "first_order": _recs(db, sc, order="first"),
        "page": _recs(db, sc, limit=2, offset=1),
        "with_uncounted": _recs(db, sc, played_only=False),
        "totals": sorted(
            (k, r.plays, r.first_at, r.last_at)
            for k, r in history.recording_totals(db, sc, [r[0] for r in _recs(db, sc)]).items()
        ),
        "ranked": {
            name: (
                [(e.id, e.plays, e.listened_ms, e.recordings) for e in r.items],
                r.total,
                r.hidden,
                r.unmatched_plays,
            )
            for name, r in ranked.items()
        },
        "first_last": history.first_last(db, sc),
    }


def test_rollups_and_raw_events_agree(db: Session, world: World) -> None:
    raw, rolled = both_ways(db, world.user, _everything, now=NOW)
    assert raw == rolled
    days = {(d[0], d[1]): d for d in raw["days"]}
    lastfm = str(world.lastfm.id)
    # a day-precision play keeps its date in a western time zone; a local evening stays on its local day
    assert days[(date(2025, 3, 1), lastfm)][3] == 3 and days[(date(2025, 3, 1), lastfm)][8] == 3
    assert (date(2025, 2, 28), lastfm) not in days
    assert days[(date(2025, 1, 31), "native")][3] == 1 and days[(date(2025, 3, 31), "native")][3] == 1
    # unknown durations count as plays but add no listening time
    spotify = str(world.spotify.id)
    assert days[(date(2025, 2, 2), spotify)][4] == 0 and days[(date(2025, 2, 2), spotify)][5] == 1
    recs = {r[0]: r for r in raw["recordings"]}
    assert recs[f"t:{world.a.id}"][1] == 4 + 1 + 3 + 1 + 1  # the skipped, uncounted play isn't a play
    assert (
        recs[world.ext_key][1] == 2 and recs[world.lost_key][1] == 2
    )  # "Lost Song" and "lost  song" are one
    assert recs[f"t:{world.b.id}"][8] == sorted(["imported", "native", spotify])
    partial = {r[0]: r[1] for r in raw["partial"]}
    assert partial == {f"t:{world.a.id}": 1 + 1 + 3 + 1, f"t:{world.b.id}": 4}
    artists = {e[0]: e[1] for e in raw["ranked"]["artists"][0]}
    credited = (
        db.execute(select(TrackArtist.artist_id).where(TrackArtist.track_id == world.b.id)).scalars().all()
    )
    assert len(credited) == 2 and all(
        artists[a] == 6 for a in credited
    )  # primary and featured artists both count
    assert raw["ranked"]["artists"][3] == 4  # unmatched plays aren't attributed by name
    assert raw["first_last"] == (date(2025, 1, 3), date(2026, 6, 14))


def test_reads_mix_rollups_and_raw_months(db: Session, world: World) -> None:
    rebuild_now(db, world.user, now=NOW)
    sc = history.scope(db, world.user, ensure=False, now=NOW)
    assert sc.complete_through == date(2026, 5, 1)  # the watermark: local today minus 32 days
    assert sc.month_rollup(date(2025, 3, 1)) and not sc.month_rollup(date(2026, 5, 1))
    everything = _everything(db, sc)
    # aggregated months really are read from the rollups (a changed rollup row changes the answer)
    db.execute(update(TimeMachineDay).where(TimeMachineDay.user_id == world.user.id,
                                            TimeMachineDay.day == date(2025, 1, 3)).values(plays=40))  # fmt: skip
    db.execute(update(TimeMachineMonth).where(TimeMachineMonth.user_id == world.user.id,
                                              TimeMachineMonth.month == date(2025, 1, 1)).values(plays=40))  # fmt: skip
    assert _days(db, sc)[0][3] == 40 and _recs(db, sc, date(2025, 1, 1), date(2025, 1, 31))[0][1] == 40
    db.rollback()
    # a dirty month is read raw (and still agrees)
    from sonara.services.timemachine import aggregates

    seed_events(db, world.user, [Play(west(2025, 3, 10), world.b)])
    aggregates.invalidate_at(db, world.user.id, [west(2025, 3, 10)])
    db.commit()
    sc = history.scope(db, world.user, ensure=False, now=NOW)
    assert date(2025, 3, 1) in sc.dirty and not sc.day_rollup(date(2025, 3, 1))
    after = _everything(db, sc)
    assert after != everything
    assert {r[0]: r[1] for r in after["recordings"]}[f"t:{world.b.id}"] == 7
    rebuild_now(db, world.user, now=NOW)
    assert _everything(db, history.scope(db, world.user, ensure=False, now=NOW)) == after


def test_imported_sources_left_out_by_preference(db: Session, world: World) -> None:
    imported_history.save(db, world.user, {"timemachine": False})
    db.commit()
    raw, rolled = both_ways(db, world.user, _everything, now=NOW)
    assert raw == rolled
    assert {d[1] for d in raw["days"]} == {"native"}
    imported_history.save(
        db, world.user, {"timemachine": True, "excluded_source_ids": [str(world.lastfm.id)]}
    )
    db.commit()
    raw, rolled = both_ways(db, world.user, _everything, now=NOW)
    assert raw == rolled
    assert str(world.lastfm.id) not in {d[1] for d in raw["days"]} and world.lost_key not in {
        r[0] for r in raw["recordings"]}  # fmt: skip
    # statistics don't change Time Machine's scope
    imported_history.save(db, world.user, {"excluded_source_ids": [], "statistics": False})
    db.commit()
    sc = history.scope(db, world.user, ensure=False, now=NOW)
    assert sc.sources.everything


def test_exclusions_apply_to_raw_and_rollups(db: Session, world: World) -> None:
    for row in (TimeMachineExclusion(user_id=world.user.id, kind="track", ref_id=world.c.id),
                TimeMachineExclusion(user_id=world.user.id, kind="range", range_start=date(2025, 2, 10),
                                     range_end=date(2025, 2, 20)),
                TimeMachineExclusion(user_id=world.user.id, kind="recording", ref_key=world.lost_key)):  # fmt: skip
        db.add(row)
    db.commit()
    raw, rolled = both_ways(db, world.user, _everything, now=NOW)
    assert raw == rolled
    recs = {r[0]: r for r in raw["recordings"]}
    assert f"t:{world.c.id}" not in recs and world.lost_key not in recs
    assert recs[f"t:{world.b.id}"][1] == 4 - 2 + 1 + 1  # 12 and 15 February are excluded
    assert not [d for d in raw["days"] if date(2025, 2, 10) <= d[0] <= date(2025, 2, 20)]
    assert not [d for d in raw["days"] if d[0] == date(2025, 6, 1)]  # only the excluded track was played then


def test_restricted_person_keeps_totals_and_loses_names(db: Session, world: World) -> None:
    hidden = make_user(db, "careful", tz=WEST, hide_explicit=True)
    seed_events(
        db, hidden, [Play(west(2025, 6, d), world.c) for d in (1, 2)] + [Play(west(2025, 6, 3), world.a)]
    )
    raw, rolled = both_ways(db, hidden, _everything, now=NOW)
    assert raw == rolled
    assert {r[0]: r[1] for r in raw["recordings"]}[f"t:{world.c.id}"] == 2  # their own plays still count
    artists, _total, hidden_count, _ = raw["ranked"]["artists"]
    assert hidden_count == 1 and [a[1] for a in artists] == [
        1
    ]  # Song C's artist is only named through Song A
    resolved = items.resolve(db, hidden, [items.Row(f"t:{world.c.id}"), items.Row(f"t:{world.a.id}")])
    assert resolved.hidden == 1 and [i.key for i in resolved.items] == [f"t:{world.a.id}"]
    assert resolved.warnings and resolved.warnings[0]["code"] == "restricted_hidden"


def test_items_keep_order_duplicates_and_say_why_a_recording_cant_play(db: Session, world: World) -> None:
    gone = make_track(db, "Removed", artist="Old")
    gone_id = gone.id
    missing = make_track(db, "Missing file", artist="Old")
    missing.available = False
    gone.deleted_at = NOW - timedelta(days=1)
    db.commit()
    rows = [items.Row(f"t:{world.a.id}"), items.Row(world.ext_key), items.Row(f"t:{world.a.id}"),
            items.Row(world.lost_key, title="Lost Song", artist="Nobody"), items.Row(f"t:{gone_id}"),
            items.Row(f"t:{missing.id}"), items.Row(f"t:{uuid.uuid4()}", title="Was here")]  # fmt: skip
    resolved = items.resolve(db, world.user, rows)
    out = [i.out() for i in resolved.items]
    assert [o["key"] for o in out] == [r.key for r in rows]  # order and duplicates kept
    assert [o["position"] for o in out] == list(range(len(rows)))
    assert out[0]["playable"] and out[0]["track"]["id"] == str(world.a.id) and out[2]["playable"]
    reasons = [o["reference"]["reason"] if o["reference"] else None for o in out]
    assert reasons == [None, "not_imported", None, "not_imported", "deleted", "file_missing", "deleted"]
    assert out[1]["reference"]["title"] == "Far Away" and out[1]["reference"]["external_recording_id"]
    assert out[3]["reference"]["title"] == "Lost Song" and out[6]["reference"]["title"] == "Was here"
    assert out[1]["kind"] == "reference" and not out[1]["playable"]
    assert resolved.references == 5
    skipped = items.resolve(db, world.user, rows, unavailable="skip")
    assert [i.key for i in skipped.items] == [f"t:{world.a.id}", f"t:{world.a.id}"] and skipped.skipped == 5
    substituted = items.resolve(db, world.user, [items.Row(
        f"t:{gone_id}", substitution=items.Substitution("related_approved", world.a.id, "Approved version"))])  # fmt: skip
    [item] = substituted.items
    assert item.playable and item.substitution == {"mode": "related_approved", "track_id": str(world.a.id),
                                                   "reason": "Approved version"}  # fmt: skip


def test_events_stream_in_order_with_provenance(db: Session, world: World) -> None:
    sc = history.scope(db, world.user, ensure=False, now=NOW)
    start = west(2025, 3, 1, 0).astimezone(UTC)
    found = list(history.events(db, sc, start - timedelta(hours=12), west(2025, 4, 30, 23).astimezone(UTC)))
    assert [e.started_at for e in found] == sorted(e.started_at for e in found)
    day_plays = [e for e in found if e.time_precision == "day"]
    assert len(day_plays) == 3 and {e.local_day for e in day_plays} == {date(2025, 3, 1)}
    assert all(not e.duration_known for e in day_plays) and {e.source_key for e in day_plays} == {
        str(world.lastfm.id)}  # fmt: skip
    march = list(history.day_events(db, sc, date(2025, 3, 31), date(2025, 3, 31)))
    assert [e.key for e in march] == [f"t:{world.a.id}"]
    assert {e.key for e in history.day_events(db, sc, date(2025, 4, 4), date(2025, 4, 6))} == {
        world.ext_key, world.lost_key}  # fmt: skip


def test_aggregate_only_totals_are_kept_apart(db: Session, world: World) -> None:
    from tests.timemachine_helpers import seed_aggregate

    seed_aggregate(db, world.user, world.spotify, plays=150, track=world.a, first_played=west(2019, 1, 1),
                   last_played=west(2020, 1, 1))  # fmt: skip
    sc = history.scope(db, world.user, ensure=False, now=NOW)
    totals = history.aggregates_only(db, sc)
    assert (
        totals.plays == 150
        and totals.recordings == 1
        and totals.sources[0]["source_key"] == str(world.spotify.id)
    )
    assert not history.days(db, sc, date(2019, 1, 1), date(2020, 12, 31))  # never spread over days
    imported_history.save(db, world.user, {"timemachine": False})
    db.commit()
    assert history.aggregates_only(db, history.scope(db, world.user, ensure=False, now=NOW)).plays == 0


def test_first_known_listens_and_discoveries(db: Session, world: World) -> None:
    from sonara.services.timemachine import periods, stats

    a, b, c = (f"t:{t.id}" for t in (world.a, world.b, world.c))
    every = [a, b, c, world.ext_key, world.lost_key]

    def read(db: Session, sc: history.HistoryScope) -> dict[str, Any]:
        specs = ("month:2025-03", "month:2025-04", "month:2025-06", "year:2025", "year:2026")
        return {
            "before": sorted(history.played_before(db, sc, every, date(2025, 4, 6))),
            "none_before": history.played_before(db, sc, every, date(2025, 1, 3)),
            "discoveries": [stats.period_statistics(db, world.user, sc, periods.parse(spec, today=sc.today))[
                "discoveries"] for spec in specs],
        }  # fmt: skip

    raw, rolled = both_ways(db, world.user, read, now=NOW)
    assert raw == rolled
    # by local day: "Far away" was played on 4 April, "Lost Song" only on 6 April and later
    assert raw["before"] == sorted([a, b, world.ext_key]) and raw["none_before"] == set()
    # March: only Song A (known since January); April: the two unmatched recordings; June: Song C (Song B came back
    # from a removed source); 2025: everything; 2026: nothing new
    assert raw["discoveries"] == [0, 2, 1, 5, 0]


def test_first_and_last_known_listen_follow_local_days(db: Session) -> None:
    # A day-precision play keeps its UTC date (2 March) though it is stored before a native play that was, in Los
    # Angeles, on the evening of 1 March: the first known listen is 1 March and the last 2 March.
    user = make_user(db, "edges", tz=WEST)
    song = make_track(db, "Edge", artist="Edge Artist")
    lastfm = make_source(db, user, "Last.fm", "lastfm")
    seed_events(db, user, [Play(date(2025, 3, 2), song, source=lastfm),
                           Play(datetime(2025, 3, 2, 5, tzinfo=UTC), song)])  # fmt: skip
    raw, rolled = both_ways(db, user, history.first_last, now=NOW)
    assert raw == rolled == (date(2025, 3, 1), date(2025, 3, 2))
