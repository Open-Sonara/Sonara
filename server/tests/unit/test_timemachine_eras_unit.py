"""Sonara Time Machine listening eras, comparisons and nostalgia recommendations (Phase 41, BE): the pure parts.
Jensen-Shannon distances, calendar windows, segmentation (a clear shift starts a new era, a gap ends one, a single
odd window stays in its era), titles from measured features only (never moods, never the person's life), trends
labeled inferred, release-date bounds of suggestions and comparison validation."""

from __future__ import annotations

import re
import uuid
from datetime import UTC, date, datetime

import pytest

from sonara.core.errors import ValidationFailed
from sonara.services.discovery.library_index import TrackInfo
from sonara.services.timemachine import analytics, compare, era_analysis, recommend
from sonara.services.timemachine.analytics import Distribution, PeriodProfile
from sonara.services.timemachine.era_analysis import Params, Window
from sonara.services.timemachine.history import RecordingRow


def profile(first: date, last: date, *, genres: dict[str, int], artists: dict[str, int] | None = None,
            labels: dict[str, str] | None = None, moods: dict[str, int] | None = None) -> PeriodProfile:  # fmt: skip
    plays = sum(genres.values()) or sum((artists or {}).values())
    prof = PeriodProfile(first=first, last=last, days=90, covered_days=90, plays=plays, active_days=30,
                         library_plays=plays, discoveries=0)  # fmt: skip
    for name, counts in (("genres", genres), ("artists", artists or {}), ("moods", moods or {})):
        dist = Distribution(name, counts=dict(counts), plays=plays, known=plays if counts else 0)
        dist.labels = {k: (labels or {}).get(k, k) for k in counts}
        prof.distributions[name] = dist
    prof.rows = {"t:x": RecordingRow("t:x", None, None, plays=plays)}
    return prof


def window(start: date, end: date, prof: PeriodProfile | None, *, qualifies: bool = True) -> Window:
    return Window(start, end, start, end, plays=prof.plays if prof else 0, state="sufficient" if qualifies else
                  "partial", qualifies=qualifies, profile=prof)  # fmt: skip


def quarters(year: int) -> list[tuple[date, date]]:
    return era_analysis.windows_between(date(year, 1, 1), date(year, 12, 31), 3)


ROCK = {"rock": 40}
SYNTH = {"synthwave": 40}


def test_jensen_shannon_is_zero_for_the_same_and_one_for_nothing_in_common() -> None:
    assert analytics.jensen_shannon({"a": 2, "b": 2}, {"a": 5, "b": 5}) == pytest.approx(0.0)
    assert analytics.jensen_shannon({"a": 1}, {"b": 3}) == pytest.approx(1.0)
    half = analytics.jensen_shannon({"a": 1, "b": 1}, {"a": 1})
    assert 0 < half < 1 and half == pytest.approx(analytics.jensen_shannon({"a": 1}, {"a": 1, "b": 1}))
    assert analytics.jensen_shannon({}, {}) == 0.0 and analytics.jensen_shannon({"a": 1}, {}) == 1.0


def test_windows_are_calendar_aligned() -> None:
    assert era_analysis.windows_between(date(2022, 2, 15), date(2022, 8, 1), 3) == [
        (date(2022, 1, 1), date(2022, 3, 31)), (date(2022, 4, 1), date(2022, 6, 30)),
        (date(2022, 7, 1), date(2022, 9, 30))]  # fmt: skip
    assert era_analysis.windows_between(date(2021, 11, 3), date(2022, 2, 1), 6) == [
        (date(2021, 7, 1), date(2021, 12, 31)), (date(2022, 1, 1), date(2022, 6, 30))]  # fmt: skip
    assert era_analysis.windows_between(date(2020, 5, 1), date(2021, 1, 1), 12) == [
        (date(2020, 1, 1), date(2020, 12, 31)), (date(2021, 1, 1), date(2021, 12, 31))]  # fmt: skip


