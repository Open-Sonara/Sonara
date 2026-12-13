"""Sonara Time Machine (Phase 41) rediscovery pieces that need no database: the peak window, scores, registrations
(jobs, follow-ups, the overview block, timeline markers, the share subject) and the missing-recording reasons."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime

from sonara.models.timemachine_rediscovery import MISSING_REASONS
from sonara.services.timemachine import forgotten, history, jobs, registry, shares


def _ordinal(y: int, m: int) -> int:
    return y * 12 + m - 1


def test_the_peak_is_the_best_twelve_month_window() -> None:
    months = {_ordinal(2015, 1): 5, _ordinal(2016, 3): 10, _ordinal(2016, 9): 10, _ordinal(2017, 4): 10,
              _ordinal(2019, 1): 1}  # fmt: skip
    start, end, plays = forgotten._peak(months)
    assert (start, end, plays) == (
        _ordinal(2016, 3),
        _ordinal(2016, 9),
        20,
    )  # 2017-04 is 13 months after 2016-03
    assert forgotten._peak({_ordinal(2020, 6): 3}) == (_ordinal(2020, 6), _ordinal(2020, 6), 3)


def test_scores_decay_with_age_and_take_boosts() -> None:
    today = date(2026, 12, 13)

    def candidate(year: int) -> forgotten._Candidate:
        acc = forgotten._Acc(f"t:{uuid.uuid4()}", uuid.uuid4(), None, plays=40, listened_ms=40 * 100_000,
                             months={_ordinal(year, 1): 40})  # fmt: skip
        return forgotten._Candidate(acc, 40, forgotten._peak(acc.months), date(year, 1, 31), 0)

    recent, older = candidate(2020), candidate(2010)
    boost = forgotten._Boost(duration_ms=200_000)
    forgotten._score(recent, (1.0, uuid.uuid4()), boost, today)
    forgotten._score(older, (1.0, uuid.uuid4()), boost, today)
    assert recent.score > older.score > 0
    assert recent.evidence["listened_weight"] == 0.5  # half of each play heard
    loved = candidate(2020)
    forgotten._score(loved, (1.0, uuid.uuid4()), forgotten._Boost(favorite_since=date(2020, 1, 1), rating=5,
                                                                   playlists=1, duration_ms=200_000), today)  # fmt: skip
    assert loved.evidence["kinds"] == ["played", "favorite", "rating", "playlist"]
    assert round(loved.score / recent.score, 4) == round(1.25 * 1.2 * 1.05, 4)
    unknown = candidate(2020)
    forgotten._score(unknown, None, None, today)  # not in the library: neutral affinity, no weight
    assert unknown.evidence["affinity"] is None and unknown.evidence["listened_weight"] == 1.0


def test_registrations() -> None:
    from sonara.services.timemachine import aggregates, overview, stats

    for kind in ("forgotten", "milestones", "missing"):
        assert jobs.handler_for(kind) is not None, kind
        assert kind in aggregates.after_rebuild.entries, kind
    assert "rediscovered" in overview._blocks and "milestones" in stats._markers
    assert "artist_journey" in shares.registered()
    assert set(MISSING_REASONS) == set(registry.REFERENCE_REASONS)


def test_day_precision_instants_keep_their_date() -> None:
    midnight = datetime(2020, 2, 1, tzinfo=UTC)
    assert history.local_day(midnight, "day", "America/Los_Angeles") == date(2020, 2, 1)
    assert history.local_day(midnight, None, "America/Los_Angeles") == date(2020, 1, 31)
