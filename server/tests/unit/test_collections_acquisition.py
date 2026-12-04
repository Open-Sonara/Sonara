"""Sonara Collections (Phase 35), acquisition (B3), without a database: identities read from keys, wanted versions,
status filters, mode layering, candidate version vetoes, search titles, priority bands and recency, the catalog
budget and limiter results."""

from __future__ import annotations

import uuid
from datetime import date

import pytest

from sonara.core.errors import ValidationFailed
from sonara.models import MissingRecording
from sonara.models.collections import MISSING_OPEN
from sonara.services.collections import acquire, limits, missing, priority


def _m(**kw: object) -> MissingRecording:
    return MissingRecording(
        identity_key=kw.pop("identity_key", "ext:x"), title=kw.pop("title", "Mirage"), **kw
    )


def test_identifiers_come_from_the_identity_key_too() -> None:
    mbid = uuid.uuid4()
    assert missing._identifiers(f"mbrec:{mbid}", None, None) == (None, mbid)
    assert missing._identifiers("isrc:USRC17607839", None, None) == ("USRC17607839", None)
    assert missing._identifiers("ext:abc", "us-rc1-76-07839", str(mbid)) == ("USRC17607839", mbid)
    assert missing._identifiers("ext:abc", "not an isrc", "nope") == (None, None)


def test_wanted_version_from_a_composition_identity() -> None:
    comp = uuid.uuid4()
    assert missing._version_of(f"comp:{comp}:v=nightcore", None) == "nightcore"
    assert missing._version_of(f"comp:{comp}:v=live+remix", None) is None  # several: not one wanted version
    assert missing._version_of(f"comp:{comp}", None) is None
    assert missing._version_of("isrc:USRC17607839", "acoustic") == "acoustic"


def test_status_filters() -> None:
    assert missing._statuses(None) == MISSING_OPEN and missing._statuses("open") == MISSING_OPEN
    assert missing._statuses("all") is None
    assert missing._statuses("ignored, excluded") == ("ignored", "excluded")
    with pytest.raises(ValidationFailed):
        missing._statuses("lost")
    assert "completed" not in MISSING_OPEN and "ignored" not in MISSING_OPEN and len(MISSING_OPEN) == 13


def test_modes_only_ever_get_stricter() -> None:
    assert acquire._cap("auto", "collection", "suggest", "profile") == ("suggest", "profile")
    assert acquire._cap("ask", "collection", "auto", "profile") == ("ask", "collection")
    assert acquire._cap("wishlist", "collection", None, "profile") == ("wishlist", "collection")
    assert [m for m, _ in sorted(acquire.MODE_RANK.items(), key=lambda kv: kv[1])] == [
        "disabled", "suggest", "wishlist", "ask", "auto"]  # fmt: skip


def test_candidates_must_be_the_wanted_version() -> None:
    original = _m()
    assert acquire.candidate_fits(original, "Mirage")
    assert acquire.candidate_fits(original, "Mirage (Remastered)")  # the same recording
    assert not acquire.candidate_fits(original, "Mirage (Nightcore)")
    assert not acquire.candidate_fits(original, "Mirage (Live at Wembley)")
    assert not acquire.candidate_fits(original, "Mirage (Acoustic Cover)")
    nightcore = _m(required_version="nightcore")
    assert acquire.candidate_fits(nightcore, "Mirage (Nightcore)")
    assert not acquire.candidate_fits(nightcore, "Mirage")


def test_best_candidate_skips_rejected_unauthorized_and_other_versions() -> None:
    m = _m(source_candidates=[
        {"url": "a", "authorized": True, "score": 99, "rejected": True, "fits": True},
        {"url": "b", "authorized": False, "score": 98, "fits": True},
        {"url": "c", "authorized": True, "score": 97, "fits": False},
        {"url": "d", "authorized": True, "score": 79, "fits": True},
        {"url": "e", "authorized": True, "score": 85, "fits": True},
    ])  # fmt: skip
    assert (acquire.best_candidate(m) or {}).get("url") == "e"
    assert acquire.best_candidate(_m(source_candidates=[])) is None


def test_search_names_the_wanted_version() -> None:
    assert acquire._search_title(_m()) == "Mirage"
    assert acquire._search_title(_m(required_version="nightcore")) == "Mirage (Nightcore)"
    assert (
        acquire._search_title(_m(title="Mirage (Nightcore)", required_version="nightcore"))
        == "Mirage (Nightcore)"
    )


def test_priority_bands_and_effective_priority() -> None:
    assert [priority.job_priority(v) for v in (-500, -15, 0, 4, 5, 55, 99, 1000)] == [
        -10,
        -2,
        0,
        0,
        0,
        6,
        10,
        10,
    ]
    m = _m(priority_score=40, priority_override=None)
    assert priority.effective(m) == 40 and priority.effective(m, 70) == 70
    m.priority_override = -5
    assert priority.effective(m, 70) == -5


def test_recent_releases() -> None:
    today = date(2026, 12, 4)
    assert priority._recent((None, "2026-11-20", 2026), today)
    assert not priority._recent((None, "2025-01-01", 2025), today)
    assert not priority._recent((None, "2027-02-01", 2027), today)  # announced, not released
    assert priority._recent((None, None, 2026), today) and not priority._recent(None, today)


def test_outcomes_are_counted_in_buckets() -> None:
    assert acquire._bucket({"outcome": "duplicate_avoided"}) == "duplicates_avoided"
    assert acquire._bucket({"outcome": "no_source"}) == "unavailable"
    assert acquire._bucket({"outcome": "whatever"}) == "skipped"


def test_catalog_budget_and_rooms() -> None:
    budget = limits.CatalogBudget(run_left=2, day_left=5)
    assert budget.take(2) and not budget.take(1) and (budget.run_left, budget.day_left) == (0, 3)
    room = limits.Room(0, "daily_acquisitions", "2026-12-05T10:00:00", "user", 10, 10, "Limit reached.")
    assert room.as_dict()["scope"] == "user" and room.as_dict()["allowed"] == 0
    assert (
        limits._positive_int(3) == 3
        and limits._positive_int(0) is None
        and limits._positive_int(True) is None
    )