def test_a_clear_shift_starts_a_new_era() -> None:
    spans = quarters(2022) + quarters(2023)
    windows = [window(a, b, profile(a, b, genres=ROCK if i < 4 else SYNTH)) for i, (a, b) in enumerate(spans)]
    segments = era_analysis.segment(windows, Params())
    assert [(s.start, s.end, len(s.windows)) for s in segments] == [
        (date(2022, 1, 1), date(2022, 12, 31), 4), (date(2023, 1, 1), date(2023, 12, 31), 4)]  # fmt: skip
    assert segments[0].change is None
    assert segments[1].change is not None and segments[1].change.score >= era_analysis.THRESHOLD
    assert windows[4].change is not None and {s.signal for s in windows[4].change.signals} >= {"genres"}


def test_a_gap_ends_an_era_and_a_single_odd_window_stays_in_it() -> None:
    spans = quarters(2022) + quarters(2023)
    windows = [window(a, b, profile(a, b, genres=ROCK)) for a, b in spans]
    windows[3] = window(*spans[3], None, qualifies=False)  # nothing played: no era across it
    segments = era_analysis.segment(windows, Params())
    assert [(s.start, s.end) for s in segments] == [(date(2022, 1, 1), date(2022, 9, 30)),
                                                    (date(2023, 1, 1), date(2023, 12, 31))]  # fmt: skip
    assert all(s.change is None for s in segments)  # after a gap an era opens without a change score

    windows = [
        window(a, b, profile(a, b, genres=SYNTH if i == 2 else ROCK)) for i, (a, b) in enumerate(spans)
    ]
    segments = era_analysis.segment(windows, Params())
    assert len(segments) == 1 and windows[2].departure and not windows[3].departure


def test_eras_need_two_windows() -> None:
    spans = quarters(2022)
    windows = [window(a, b, profile(a, b, genres=ROCK if i < 3 else SYNTH)) for i, (a, b) in enumerate(spans)]
    analysis = era_analysis.Analysis(Params(), windows, era_analysis.segment(windows, Params()))
    assert [len(s.windows) for s in analysis.segments] == [3, 1]
    assert [len(s.windows) for s in analysis.eras()] == [3]


def test_titles_come_from_measured_features_only() -> None:
    a, b = date(2022, 1, 1), date(2023, 12, 31)
    prof = profile(a, b, genres={"g1": 30, "g2": 10}, labels={"g1": "Synthwave"})
    title, basis = era_analysis.title_for(prof, a, b)
    assert title == "Synthwave era" and basis is not None and basis["signal"] == "genres"

    spread = profile(
        a, b, genres={f"g{i}": 10 for i in range(5)}, artists={"a1": 50}, labels={"a1": "Daft Punk"}
    )
    assert era_analysis.title_for(spread, a, b)[0] == "Daft Punk era"

    decades = profile(a, b, genres={f"g{i}": 10 for i in range(5)})
    decades.distributions["decades"] = Distribution("decades", {"1980s": 40, "1990s": 10}, plays=50, known=50,
                                                    labels={"1980s": "1980s", "1990s": "1990s"})  # fmt: skip
    assert era_analysis.title_for(decades, a, b)[0] == "1980s music era"

    # a dominant mood (an estimate) never names an era: nothing measured dominates, so it's "varied listening"
    moody = profile(
        a, b, genres={f"g{i}": 10 for i in range(5)}, moods={"m1": 50}, labels={"m1": "Melancholic"}
    )
    title, basis = era_analysis.title_for(moody, a, b)
    assert title == "Varied listening, 2022–2023" and basis is None  # noqa: RUF001 - dashes are intentional
    assert era_analysis.title_for(moody, a, date(2022, 6, 30))[0] == "Varied listening, 2022"


