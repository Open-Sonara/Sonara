"""Sonara Watch (Phase 37, WR) without a database: catalog dates at their own precision (when a day, a month or a
year has passed, delays, "recent"), the date a release shows from its providers' dates, "not released yet" for
month and year dates and pre-released singles, and MusicBrainz's labels, catalog numbers, release events and genres."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from sonara.providers.catalog.others import MusicBrainz
from sonara.providers.metadata import musicbrainz as mb
from sonara.services.collections import catalog, exclusions
from sonara.services.collections.exclusions import Item
from sonara.services.watch import clock, lifecycle

TODAY = date(2027, 3, 15)


@pytest.fixture
def frozen(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(clock, "now", lambda: datetime(2027, 3, 15, 12, 0, tzinfo=UTC))


# --- catalog dates -------------------------------------------------------------------------------------------------


def test_periods_cover_a_day_a_month_or_a_year() -> None:
    assert lifecycle.period("2027-03-15") == (date(2027, 3, 15), date(2027, 3, 15))
    assert lifecycle.period("2027-02") == (date(2027, 2, 1), date(2027, 2, 28))
    assert lifecycle.period("2028-02") == (date(2028, 2, 1), date(2028, 2, 29))
    assert lifecycle.period("2027") == (date(2027, 1, 1), date(2027, 12, 31))
    for bad in (None, "", "2027-13", "2027-02-30", "27", "soon"):
        assert lifecycle.period(bad) is None


def test_a_month_or_a_year_has_passed_only_once_it_ended() -> None:
    """WC11: "2027-03" isn't out on 15 March; a listed tracklist says it is (decisions 8)."""
    assert lifecycle.passes_on("2027-03-15") == date(2027, 3, 15)
    assert lifecycle.passes_on("2027-03") == date(2027, 4, 1)
    assert lifecycle.passes_on("2027") == date(2028, 1, 1)
    assert lifecycle.date_out("2027-03-15", TODAY) and not lifecycle.date_out("2027-03-16", TODAY)
    assert not lifecycle.date_out("2027-03", TODAY) and lifecycle.date_out("2027-02", TODAY)
    assert not lifecycle.date_out("2027", TODAY) and lifecycle.date_out("2026", TODAY)
    # a provider listing the whole tracklist: the period has begun, so it's out
    assert lifecycle.date_out("2027-03", TODAY, listed=True)
    assert lifecycle.date_out("2027", TODAY, listed=True)
    assert not lifecycle.date_out("2027-04", TODAY, listed=True)
    assert not lifecycle.date_out(None, TODAY, listed=True)


def test_delays_are_dates_wholly_later_and_refinements_are_not() -> None:
    assert lifecycle.later("2027-05-01", "2027-06-01") and lifecycle.later("2027-05", "2027-06-02")
    assert not lifecycle.later("2027-05", "2027-05-22")  # a day inside the month: more precise, not later
    assert not lifecycle.later("2027", "2027-11")
    assert not lifecycle.later(None, "2027-05-01") and not lifecycle.later("2027-05-01", None)
    assert lifecycle.earlier("2027-06-01", "2027-05-31") and not lifecycle.earlier("2027-06", "2027-06-10")


def test_recent_and_dates_in_words_keep_their_precision() -> None:
    assert lifecycle.recent("2027-03-01", TODAY) and lifecycle.recent("2027-09", TODAY)
    assert not lifecycle.recent("2026-12-01", TODAY) and not lifecycle.recent(None, TODAY)
    assert lifecycle.recent("2027-02", TODAY)  # passed on 1 March: 14 days ago
    assert lifecycle.format_date("2027-05-22") == "22 May 2027"
    assert lifecycle.format_date("2027-05") == "May 2027"  # never a made-up day
    assert lifecycle.format_date("2027") == "2027"
    assert lifecycle.format_date(None) == "no date yet"


def test_the_shown_date_is_the_preferred_providers_at_its_precision() -> None:
    """Decisions 6: MusicBrainz, then Deezer, then the others; never a more precise date from a less preferred one."""
    assert catalog.chosen_date({"deezer": "2027-05-22", "musicbrainz": "2027-05"}) == "2027-05"
    assert catalog.chosen_date({"deezer": "2027-05-22", "spotify": "2027-05-20"}) == "2027-05-22"
    # among the others, by name
    assert catalog.chosen_date({"spotify": "2027", "apple": "2027-06"}) == "2027-06"
    assert catalog.chosen_date({}) is None
    assert catalog._compatible("2027", "2027-05-22") and not catalog._compatible("2027-05", "2027-06")


