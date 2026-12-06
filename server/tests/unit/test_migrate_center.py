"""Sonara Migration (Phase 38), the Migration center without a database: the speed measurement and the estimated time
left (shown only with enough measurements, never made up when the work left or a transfer isn't known), and the
wizard's step labels and bulk actions."""

from __future__ import annotations

import pytest

from sonara.services.migrate import overview, plans, reviews, wizard
from sonara.services.migrate.overview import Measurement, Sample
from sonara.services.migrate.views import REVIEW_ACTIONS

NOW = 1_000_000.0


def _steady(count: int, *, every: float = 10.0, per_step: int = 50, bytes_per_step: int = 0) -> list[Sample]:
    return [Sample(NOW - (count - 1 - i) * every, i * per_step, i * bytes_per_step) for i in range(count)]


def test_no_speed_until_there_are_enough_samples() -> None:
    assert overview.measure([], now=NOW).records_per_s is None
    four = _steady(overview.MIN_SAMPLES - 1)
    assert overview.measure(four, now=NOW) == Measurement(None, None, overview.MIN_SAMPLES - 1, 0.0)
    # enough samples, but over too short a time
    quick = _steady(overview.MIN_SAMPLES, every=1.0)
    assert overview.measure(quick, now=NOW).records_per_s is None
    # enough samples over enough time, but the work didn't advance often enough (stalled)
    stalled = [Sample(NOW - 60 + i * 10, 100 if i < 5 else 110, 0) for i in range(7)]
    assert overview.measure(stalled, now=NOW).records_per_s is None


def test_speed_over_the_recent_window_only() -> None:
    steady = _steady(7)  # 50 records every 10 s
    measured = overview.measure(steady, now=NOW)
    assert measured.samples == 7 and measured.span_s == 60.0
    assert measured.records_per_s == pytest.approx(5.0) and measured.bytes_per_s is None
    # samples older than the window don't count
    old = [Sample(NOW - overview.WINDOW_S - 100 - i, 0, 0) for i in range(10)]
    assert overview.measure([*old, *steady], now=NOW).samples == 7
    # the order samples were kept in doesn't matter
    assert overview.measure(list(reversed(steady)), now=NOW).records_per_s == pytest.approx(5.0)


def test_eta_only_when_the_work_left_and_the_speed_are_known() -> None:
    speed = overview.measure(_steady(7, bytes_per_step=1_000_000), now=NOW)
    assert speed.bytes_per_s == pytest.approx(100_000.0)
    assert overview.eta_seconds(speed, remaining_records=500, remaining_bytes=None) == 100
    assert overview.eta_seconds(speed, remaining_records=500, remaining_bytes=1_000_000) == 110
    assert overview.eta_seconds(speed, remaining_records=0, remaining_bytes=0) == 0
    assert overview.eta_seconds(speed, remaining_records=None, remaining_bytes=None) is None
    unmeasured = Measurement(None, None, 3, 10.0)
    assert overview.eta_seconds(unmeasured, remaining_records=500, remaining_bytes=None) is None
    # a transfer is ahead but no bytes moved yet: no estimate rather than a wrong one
    records_only = overview.measure(_steady(7), now=NOW)
    assert overview.eta_seconds(records_only, remaining_records=500, remaining_bytes=5_000) is None
    assert overview.eta_seconds(records_only, remaining_records=500, remaining_bytes=0) == 100


def test_wizard_steps_and_bulk_actions_are_consistent() -> None:
    assert wizard.STEPS == plans.WIZARD_STEPS and len(wizard.STEPS) == 14
    assert set(wizard.LABELS) == set(wizard.STEPS)
    assert set(reviews.BULK_ACTIONS) <= set(REVIEW_ACTIONS)
    # actions that need a choice per item are never offered in bulk
    assert not {"choose", "search", "correct_mapping"} & set(reviews.BULK_ACTIONS)