def test_titles_and_summaries_say_nothing_about_the_persons_life() -> None:
    a, b = date(2022, 1, 1), date(2022, 12, 31)
    prof = profile(a, b, genres={"g1": 30}, artists={"a1": 30}, moods={"m1": 30},
                   labels={"g1": "Rock", "a1": "Stone Road", "m1": "Sad"})  # fmt: skip
    prof.discoveries = 3
    title, basis = era_analysis.title_for(prof, a, b)
    texts = [title] + [s["text"] for s in era_analysis.summary(prof, basis)]
    words = re.compile(r"\b(you were|your life|life|heartbreak|breakup|sad|happy|lonely|feeling|felt|mood|"
                       r"personality|relationship|depress\w*)\b", re.IGNORECASE)  # fmt: skip
    assert not [t for t in texts if words.search(t)], texts
    assert all(s["basis"] == "measured" for s in era_analysis.summary(prof, basis))


def test_trends_need_three_periods_and_are_inferred() -> None:
    a, b = date(2022, 1, 1), date(2022, 12, 31)
    profs = [profile(a, b, genres={"rock": 40 - 10 * i, "synth": 10 * i}) for i in range(3)]
    for p, plays in zip(profs, (100, 200, 300), strict=True):
        p.plays = plays
    found = analytics.compare_profiles(None, None, profs, ["genres", "frequency"])  # type: ignore[arg-type]
    genres = found["genres"]
    assert genres.basis == "measured" and all(d["basis"] == "measured" for d in genres.differences)
    assert {(t["key"], t["direction"], t["basis"]) for t in genres.trends} == {("rock", "falling", "inferred"),
                                                                              ("synth", "rising", "inferred")}  # fmt: skip
    assert found["frequency"].trends == [{"key": "plays_per_day", "direction": "rising", "basis": "inferred"}]
    two = analytics.compare_profiles(None, None, profs[:2], ["genres", "moods", "audio_features"])  # type: ignore[arg-type]
    assert two["genres"].trends == [] and two["moods"].basis == "estimated"
    assert two["audio_features"].basis == "estimated"
    assert all(d["basis"] == "estimated" for d in two["audio_features"].differences)


def test_comparison_dimensions_are_validated() -> None:
    assert compare._dimensions(None) == list(analytics.DIMENSIONS)
    assert compare._dimensions(["genres", "genres", "moods"]) == ["genres", "moods"]
    with pytest.raises(ValidationFailed):
        compare._dimensions(["genres", "zodiac"])


def info(year: int | None) -> TrackInfo:
    return TrackInfo(id=uuid.uuid4(), artists=(), album_id=None, genres=frozenset(), moods=frozenset(), year=year,
                     duration_ms=None, added_at=datetime(2020, 1, 1, tzinfo=UTC))  # fmt: skip


def test_suggestions_respect_release_dates_and_leave_undated_ones_out() -> None:
    end = date(2016, 6, 30)
    old, same, later, undated = info(2010), info(2016), info(2017), info(None)
    assert recommend._released_by(old, end, {}) and not recommend._released_by(undated, end, {})
    # a year alone counts as its last day: a 2016 track isn't "released by" June 2016 without a full date
    assert not recommend._released_by(same, end, {})
    assert recommend._released_by(same, end, {same.id: date(2016, 3, 1)})
    assert not recommend._released_by(later, end, {})
    assert recommend._released_after(later, end, {}) and not recommend._released_after(undated, end, {})
    assert not recommend._released_after(same, end, {}) and recommend._released_after(same, end,
                                                                                         {same.id: date(2016, 9, 1)})  # fmt: skip


@pytest.mark.parametrize(("release_date", "release_year", "expected"), [
    ("2016-05-04", None, date(2016, 5, 4)), ("2016-02", None, date(2016, 2, 29)), ("2016-12", None, date(2016, 12, 31)),
    ("2016", None, date(2016, 12, 31)), (None, 2015, date(2015, 12, 31)), (None, None, None), ("soon", None, None),
])  # fmt: skip
def test_outside_candidates_count_from_the_last_day_their_date_allows(
    release_date: str | None, release_year: int | None, expected: date | None
) -> None:
    from sonara.models import ExternalRecording

    ext = ExternalRecording(title="T", artists=["A"], release_date=release_date, release_year=release_year)
    assert recommend._external_released_by(ext) == expected


def test_modes_are_labeled() -> None:
    assert set(recommend.MODE_LABELS) == set(recommend.MODES)
    assert recommend.MODES[0] == "authentic"
