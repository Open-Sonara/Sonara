"""Sonara Blend (Phase 42): the settings of a Blend (defaults per type, validation, tolerant reading) and when it
refreshes by itself."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from sonara.core.errors import ValidationFailed
from sonara.models.blend import BLEND_TYPES
from sonara.services.blend import config, refresh
from sonara.services.settings import BlendSettings


@pytest.mark.parametrize("type_", BLEND_TYPES)
def test_defaults_are_valid_for_every_type(type_: str) -> None:
    limits = BlendSettings()
    chosen = config.defaults(type_, limits)
    now = datetime(2027, 1, 1, tzinfo=UTC)
    found = config.problems(chosen, type_=type_, limits=limits, expires_at=now + timedelta(days=3), now=now)
    # a Genre Blend is the only one that needs something before it can be made
    assert set(found) == ({"rules.content.genres.include"} if type_ == "genre" else set())
    assert config.BlendConfig.model_validate(chosen.model_dump(mode="json")) == chosen


def test_types_set_what_they_promise() -> None:
    assert config.defaults("discovery").mode == "discovery"
    assert config.defaults("family").rules.content.explicit == "clean_only"
    assert config.defaults("throwback").mode == "nostalgia"
    party = config.defaults("party").rules
    assert party.sound.energy_min and party.order == "smooth"
    # the server's limit on tracks wins over a type's length
    assert config.defaults("group", BlendSettings(max_tracks=20)).rules.length.value == 20


def test_changes_are_merged_and_checked() -> None:
    before = config.defaults("group")
    after = config.apply(
        before, {"rules": {"artist_max": 5, "content": {"explicit": "clean_only"}}, "mode": "comfort"}
    )
    assert after.rules.artist_max == 5 and after.rules.content.explicit == "clean_only"
    assert after.rules.album_max == before.rules.album_max and after.mode == "comfort"
    for changes, name in [
        ({"rules": {"artist_max": 0}}, "rules.artist_max"),
        ({"rules": {"nonsense": 1}}, "rules.nonsense"),
        ({"mode": "best"}, "mode"),
        ({"rules": {"turnover": {"min": 80, "max": 20}}}, "rules.turnover"),
        ({"permissions": {"participant": {"delete": True}}}, "permissions.participant.delete"),
        ({"sharing_request": {"history": "yes"}}, "sharing_request.history"),
    ]:
        with pytest.raises(ValidationFailed) as caught:
            config.apply(before, changes)
        assert any(field.startswith(name) for field in caught.value.details["fields"]), (
            changes,
            caught.value.details,
        )


def test_server_limits_and_types_say_what_to_do() -> None:
    limits = BlendSettings(max_tracks=60)
    now = datetime(2027, 1, 1, tzinfo=UTC)
    chosen = config.apply(config.defaults("group"), {"rules": {"length": {"value": 100}}})
    found = config.problems(chosen, type_="group", limits=limits, now=now)
    assert "60" in found["rules.length.value"][0]
    assert config.problems(config.defaults("temporary"), type_="temporary", limits=limits, now=now)[
        "expires_at"
    ]
    past = config.problems(config.defaults("group"), type_="group", limits=limits, expires_at=now, now=now)
    assert past["expires_at"]


def test_stored_settings_are_read_tolerantly() -> None:
    """A value an older or newer version stored never makes a Blend unreadable: what isn't valid falls back, for the
    switches people agreed to always to "off"."""
    blend: Any = SimpleNamespace(type="party", mode="party_hard", weighting="equal", rules={"artist_max": 4, "gone": 1},
                                 voting={"rule": "sometimes"}, refresh={}, permissions={}, sharing_request={},
                                 library={}, artwork={})  # fmt: skip
    read = config.load(blend)
    assert read.rules.artist_max == 4 and read.mode == config.defaults("party").mode
    assert read.voting == config.defaults("party").voting
    assert config.Sharing.read(
        {"history": 1, "tracks": "true", "artists": True, "unknown": True}
    ) == config.Sharing(**{**dict.fromkeys(config.Sharing.model_fields, False), "artists": True})
    assert not config.Sharing.read({}).contributes and not config.Sharing.read(None).contributes


def test_raised_switches() -> None:
    nothing = config.Sharing.read({})
    assert config.Sharing().raised(nothing) and not nothing.raised(config.Sharing())
    assert config.Sharing(modules=True).raised(config.Sharing()) == ["modules"]


@pytest.mark.parametrize(
    ("rules", "zone", "after", "due"),
    [
        ({"cadence": "daily", "hour": 6}, "UTC", "2027-05-01T05:59", "2027-05-01T06:00"),
        ({"cadence": "daily", "hour": 6}, "UTC", "2027-05-01T06:00", "2027-05-02T06:00"),
        ({"cadence": "daily", "hour": 6}, "Asia/Tokyo", "2027-05-01T00:00", "2027-05-01T21:00"),
        # clocks go forward: 02:00 doesn't exist on that day in Berlin, so it's 03:00 (01:00 UTC)
        ({"cadence": "daily", "hour": 2}, "Europe/Berlin", "2027-03-27T12:00", "2027-03-28T01:00"),
        ({"cadence": "daily", "hour": 2}, "Europe/Berlin", "2027-03-28T01:00", "2027-03-29T00:00"),
        # clocks go back: 02:00 happens twice, only the first counts
        ({"cadence": "daily", "hour": 2}, "Europe/Berlin", "2027-10-30T12:00", "2027-10-31T00:00"),
        ({"cadence": "daily", "hour": 2}, "Europe/Berlin", "2027-10-31T00:00", "2027-11-01T01:00"),
        ({"cadence": "weekly", "weekday": 4, "hour": 18}, "America/New_York", "2027-05-01T00:00", "2027-05-07T22:00"),
        ({"cadence": "weekly", "weekday": 4, "hour": 18}, "America/New_York", "2027-05-07T22:00", "2027-05-14T22:00"),
        ({"cadence": "monthly", "day": 31, "hour": 0}, "UTC", "2027-02-01T00:00", "2027-02-28T00:00"),
        ({"cadence": "monthly", "day": 31, "hour": 0}, "UTC", "2027-12-31T00:00", "2028-01-31T00:00"),
        ({"cadence": "manual"}, "UTC", "2027-12-31T00:00", None),
        ({"cadence": "daily", "hour": 6}, "Not/AZone", "2027-05-01T05:59", "2027-05-01T06:00"),
    ],
)  # fmt: skip
def test_regular_refresh(rules: dict[str, Any], zone: str, after: str, due: str | None) -> None:
    found = refresh.next_regular(
        config.Refresh(**rules), zone, datetime.fromisoformat(after).replace(tzinfo=UTC)
    )
    assert found == (datetime.fromisoformat(due).replace(tzinfo=UTC) if due else None)


def test_reasons_that_refresh_by_themselves() -> None:
    rules = config.Refresh()
    assert refresh.automatic(rules, "join") and refresh.automatic(rules, "taste")
    assert not refresh.automatic(rules, "new_music") and not refresh.automatic(rules, "feedback")
    assert not refresh.automatic(config.Refresh(on_join=False), "join")
    assert not refresh.automatic(config.Refresh(cadence="manual"), "rules")
    assert refresh.trigger_of(["feedback", "leave"]) == "leave" and refresh.trigger_of([]) == "schedule"


def test_history_from_is_never_in_the_future() -> None:
    today = date(2027, 5, 1)
    assert config.history_from(date(2027, 4, 1), today=today) == date(2027, 4, 1)
    assert config.history_from(None, today=today) is None
    assert config.history_from(date(2027, 5, 3), today=today) == today
