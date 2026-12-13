"""Sonara Watch (Phase 37, WN) without a database: the notification categories' registry (Quality unchanged), what the
Watch digest holds and how it reads, links refused in notifications, reminder due days by precision (WX6), calendar
dates and bands, and the calendar feed's RFC 5545 escaping and folding."""

from __future__ import annotations

import uuid
from datetime import date
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from sonara.services import notifications
from sonara.services.watch import calendar, calendar_feeds, notify, reminders

# --- the category registry (WX3) ---------------------------------------------------------------------------------


def test_category_hooks_registry_keeps_quality_and_adds_watch() -> None:
    from sonara.services.collections import digest as collections_digest
    from sonara.services.quality import digest as quality_digest

    assert notifications.hooks_for("quality") is quality_digest
    assert notifications.hooks_for("collections") is collections_digest
    assert notifications.hooks_for("watch") is notify
    assert notifications.hooks_for("system") is None and notifications.hooks_for("unknown") is None
    # Quality's own rules are what the registry calls, unchanged: a severity threshold and what its digest counts
    assert callable(quality_digest.wanted) and callable(quality_digest.summarizes)
    # a category has a digest rule (summarizes) exactly when it has a digest; Time Machine (Phase 41) registers only
    # its opt-in (wanted) and is never held for a digest
    for category in notifications.CATEGORY_HOOKS:
        hooks = notifications.hooks_for(category)
        assert notifications.CATEGORIES[category].digest == hasattr(hooks, "summarizes"), category
    assert not notifications.CATEGORIES["timemachine"].digest


def test_watch_digest_holds_only_what_it_counts() -> None:
    assert notify.summarizes({"event": "release_announced"}) and notify.summarizes({"event": "reminder"})
    assert not notify.summarizes({"event": "monitoring_problem"})  # told at once
    assert not notify.summarizes({"event": "release_announced", "alert": True})  # alerts are never held
    assert not notify.summarizes({"event": "made_up"}) and not notify.summarizes(None)
    assert set(notify.DIGEST_KINDS) == {k for k, _, _ in notify.LINES}  # each counted kind has a line
    from sonara.services.watch import preferences

    assert notify.KINDS == preferences.NOTIFY_EVENTS


def test_digest_text_counts_and_names_releases() -> None:
    found = {"counts": {"release_announced": 2, "reminder": 1, "discovery": 3},
             "titles": {"release_announced": ["First", "Second"], "reminder": ["Third"]}}  # fmt: skip
    text = notify.text(found)
    assert text.startswith("2 releases announced")
    assert (
        "First" in text and "Second" in text and "1 release coming up" in text and "3 new discoveries" in text
    )
    assert text.index("releases announced") < text.index("coming up") < text.index("discoveries")
    assert notify.text({"counts": {}}) == ""


def test_notifications_never_carry_links() -> None:
    assert notify._check("/watch/releases/x", {"title": "A", "count": 2}) == {"title": "A", "count": 2}
    for link in ("https://example.com/x", "//example.com/x", "watch/releases", "/watch/x?next=https://e.com",
                 "/watch/a b"):  # fmt: skip
        with pytest.raises(ValueError, match="in-app path"):
            notify._check(link, None)
    with pytest.raises(ValueError, match="never carry links"):
        notify._check(None, {"source": "https://provider.example/release/1"})


def test_unknown_kinds_and_severities_are_refused() -> None:
    with pytest.raises(ValueError, match="kind"):
        notify.send(None, uuid.uuid4(), "made_up", subject_key="rg:x", title="x")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="severity"):
        notify.send(None, uuid.uuid4(), "reminder", subject_key="rg:x", title="x", severity="loud")  # type: ignore[arg-type]


# --- reminders: due days by precision (WX6) -------------------------------------------------------------------------


def test_reminder_due_days_only_for_day_dates() -> None:
    assert reminders._due("2027-03-12", "day", 7) == date(2027, 3, 5)
    assert reminders._due("2027-03-12", "day", 0) == date(2027, 3, 12)
    assert reminders._due("2027-03-01", "day", 1) == date(2027, 2, 28)
    for value, precision in (("2027-03", "month"), ("2027", "year"), (None, "unknown")):
        for offset in (0, 1, 7):
            assert reminders._due(value, precision, offset) is None  # never "1 day before" a month or a year


