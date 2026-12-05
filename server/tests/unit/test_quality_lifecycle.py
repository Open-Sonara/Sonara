"""Sonara Quality (Phase 36), QL, without a database: how a profile names its replacement strategy, numbered file
names, scrubbing staging paths out of messages, backup and copy protection, cleanup filters and rebuilding QA's
outcomes from a job's result."""

from __future__ import annotations

import uuid
from dataclasses import asdict
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from sonara.core.errors import ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.services.quality import assets, backups, upgrade
from sonara.services.quality.types import AnalysisOutcome, IntegrityOutcome
from sonara.services.storage.jobs import common


@pytest.mark.parametrize(("value", "expected"), [
    ("keep_both", "keep_both"),
    ({"strategy": "never_replace"}, "never_replace"),
    ("made_up", None),
    ({"strategy": 3}, None),
    (None, None),
])  # fmt: skip
def test_profile_replacement_strategy(value: Any, expected: str | None) -> None:
    settings = {} if value is None else {"replacement": value}
    assert upgrade._profile_strategy(settings) == expected


def test_strategies_and_their_shapes() -> None:
    assert set(upgrade.REPLACING) <= set(upgrade.STRATEGIES)
    assert "keep_both" not in upgrade.REPLACING and "never_replace" not in upgrade.REPLACING
    assert "replace_without_backup" not in upgrade.WITH_BACKUP


@pytest.mark.parametrize(("relative", "expected"), [
    ("Artist/Song.flac", "Artist/Song (2).flac"),
    ("Song", "Song (2)"),
    ("Some.Folder/Song", "Some.Folder/Song (2)"),
])  # fmt: skip
def test_numbered_names(relative: str, expected: str) -> None:
    assert assets._numbered(relative, 2) == expected


def test_messages_never_carry_the_staging_path() -> None:
    root = assets.staging_root()
    path = str(root / uuid.uuid4().hex / "candidate.flac")
    text = f"Decoder error in {path} at 0:31"
    scrubbed = upgrade._scrub(text, path)
    assert scrubbed == "Decoder error in candidate.flac at 0:31"
    assert upgrade._scrub(f"{root} is full", "x") == "staging is full"
    assert upgrade._scrub(None, path) is None
    assert len(upgrade._scrub("x" * 5000, path) or "") == 2000


def test_backup_protection_holds_within_its_retention() -> None:
    now = utcnow()
    holds = backups.protection_holds
    assert holds(SimpleNamespace(protection="protected", retain_until=now + timedelta(days=1)))  # type: ignore[arg-type]
    assert holds(SimpleNamespace(protection="protected", retain_until=None))  # type: ignore[arg-type]
    assert not holds(SimpleNamespace(protection="protected", retain_until=now - timedelta(seconds=1)))  # type: ignore[arg-type]
    assert not holds(SimpleNamespace(protection="standard", retain_until=None))  # type: ignore[arg-type]


def test_storage_copy_protection() -> None:
    now = utcnow()

    def row(**values: Any) -> Any:
        return SimpleNamespace(**{"protected": False, "retain_until": None, "state": "present", "role": "secondary",
                                  **values})  # fmt: skip

    assert not common.protection_holds(None)
    assert common.protection_holds(row(protected=True))
    assert common.protection_holds(row(protected=True, retain_until=now + timedelta(hours=1)))
    assert not common.protection_holds(row(protected=True, retain_until=now - timedelta(hours=1)))
    assert not common.protection_holds(row(protected=True, state="deleted"))
    assert not common.protection_holds(row())
    assert common.is_backup_copy(row(role="backup"))
    assert not common.is_backup_copy(row(role="backup", state="deleted"))
    assert not common.is_backup_copy(row(role="replica"))
    assert not common.is_backup_copy(None)


def test_cleanup_filters() -> None:
    assert backups._filters(None) == {"expired_only": True, "include_failed": True}
    track = uuid.uuid4()
    out = backups._filters(
        {"expired_only": False, "track_id": str(track), "reason": "manual", "older_than_days": 30}
    )
    assert out == {"expired_only": False, "include_failed": True, "track_id": str(track), "reason": "manual",
                   "older_than_days": 30}  # fmt: skip
    for bad in ({"made_up": 1}, {"track_id": "nope"}, {"reason": "because"}, {"older_than_days": -1},
                {"older_than_days": "soon"}, {"location_id": "x"}):  # fmt: skip
        with pytest.raises(ValidationFailed):
            backups._filters(bad)


def test_outcomes_round_trip_through_a_job_result() -> None:
    integrity = IntegrityOutcome(level="full_decode", result="warnings", failure=None, detail="1 frame skipped",
                                 decoder_messages=1, measured_duration_ms=200_000, header_duration_ms=200_100,
                                 check_id=uuid.uuid4())  # fmt: skip
    data = {k: v for k, v in asdict(integrity).items() if k != "check_id"}
    rebuilt = upgrade._integrity_from(data)
    assert rebuilt.passed and rebuilt.detail == "1 frame skipped" and rebuilt.check_id is None
    analysis = AnalysisOutcome(status="ok", algorithm_version=2, measured={"codec": "flac"}, authenticity="no_indicators",
                               authenticity_confidence=0.9)  # fmt: skip
    again = upgrade._analysis_from({**asdict(analysis), "unknown_key": 1})
    assert again == analysis
    assert upgrade._analysis_from(None) is None and upgrade._analysis_from({}) is None


def test_match_from_a_job_result() -> None:
    match = upgrade._match_from({"verdict": "same", "confidence": "0.91", "mastering": "different",
                                 "method": "fingerprint", "reasons": ["duration"]})  # fmt: skip
    assert (match.verdict, match.confidence, match.mastering, match.reasons) == (
        "same",
        0.91,
        "different",
        ("duration",),
    )
    empty = upgrade._match_from({})
    assert empty.verdict == "review" and empty.mastering == "unknown" and empty.confidence == 0.0