def test_not_released_yet_is_precision_aware(frozen: None) -> None:
    mode = {"existing": True, "future": True}
    assert exclusions.mode_reason(Item(release_date="2027-03-16"), mode) == "mode:not_released_yet"
    assert exclusions.mode_reason(Item(release_date="2027-03-15"), mode) is None  # its day has begun (UTC)
    assert exclusions.mode_reason(Item(release_date="2027-03"), mode) == "mode:not_released_yet"  # WC11
    assert exclusions.mode_reason(Item(release_date="2027"), mode) == "mode:not_released_yet"
    assert exclusions.mode_reason(Item(release_date="2027-03", listed=True), mode) is None
    assert exclusions.mode_reason(Item(release_date="2027-02"), mode) is None
    # a recording out on an earlier single counts before its album's day (WC22)
    single = Item(release_date="2027-04-20", available_since="2027-03-01")
    assert exclusions.mode_reason(single, mode) is None
    assert (
        exclusions.mode_reason(Item(release_date="2027-04-20", available_since="2027-04-20"), mode)
        == "mode:not_released_yet"
    )


# --- MusicBrainz: labels, release events, genres --------------------------------------------------------------------


def test_label_info_takes_the_first_real_label_and_catalog_number() -> None:
    assert mb.label_info({}) == (None, None)
    obj = {"label-info": [{"label": {"name": "[no label]"}, "catalog-number": "[none]"},
                          {"label": {"name": "Parlophone"}, "catalog-number": "7243 8 55229 2 5"},
                          {"label": {"name": "Capitol"}, "catalog-number": "CDP 7243"}, "junk"]}  # fmt: skip
    assert mb.label_info(obj) == ("Parlophone", "7243 8 55229 2 5")


def test_release_events_keep_coded_regions_and_given_dates_only() -> None:
    obj = {"release-events": [
        {"date": "2027-05-22", "area": {"iso-3166-1-codes": ["GB"]}},
        {"date": "2027-05", "area": {"iso-3166-1-codes": ["us"]}},
        {"date": "", "area": {"iso-3166-1-codes": ["XW"]}},
        {"date": "2027-05-21", "area": {"iso-3166-1-codes": ["XE"]}},
        {"date": "2027-05-20", "area": {"name": "Somewhere"}},  # no code: the region stays unknown
        {"date": "next week", "area": {"iso-3166-1-codes": ["DE"]}},
        {"date": "2027-05-23", "area": {"iso-3166-1-codes": ["GB"]}},  # one row per region
        {"date": "2027-05-23", "area": {"iso-3166-1-codes": ["GBR"]}},
        "junk",
    ]}  # fmt: skip
    assert mb.release_events(obj) == [("GB", "2027-05-22"), ("US", "2027-05"), ("XW", None),
                                      ("XE", "2027-05-21"), ("DE", None)]  # fmt: skip
    assert mb.release_events({}) == []


def test_genres_are_lower_case_most_voted_first() -> None:
    obj = {"genres": [{"name": "Rock", "count": 2}, {"name": "Art Rock", "count": 5}, {"count": 9}]}
    assert mb.genre_names(obj) == ["art rock", "rock"]
    assert mb.genre_names({}) == []


def test_musicbrainz_editions_carry_label_catalog_number_events_and_genres() -> None:
    obj = {"id": "4e304316-386d-3409-af2e-78857eec5cfe", "title": "Soon", "status": "Official", "date": "2027-05-22",
           "country": "GB", "release-group": {"id": "b1392450-e666-3926-a536-22c65f834433", "primary-type": "Album",
                                              "genres": [{"name": "Electronic", "count": 1}]},
           "label-info": [{"label": {"name": "Warp"}, "catalog-number": "WARP123"}],
           "release-events": [{"date": "2027-05-22", "area": {"iso-3166-1-codes": ["GB"]}},
                              {"date": "2027-05-23", "area": {"iso-3166-1-codes": ["JP"]}}]}  # fmt: skip
    found = MusicBrainz._release(obj, tracks=False)
    assert (found.label, found.catalog_number) == ("Warp", "WARP123")
    assert found.release_events == [("GB", "2027-05-22"), ("JP", "2027-05-23")]
    assert found.genres == ["electronic"]  # the release's own genres, else its group's
    group = MusicBrainz._group({"id": "b1392450-e666-3926-a536-22c65f834433", "title": "Soon",
                                "first-release-date": "2027-05", "genres": [{"name": "IDM", "count": 3}]})  # fmt: skip
    assert group.release_date == "2027-05" and group.genres == ["idm"]  # the month stays a month