def _group(value: str | None, lifecycle: str = "announced") -> Any:
    return SimpleNamespace(first_release_date=value, lifecycle=lifecycle)


def test_still_to_come() -> None:
    today = date(2027, 3, 12)
    assert reminders.still_to_come(_group("2027-03-12"), today)  # release day itself
    assert not reminders.still_to_come(_group("2027-03-11"), today)
    assert reminders.still_to_come(_group("2027-03"), today)  # the month isn't over
    assert not reminders.still_to_come(_group("2027-03", "released"), today)  # but it's out
    assert not reminders.still_to_come(_group("2027-02"), today)
    assert reminders.still_to_come(_group("2027"), today) and not reminders.still_to_come(
        _group("2026"), today
    )
    assert not reminders.still_to_come(_group("2027-05-01", "cancelled"), today)
    assert not reminders.still_to_come(_group("2027-05-01", "withdrawn"), today)
    assert reminders.still_to_come(_group(None, "announced"), today)  # waits for a date
    assert not reminders.still_to_come(_group(None, "released"), today)


# --- calendar dates ----------------------------------------------------------------------------------------------


def test_calendar_dates_at_their_precision() -> None:
    assert calendar.date_text("2027-03-12") == "12 March 2027"
    assert calendar.date_text("2027-03") == "March 2027"
    assert calendar.date_text("2027") == "2027"
    assert calendar.date_text(None) == "date not announced"
    assert calendar.period_end("2027-03-12") == date(2027, 3, 12)
    assert calendar.period_end("2027-02") == date(2027, 2, 28) and calendar.period_end("2028-02") == date(
        2028, 2, 29
    )
    assert calendar.period_end("2027-12") == date(2027, 12, 31) and calendar.period_end("2027") == date(
        2027, 12, 31
    )
    assert calendar.week_of(date(2027, 3, 10), "monday") == (date(2027, 3, 8), date(2027, 3, 14))
    assert calendar.week_of(date(2027, 3, 10), "sunday") == (date(2027, 3, 7), date(2027, 3, 13))
    assert calendar.week_of(date(2027, 3, 7), "sunday") == (date(2027, 3, 7), date(2027, 3, 13))


# --- calendar feeds: RFC 5545 --------------------------------------------------------------------------------------


def test_ics_text_escaping() -> None:
    assert calendar_feeds.escape("Live, Loud; Proud") == "Live\\, Loud\\; Proud"
    assert calendar_feeds.escape("back\\slash") == "back\\\\slash"
    assert calendar_feeds.escape("two\nlines\r\nand\rmore") == "two\\nlines\\nand\\nmore"
    assert calendar_feeds.escape("bell\x07 and tab\t") == "bell and tab\t"


def test_ics_lines_fold_at_75_octets_without_splitting_characters() -> None:
    short = "SUMMARY:short"
    assert calendar_feeds.fold(short) == short
    for text in (
        "SUMMARY:" + "a" * 300,
        "SUMMARY:" + "ü" * 100,
        "SUMMARY:" + "🎵x" * 40,
        "SUMMARY:" + "é" * 37,
    ):
        folded = calendar_feeds.fold(text)
        physical = folded.split("\r\n")
        assert all(len(line.encode("utf-8")) <= 75 for line in physical), [len(p.encode()) for p in physical]
        assert all(line.startswith(" ") for line in physical[1:])
        assert folded.replace("\r\n ", "") == text  # unfolding gives the line back


def test_feed_filters() -> None:
    chosen = calendar_feeds.FeedFilters.model_validate({"followed_only": True, "primary_types": ["album", " EP "],
                                                        "genres": ["<b>Rock</b>", "", "Rock"]})  # fmt: skip
    assert chosen.primary_types == ["album", "ep"] and chosen.genres == ["Rock"]
    as_calendar = chosen.to_calendar()
    assert (
        as_calendar.followed is True
        and as_calendar.monitored is None
        and as_calendar.primary_types == ["album", "ep"]
    )
    for bad in ({"primary_types": ["Mixtape"]}, {"links": True}, {"genres": ["x"] * 21}):
        with pytest.raises(ValidationError):
            calendar_feeds.FeedFilters.model_validate(bad)
