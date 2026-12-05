"""Sonara Watch (Phase 37, WD) without a database: the generated playlists' definitions and rules, the new rule
fields' validation, weeks for the Radar archive, the relevance weights' shape and the reason helpers."""

from __future__ import annotations

from datetime import date

import pytest

from sonara.core.errors import ValidationFailed
from sonara.services.discovery import rules as rule_engine
from sonara.services.watch import generated, inbox, preferences, radar, relevance
from sonara.services.watch.types import INBOX_ACTIONS, InboxReason


def test_every_generated_playlist_has_a_definition_or_is_the_radar() -> None:
    assert set(generated.DEFINITIONS) | {generated.RADAR} == set(preferences.GENERATED_PLAYLISTS)
    labels = [d.label for d in generated.DEFINITIONS.values()]
    assert len(set(labels)) == len(labels)
    for key, definition in generated.DEFINITIONS.items():
        assert definition.sort in rule_engine.SORTS, key
        assert definition.description.endswith("."), key
    # "Recently Acquired" honestly means added (whatever brought it in), and "older" needs a known release date
    assert generated.DEFINITIONS["recently_added_releases"].rules["rules"] == [
        {"field": "added", "op": "in_last", "value": 30}
    ]
    older = generated.DEFINITIONS["older_discoveries"].rules["rules"]
    assert {"field": "release_date", "op": "not_in_last", "value": 365} in older


def test_new_rule_fields_validate() -> None:
    ok = rule_engine.validate({"match": "all", "rules": [
        {"field": "release_date", "op": "in_last", "value": 14},
        {"field": "release_date", "op": "before", "value": "2026-12-01"},
        {"field": "release_date", "op": "empty"},
        {"field": "artist_followed", "op": "eq", "value": True},
        {"field": "artist_monitored", "op": "eq", "value": False},
        {"field": "composition_monitored", "op": "eq", "value": True},
    ]}, None)  # type: ignore[arg-type]  # fmt: skip
    assert len(ok["rules"]) == 6
    for bad in ({"field": "release_date", "op": "in_last", "value": 0},
                {"field": "release_date", "op": "eq", "value": "2026-01-01"},
                {"field": "artist_followed", "op": "eq", "value": "yes"}):  # fmt: skip
        with pytest.raises(ValidationFailed):
            rule_engine.validate({"match": "all", "rules": [bad]}, None)  # type: ignore[arg-type]
    assert "release_date" in rule_engine.SORTS
    assert not rule_engine.FIELDS["artist_followed"].personal  # follows aren't listening history


@pytest.mark.parametrize(("day", "starts", "expected"), [
    (date(2026, 12, 10), "monday", date(2026, 12, 7)),
    (date(2026, 12, 7), "monday", date(2026, 12, 7)),
    (date(2026, 12, 6), "monday", date(2026, 11, 30)),
    (date(2026, 12, 10), "sunday", date(2026, 12, 6)),
    (date(2026, 12, 6), "sunday", date(2026, 12, 6)),
])  # fmt: skip
def test_week_start(day: date, starts: str, expected: date) -> None:
    assert radar.week_start(day, starts) == expected


def test_relevance_weights_have_the_priority_weights_shape() -> None:
    assert set(relevance.DEFAULT_WEIGHTS) == set(preferences.RELEVANCE_FACTORS)
    assert relevance.DEFAULT_WEIGHTS["monitoring_priority"] == max(relevance.DEFAULT_WEIGHTS.values())
    assert relevance.SPECULATIVE_CAP < relevance.EXPLICIT_TIER  # the rule: speculative never reaches explicit


def test_reason_helpers() -> None:
    a, b = InboxReason("follows_artist", "You follow A."), InboxReason("listens_often", "You play A often.")
    assert relevance.merge_reasons([a], [InboxReason("follows_artist", "dupe"), b]) == [a, b]
    assert relevance.strip_listening([a, b]) == [a]
    assert {"likes_artist", "favourite_genre", "related_artist"} <= relevance.LISTENING_REASONS


def test_inbox_vocabulary() -> None:
    assert set(inbox.DECISIONS) <= set(INBOX_ACTIONS) and set(inbox.FINISHES) <= set(INBOX_ACTIONS)
    assert set(inbox.IN_APP) <= set(INBOX_ACTIONS)
    assert [name for name, _ in inbox.SOURCES] == ["changes", "targets", "collaborations", "videos", "playlists",
                                                   "schedule"]  # fmt: skip
