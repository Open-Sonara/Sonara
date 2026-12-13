"""Sonara Time Machine (Phase 41), personal area without a database: approximate dates, tags and the share
redactions applied over whole snapshots (every switch)."""

from __future__ import annotations

from datetime import date

import pytest

from sonara.core.errors import ValidationFailed
from sonara.services.timemachine import approx, refs, shares


def test_approximate_dates_parse_to_their_days_and_read_as_given() -> None:
    year = approx.parse("2019")
    assert (year.first, year.last, year.precision, year.text) == (
        date(2019, 1, 1),
        date(2019, 12, 31),
        "year",
        "2019",
    )
    month = approx.parse("2024-02")
    assert (month.first, month.last, month.text) == (date(2024, 2, 1), date(2024, 2, 29), "2024-02")
    day = approx.parse(" 2017-06-12 ")
    assert (day.first, day.last, day.precision) == (date(2017, 6, 12), date(2017, 6, 12), "day")
    assert approx.parse(date(2001, 9, 9)).precision == "day"
    for bad in ("", "17", "2017-13", "2017-02-30", "1899", "2101-01", "2017/06", "June 2017"):
        with pytest.raises(ValueError, match=r"year|month|day"):
            approx.parse(bad)
    assert approx.label(date(2017, 6, 12), None, "day") == "12 June 2017"
    assert approx.label(date(2017, 6, 1), None, "month") == "June 2017"
    assert approx.label(date(2017, 1, 1), None, "year") == "2017"
    assert approx.label(date(2017, 6, 1), date(2017, 8, 15), "range") == "1 June 2017 to 15 August 2017"
    # a chapter: each end as precise as it was named; no end is ongoing
    assert (
        approx.label(date(2015, 6, 1), date(2019, 12, 31), "month", end_precision="year")
        == "June 2015 to 2019"
    )
    assert approx.label(date(2015, 6, 1), None, "month", end_precision="day") == "Since June 2015"
    assert approx.label(date(2015, 1, 1), date(2015, 12, 31), "year", end_precision="year") == "2015"
    assert approx.label(None, None, "day") is None


def test_tags_are_kept_lower_case_once_and_at_most_twenty() -> None:
    assert refs.clean_tags(["  Road  Trip ", "road trip", "", "SUMMER"]) == ["road trip", "summer"]
    assert len(refs.clean_tag("x" * 80)) == refs.TAG_LENGTH
    with pytest.raises(ValidationFailed):
        refs.clean_tags([f"tag {n}" for n in range(21)])


SNAPSHOT = {
    "kind": "memory",
    "title": "Summer",
    "note": "We drove to the coast",
    "date": {"text": "2017-06-12", "label": "12 June 2017"},
    "refs": [
        {
            "kind": "track",
            "track_id": "6a1c0b7e-0000-4000-8000-000000000001",
            "title": "Song",
            "duration_ms": 200_000,
            "played_at": "2017-06-12T20:15:00+00:00",
            "device_label": "Kitchen speaker",
            "source": "Spotify",
        },
        {"kind": "chapter", "label": "University years", "start_day": "2015-09-01", "end_day": None},
        {
            "kind": "session",
            "day": "2017-06-12",
            "start": "2017-06-12T20:00:00+00:00",
            "listened_ms": 900_000,
            "sources": ["Spotify"],
            "label": "Listening session on 12 June 2017",
        },
        {"spec": "chapter:6a1c0b7e-0000-4000-8000-000000000002", "label": "Moving to Lisbon"},
        {
            "spec": "range:2017-06-01..2017-06-30",
            "chapter_title": "Lisbon",
            "notes": "private",
            "path": "/music/a",
        },
    ],
}


def _all_off() -> dict[str, bool]:
    return shares.normalize(dict.fromkeys(shares.REDACTIONS, False))


def test_every_redaction_switch_is_applied_over_the_whole_snapshot() -> None:
    assert shares.normalize(None) == dict.fromkeys(shares.REDACTIONS, True)  # private by default
    with pytest.raises(ValidationFailed):
        shares.normalize({"locations": False})
    plain = shares.enforce(SNAPSHOT, _all_off())
    assert plain["note"] == "We drove to the coast" and plain["refs"][0]["duration_ms"] == 200_000
    assert "path" not in plain["refs"][4]  # file paths never leave, whatever the switches

    def only(name: str) -> dict[str, object]:
        return shares.enforce(SNAPSHOT, {**_all_off(), name: True})

    dated = only("exact_timestamps")
    assert dated["date"] == {
        "text": "2017-06",
        "label": "June 2017",
    }  # days under any key; labels are read too
    assert dated["refs"][0]["played_at"] == "2017-06"
    assert (dated["refs"][2]["day"], dated["refs"][2]["start"]) == ("2017-06", "2017-06")
    assert dated["refs"][2]["label"] == "Listening session on June 2017"
    assert dated["refs"][1]["start_day"] == "2015-09" and dated["refs"][4]["spec"] == "range:2017-06..2017-06"
    assert "note" not in only("notes") and "notes" not in only("notes")["refs"][4]  # type: ignore[index]
    named = only("chapter_names")["refs"]
    assert named[1]["label"] == shares.CHAPTER_LABEL and named[3]["label"] == shares.CHAPTER_LABEL  # type: ignore[index]
    assert named[4]["chapter_title"] == shares.CHAPTER_LABEL and named[0]["title"] == "Song"  # type: ignore[index]
    sourced = only("source_names")["refs"]
    assert "source" not in sourced[0] and "sources" not in sourced[2]  # type: ignore[index]
    assert "device_label" not in only("device_labels")["refs"][0]  # type: ignore[index]
    timed = only("durations")["refs"]
    assert "duration_ms" not in timed[0] and "listened_ms" not in timed[2]  # type: ignore[index]


def test_days_are_redacted_to_months() -> None:
    on = {"exact_timestamps": True}
    assert shares.redact_day("2017-06-12", on) == "2017-06"
    assert shares.redact_day(date(2017, 6, 12), {"exact_timestamps": False}) == "2017-06-12"
    assert shares.redact_day(None, on) is None
    assert shares.redact_time("2017-06-12T20:15:00+00:00", on) == "2017-06"
