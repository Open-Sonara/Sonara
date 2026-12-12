"""Sonara Vault policies without a database: restic's retention policy ported exactly (research §6, its worked
examples and time zones), bucketing across daylight saving time, the policy field validation every source shares,
the official profiles, the portable form's checks, schedule validation and jitter, and the destination prefix
rules."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from sonara.core.errors import ValidationFailed
from sonara.models import VaultPolicy
from sonara.services.vault import (
    destinations,
    policies,
    policies_profiles,
    policies_schedule,
    policies_templates,
    retention,
)

LOCAL = timezone(timedelta(hours=-5))

# research §6: 14 snapshots, all recorded at UTC-05:00
SNAPSHOTS = [
    "2025-12-29 09:00", "2025-12-31 23:30", "2026-01-01 00:30", "2026-01-05 10:00", "2026-01-05 22:00",
    "2026-01-07 10:00", "2026-01-12 10:00", "2026-01-31 23:00", "2026-02-01 08:00", "2026-02-02 08:00",
    "2026-02-02 09:15", "2026-02-03 08:00", "2026-02-04 08:00", "2026-02-04 08:45",
]  # fmt: skip


def _at(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=LOCAL)


def _kept(rules: dict[str, Any], zone: Any = LOCAL) -> list[str]:
    snaps = [(s, _at(s).astimezone(UTC)) for s in SNAPSHOTS]
    result = retention.apply_rules(snaps, rules, zone)
    return [s for s in sorted(result, reverse=True) if result[s]]


@pytest.mark.parametrize(
    ("rules", "expected"),
    [
        ({"daily": 3}, ["2026-02-04 08:45", "2026-02-03 08:00", "2026-02-02 09:15"]),
        ({"daily": 5, "weekly": 3}, ["2026-02-04 08:45", "2026-02-03 08:00", "2026-02-02 09:15", "2026-02-01 08:00",
                                     "2026-01-31 23:00", "2026-01-12 10:00"]),
        ({"last": 2, "daily": 2, "weekly": 2, "monthly": 2},
         ["2026-02-04 08:45", "2026-02-04 08:00", "2026-02-03 08:00", "2026-02-01 08:00", "2026-01-31 23:00"]),
        ({"monthly": 2, "yearly": 2}, ["2026-02-04 08:45", "2026-01-31 23:00", "2025-12-31 23:30"]),
        ({"hourly": 4}, ["2026-02-04 08:45", "2026-02-03 08:00", "2026-02-02 09:15", "2026-02-02 08:00"]),
        ({"weekly": -1}, ["2026-02-04 08:45", "2026-02-01 08:00", "2026-01-12 10:00", "2026-01-07 10:00",
                          "2026-01-01 00:30", "2025-12-29 09:00"]),
    ],
)  # fmt: skip
def test_restic_worked_examples(rules: dict[str, Any], expected: list[str]) -> None:
    assert _kept(rules) == expected


def test_reasons_overlap_and_oldest() -> None:
    snaps = [(s, _at(s)) for s in SNAPSHOTS]
    reasons = retention.apply_rules(snaps, {"last": 2, "daily": 2, "weekly": 2, "monthly": 2}, LOCAL)
    assert reasons["2026-02-04 08:45"] == ["last", "daily", "weekly", "monthly"]
    assert reasons["2026-02-04 08:00"] == ["last"]
    weekly = retention.apply_rules(snaps, {"weekly": -1}, LOCAL)
    assert weekly["2025-12-29 09:00"] == ["oldest weekly"]
    assert weekly["2026-01-05 10:00"] == []


def test_time_zone_changes_the_buckets() -> None:
    assert _kept({"yearly": 2}) == ["2026-02-04 08:45", "2025-12-31 23:30"]
    assert _kept({"yearly": 2}, UTC) == ["2026-02-04 08:45", "2025-12-29 09:00"]
    assert _kept({"monthly": 3}) == ["2026-02-04 08:45", "2026-01-31 23:00", "2025-12-31 23:30"]
    assert _kept({"monthly": 3}, UTC) == ["2026-02-04 08:45", "2026-01-12 10:00", "2025-12-29 09:00"]
    assert len(_kept({"daily": 30})) == 11
    assert len(_kept({"daily": 30}, UTC)) == 10


def test_within_days_counts_from_the_newest() -> None:
    kept = _kept({"within_days": 3})  # back to 02-01 08:45: 02-01 08:00 is just outside
    assert kept == ["2026-02-04 08:45", "2026-02-04 08:00", "2026-02-03 08:00", "2026-02-02 09:15",
                    "2026-02-02 08:00"]  # fmt: skip


def test_daylight_saving_buckets_in_the_policy_zone() -> None:
    zone = ZoneInfo("America/New_York")
    # spring forward (2026-03-08): 03:30 UTC on the 9th is still the 8th in New York (EDT, UTC-4)
    spring = [("a", datetime(2026, 3, 9, 3, 30, tzinfo=UTC)), ("b", datetime(2026, 3, 8, 6, 30, tzinfo=UTC)),
              ("c", datetime(2026, 3, 7, 12, 0, tzinfo=UTC))]  # fmt: skip
    kept = retention.apply_rules(spring, {"daily": 2}, zone)
    assert kept["a"] == ["daily"] and kept["b"] == [] and kept["c"] == ["daily"]
    in_utc = retention.apply_rules(spring, {"daily": 2}, UTC)
    assert in_utc["a"] == ["daily"] and in_utc["b"] == ["daily"] and in_utc["c"] == []
    # fall back (2026-11-01): 01:30 EDT and 01:30 EST are one local hour
    fall = [("x", datetime(2026, 11, 1, 6, 30, tzinfo=UTC)), ("y", datetime(2026, 11, 1, 5, 30, tzinfo=UTC)),
            ("z", datetime(2026, 11, 1, 4, 30, tzinfo=UTC))]  # fmt: skip
    hourly = retention.apply_rules(fall, {"hourly": 2}, zone)
    assert hourly == {"x": ["hourly"], "y": [], "z": ["hourly"]}


def test_empty_and_unlimited() -> None:
    assert retention.apply_rules([], {"daily": 3}, UTC) == {}
    snaps = [(s, _at(s)) for s in SNAPSHOTS]
    assert all(retention.apply_rules(snaps, {"last": -1}, LOCAL).values())


# --- validation -----------------------------------------------------------------------------------------------------


def _valid(**changes: Any) -> dict[str, Any]:
    data: dict[str, Any] = {"name": "Nightly", "enabled": False, "categories": ["database"],
                            "retention": {"daily": 7}, "schedule": {"mode": "daily", "time": "03:00"}}  # fmt: skip
    data.update(changes)
    return data


def _fields(exc: pytest.ExceptionInfo[ValidationFailed]) -> dict[str, list[str]]:
    return dict(exc.value.details["fields"])


def test_validate_normalizes() -> None:
    out = policies.validate(None, _valid())
    assert out["categories"] == ["database", "configuration"]  # a database restore needs the configuration
    assert out["retention"] == {"daily": 7, "min_verified": 1}
    assert out["failure"] == {"retries": 3, "notify_after": 1, "block_protected_operations": False}
    assert out["notify"] == {"min_severity": "warning"}
    assert out["schedule"]["jitter_s"] == 0 and out["schedule"]["catch_up"] is True
    assert out["protection_target"] == "none" and out["library_root_ids"] is None


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"retention": {}}, "retention"),
        ({"retention": {"daily": 0, "min_verified": 2}}, "retention"),
        ({"retention": {"daily": -2}}, "retention.daily"),
        ({"retention": {"daily": 3, "keep_forever": True}}, "retention.keep_forever"),
        ({"retention": {"daily": 3, "min_verified": 0}}, "retention.min_verified"),
        ({"categories": []}, "categories"),
        ({"categories": ["database", "lyrics"]}, "categories"),
        ({"backup_type": "metadata", "categories": ["database", "audio"]}, "categories"),
        ({"backup_type": "media", "categories": ["database"]}, "categories"),
        ({"backup_type": "configuration", "categories": ["database"]}, "categories"),
        ({"backup_type": "weekly"}, "backup_type"),
        ({"compression": "zstd"}, "compression"),
        ({"priority": "urgent"}, "priority"),
        ({"protection_target": "3-2-1-1"}, "protection_target"),
        ({"verification": {"every_days": 0}}, "verification.every_days"),
        ({"verification": {"sample_percent": 120}}, "verification.sample_percent"),
        ({"restore_test": {"scope": "everything"}}, "restore_test.scope"),
        ({"limits": {"max_storage_bytes": 0}}, "limits.max_storage_bytes"),
        ({"limits": {"max_cost_month": -1}}, "limits.max_cost_month"),
        ({"limits": {"currency": "dollars"}}, "limits.currency"),
        ({"failure": {"retries": 11}}, "failure.retries"),
        ({"failure": {"block_protected_operations": "yes"}}, "failure.block_protected_operations"),
        ({"notify": {"min_severity": "loud"}}, "notify.min_severity"),
        ({"full_every": {"runs": 0}}, "full_every.runs"),
        ({"rpo_minutes": 0}, "rpo_minutes"),
        ({"schedule": {"mode": "fortnightly"}}, "schedule.mode"),
        ({"schedule": {"mode": "daily", "time": "25:00"}}, "schedule.time"),
        ({"schedule": {"mode": "interval", "every_minutes": 5}}, "schedule.every_minutes"),
        ({"schedule": {"mode": "weekly", "days": ["someday"]}}, "schedule.days"),
        ({"schedule": {"mode": "cron", "cron": "every day"}}, "schedule.cron"),
        ({"schedule": {"mode": "daily", "timezone": "Mars/Olympus"}}, "schedule.timezone"),
        ({"schedule": {"mode": "hourly", "jitter_s": 3000}}, "schedule.jitter_s"),
        ({"schedule": {"mode": "daily", "catch_up": "no"}}, "schedule.catch_up"),
        ({"name": ""}, "name"),
        ({"owner": "me"}, "owner"),
        ({"enabled": True, "needs_review": True}, "enabled"),
        ({"destination_ids": [str(uuid.uuid4())]}, "destination_ids"),
        ({"library_root_ids": [str(uuid.uuid4())]}, "library_root_ids"),
    ],
)  # fmt: skip
def test_validate_refuses(changes: dict[str, Any], field: str) -> None:
    with pytest.raises(ValidationFailed) as exc:
        policies.validate(None, _valid(**changes))
    assert field in _fields(exc)


def test_profiles_are_complete_policies() -> None:
    assert len(policies_profiles.PROFILES) == 8
    for key, profile in policies_profiles.PROFILES.items():
        normalized = policies.validate(None, {"name": profile.name, "enabled": False, **profile.policy})
        assert normalized["categories"], key
        assert (
            policies_profiles.preset(key) == profile.policy
            and policies_profiles.preset(key) is not profile.policy
        )
    essential = policies_profiles.PROFILES["essential_protection"]
    assert essential.policy["backup_type"] == "metadata" and "audio" not in essential.policy["categories"]
    assert policies_profiles.PROFILES["maximum_protection"].policy["protection_target"] == "3-2-1-1-0"
    assert not policies_profiles.PROFILES["pre_operation_safety"].usable
    assert policies_profiles.PROFILES["disaster_recovery"].dependencies
    assert "secret_key" in policies_profiles.PROFILES["disaster_recovery"].policy["categories"]
    hybrid = policies_profiles.PROFILES["hybrid_cloud_protection"]
    assert hybrid.needs_offsite and hybrid.offsite_encrypted
    assert {r["key"] for r in hybrid.requirements()} == {"count", "offsite"}


def test_portable_policy_checks() -> None:
    content = {"format": policies_templates.FORMAT, "version": 1, "name": "Nightly",
               "policy": {"categories": ["database"], "retention": {"daily": 7},
                          "schedule": {"mode": "daily", "time": "02:00", "timezone": "Europe/Berlin"},
                          "destination_ids": [str(uuid.uuid4())], "colour": "blue"},
               "destinations": [{"offsite": True, "encrypted": True, "label": "An encrypted off-site destination"}]}  # fmt: skip
    rules = policies_templates.parse_portable(content)
    assert "timezone" not in rules["schedule"] and "destination_ids" not in rules
    for broken, field in (({"format": "sonara.quality_profile"}, "content.format"), ({"version": 2}, "content.version"),
                          ({"name": ""}, "content.name"), ({"policy": {"categories": ["database"]}}, "content.policy.retention"),
                          ({"destinations": "anywhere"}, "content.destinations")):  # fmt: skip
        with pytest.raises(ValidationFailed) as exc:
            policies_templates.parse_portable({**content, **broken})
        assert field in _fields(exc)


def test_schedule_jitter_is_fixed_per_policy() -> None:
    policy = VaultPolicy(id=uuid.UUID("12345678-1234-5678-1234-567812345678"), name="p",
                         schedule={"mode": "daily", "time": "03:00", "jitter_s": 600})  # fmt: skip
    first = policies_schedule.jitter(policy)
    assert first == policies_schedule.jitter(policy)
    assert 0 <= first < 600
    other = VaultPolicy(id=uuid.uuid4(), name="q", schedule={"mode": "daily", "time": "03:00", "jitter_s": 0})
    assert policies_schedule.jitter(other) == 0


def test_destination_prefixes() -> None:
    assert destinations.normalize_prefix(" /sonara-vault/main/ ") == "sonara-vault/main"
    for bad in ("", "backups", "a/../b", "a//b", "a/b/c/d/e", ".hidden", "x" * 101):
        with pytest.raises(ValidationFailed):
            destinations.normalize_prefix(bad)
