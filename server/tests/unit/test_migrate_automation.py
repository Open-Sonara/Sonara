"""Sonara Migration (Phase 38, builder MC) without a database: Lidarr quality profiles translated into Sonara tiers
(what can't be expressed flagged, never claimed verified) and the migration's safe defaults, Lidarr monitoring
options as Sonara monitoring settings, the ``migration_plan`` template validator (refusing secrets, addresses, paths,
ids and permissive automation policies), the official plan presets and migration workflows in sonara-templates, and
Flow's Migration actions, fields and entity (no action can approve a migration)."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any

import pytest

import sonara
from sonara.core.errors import ValidationFailed
from sonara.services.flow import entities, fields
from sonara.services.flow import nodes as flow_nodes
from sonara.services.flow.nodes import triggers
from sonara.services.migrate import monitoring, quality, templates
from sonara.services.quality import profiles as quality_profiles

# --- quality profiles ---------------------------------------------------------------------------------------------

LIDARR = {
    "name": "Lossless",
    "upgradeAllowed": True,
    "cutoff": 1005,
    "items": [
        {"quality": {"id": 0, "name": "Unknown"}, "allowed": False},
        {"quality": {"id": 1, "name": "MP3-192"}, "allowed": False},
        {"name": "High lossy", "id": 1001, "allowed": True,
         "items": [{"quality": {"id": 2, "name": "MP3-320"}, "allowed": True},
                   {"quality": {"id": 3, "name": "AAC-256"}, "allowed": True}]},
        {"quality": {"id": 4, "name": "MP3-VBR-V0"}, "allowed": True},
        {"name": "Lossless", "id": 1005, "allowed": True,
         "items": [{"quality": {"id": 6, "name": "FLAC"}, "allowed": True},
                   {"quality": {"id": 7, "name": "ALAC"}, "allowed": True}]},
        {"quality": {"id": 8, "name": "FLAC 24bit"}, "allowed": True},
    ],
    "formatItems": [{"format": 3, "name": "Preferred group", "score": 50}, {"format": 4, "name": "Other", "score": 0}],
    "minFormatScore": 0,
    "cutoffFormatScore": 10,
}  # fmt: skip


def _no_verified(value: Any) -> bool:
    if isinstance(value, dict):
        return "verified" not in value and all(_no_verified(v) for v in value.values())
    if isinstance(value, list):
        return all(_no_verified(v) for v in value)
    return True


def test_a_lidarr_profile_becomes_tiers_and_what_sonara_cant_express_is_flagged() -> None:
    settings, problems, notes = quality.translate_lidarr(copy.deepcopy(LIDARR))
    assert settings is not None
    tiers = {t["key"]: t for t in settings["tiers"]}
    assert [t["kind"] for t in settings["tiers"]] == ["preferred", "temporary", "rejected"]
    # at or above the cutoff: lossless, 16- and 24-bit FLAC (any depth), 16-bit ALAC
    assert tiers["preferred"]["rules"] == [{"codecs": ["flac"], "lossless": True},
                                           {"codecs": ["alac"], "lossless": True, "max_bit_depth": 16}]  # fmt: skip
    # allowed below the cutoff (Lidarr upgrades them): accepted until upgraded, with a bitrate floor per codec
    assert tiers["temporary"]["rules"] == [{"codecs": ["mp3", "aac"], "lossless": False,
                                            "min_bitrate_kbps": {"mp3": 320, "aac": 256}}]  # fmt: skip
    # not allowed: rejected whatever its bitrate (tiers are tried in order)
    assert tiers["rejected"]["rules"] == [{"codecs": ["mp3"], "lossless": False}]
    assert settings["fallback"] == {"mode": "temporary", "minimum_tier": "temporary"}
    # the migration's safe defaults
    assert settings["monitoring"]["enabled"] is False and settings["improvement"]["require_approval"] is True
    assert settings["replacement"] == "replace_with_backup" and settings["retention"] == {
        "protection": "protected"
    }
    # a VBR preset and custom format scores are never approximated; Unknown wasn't allowed, so it's no problem
    rules = [p["rule"] for p in problems]
    assert len(problems) == 2 and "MP3-VBR-V0" in rules[0] and "VBR" in problems[0]["reason"]
    assert rules[1].startswith("Custom format scores: Preferred group (50)") and "Other" not in rules[1]
    assert "cutoff 10" in rules[1]
    assert any("upgrade monitoring stays off" in n for n in notes)
    # format labels never establish verified quality, and Sonara Quality accepts the result as it is
    assert _no_verified(settings)
    assert quality_profiles.validate_settings(settings)["tiers"][0]["key"] == "preferred"


def test_without_upgrades_everything_allowed_is_preferred() -> None:
    raw = {**copy.deepcopy(LIDARR), "formatItems": [], "cutoffFormatScore": 0}
    settings, problems, notes = quality.translate_lidarr(raw, upgrade_allowed=False)
    assert settings is not None
    assert [t["kind"] for t in settings["tiers"]] == ["preferred", "rejected"]
    preferred = settings["tiers"][0]["rules"]
    assert {
        "codecs": ["mp3", "aac"],
        "lossless": False,
        "min_bitrate_kbps": {"mp3": 320, "aac": 256},
    } in preferred
    assert settings["fallback"] == {"mode": "strict"}
    assert [p["rule"] for p in problems] == ["Allowed quality “MP3-VBR-V0”"]
    assert notes == ["Upgrades were off in the source: everything it allowed is preferred."]
    quality_profiles.validate_settings(settings)


def test_a_profile_sonara_cant_express_at_all_is_only_a_review() -> None:
    raw = {"items": [{"quality": {"id": 0, "name": "Unknown"}, "allowed": True},
                     {"quality": {"id": 1, "name": "Vorbis Q10"}, "allowed": True},
                     {"quality": {"id": 2, "name": "Weird Format"}, "allowed": True},
                     {"quality": {"id": 3, "name": "FLAC"}, "allowed": False}]}  # fmt: skip
    settings, problems, _ = quality.translate_lidarr(raw)
    assert settings is None
    reasons = [p["reason"] for p in problems]
    assert "unknown quality" in reasons[0] and "Vorbis quality level" in reasons[1]
    assert "doesn't know (Weird Format)" in reasons[2]


def test_quality_names() -> None:
    assert quality._quality("FLAC") == ("flac", None, 16)
    assert quality._quality("ALAC 24bit") == ("alac", None, 24)
    assert quality._quality("WAV") == ("pcm", None, None)
    assert quality._quality("MP3-320") == ("mp3", 320, None)
    assert quality._quality("AAC 256 kbps") == ("aac", 256, None)
    assert quality._quality("MP3-9999") == ("mp3", None, None)  # an impossible floor isn't invented
    for name in ("MP3-VBR-V2", "MP3 VBR", "MP3-V0", "Vorbis Q8", "Unknown", ""):
        assert isinstance(quality._quality(name), str), name


def test_any_imported_profile_gets_the_safe_defaults() -> None:
    risky = {"improvement": {"require_approval": False, "integrity": True}, "replacement": "replace_without_backup",
             "retention": {"protection": "standard"}, "monitoring": {"enabled": True, "policy": "until_preferred"}}  # fmt: skip
    safe, changed = quality._safe(risky)
    assert safe["improvement"] == {"require_approval": True, "integrity": True}
    assert safe["replacement"] == "replace_with_backup" and safe["retention"]["protection"] == "protected"
    assert safe["monitoring"] == {"enabled": False, "policy": "until_preferred"}
    assert [c["field"] for c in changed] == ["improvement.require_approval", "replacement", "retention.protection",
                                             "monitoring.enabled"]  # fmt: skip
    again, unchanged = quality._safe(safe)
    assert again == safe and unchanged == []
    # a deliberate backup-keeping choice stays as it was
    kept, _ = quality._safe({**safe, "replacement": "keep_both"})
    assert kept["replacement"] == "keep_both"


# --- monitoring options -------------------------------------------------------------------------------------------


def test_lidarr_artist_options_become_monitoring_settings_with_acquisition_off() -> None:
    full = monitoring.artist_settings({"monitor_new_items": "all", "monitor_existing": True,
                                       "release_types": ["Album", "EP", "Mixtape/Street", "bogus", "album"]})  # fmt: skip
    assert full == {"acquisition_mode": "disabled", "mode": "full", "future": True, "existing": True,
                    "release_types": ["album", "ep", "mixtape"]}  # fmt: skip
    assert monitoring.artist_settings({"monitor_new_items": "none"})["mode"] == "manual"
    assert (
        monitoring.artist_settings({"monitor_new_items": "none", "monitor_existing": True})["mode"]
        == "existing"
    )
    assert monitoring.artist_settings({})["mode"] == "future"
    chosen = monitoring.artist_settings({"mode": "existing", "monitor_new_items": "all"})
    assert chosen == {"acquisition_mode": "disabled", "mode": "existing"}


def test_lidarr_defaults_become_a_suggested_profile() -> None:
    suggested = monitoring.profile_settings({"monitor_option": "future", "monitor_new_items": "all",
                                             "primary_types": ["Album", "EP"], "secondary_types": ["Live"]})  # fmt: skip
    assert suggested["mode"] == "future" and suggested["future"] is True and suggested["existing"] is False
    assert suggested["acquisition_mode"] == "suggest" and suggested["release_types"] == ["album", "ep"]
    assert (
        "live" not in suggested["excluded_release_types"]
        and "compilation" in suggested["excluded_release_types"]
    )
    everything = monitoring.profile_settings({"monitor_option": "all", "monitor_new_items": "all"})
    assert (everything["mode"], everything["existing"], everything["future"]) == ("full", True, True)
    nothing_new = monitoring.profile_settings({"monitor_option": "all", "monitor_new_items": "none"})
    assert (nothing_new["mode"], nothing_new["future"]) == ("existing", False)
    assert "excluded_release_types" not in monitoring.profile_settings({})


# --- plan templates -----------------------------------------------------------------------------------------------

PRESET = {
    "format": "sonara-migration-plan", "format_version": 1, "name": "Plex to Sonara",
    "description": "Bring playlists, ratings and history from Plex.", "version": "1.0.0", "author": "Zoey Hart",
    "min_sonara": "1.10.0",
    "plan": {"adapters": ["plex"], "mode": "simple", "media_mode": "zero_copy",
             "categories": {"playlists": {"enabled": True, "options": {"folders": True}},
                            "ratings": {"enabled": True}, "users": {"enabled": True}},
             "matching": {"minimum_confidence": 0.9}, "metadata_policy": {"mode": "preserve"},
             "playlist_conflict": "separate", "automation_policy": {"mode": "defer"}, "sync": {"mode": "manual"}},
}  # fmt: skip


@pytest.fixture
def ten(monkeypatch: pytest.MonkeyPatch) -> None:
    """Templates ask for Sonara 1.10.0 (this branch still says 1.9.0 until the release)."""
    monkeypatch.setattr(sonara, "__version__", "1.10.0")


def _with(path: str, value: Any) -> dict[str, Any]:
    data = copy.deepcopy(PRESET)
    *parents, last = path.split(".")
    target: Any = data
    for key in parents:
        target = target[key]
    target[last] = value
    return data


def _fields(data: dict[str, Any]) -> dict[str, list[str]]:
    with pytest.raises(ValidationFailed) as caught:
        templates.validate_plan_template(data)
    return caught.value.details["fields"]  # type: ignore[no-any-return]


def test_a_good_preset_is_normalized(ten: None) -> None:
    out = templates.validate_plan_template(copy.deepcopy(PRESET))
    assert out["name"] == "Plex to Sonara" and out["author"] == "Zoey Hart" and out["min_sonara"] == "1.10.0"
    plan = out["plan"]
    assert plan["adapters"] == ["plex"] and plan["automation_policy"] == {"mode": "defer"}
    # the accounts category is a category, not an account
    assert list(plan["categories"]) == ["users", "playlists", "ratings"]
    assert plan["categories"]["playlists"] == {"enabled": True, "options": {"folders": True}}


@pytest.mark.parametrize(
    ("path", "value", "where", "message"),
    [
        ("plan.categories.playlists.options.api_key", "abc", "content.plan.categories.playlists.options.api_key",
         "never hold credentials"),
        ("plan.categories.playlists.options.plex_token", "abc", "content.plan.categories.playlists.options.plex_token",
         "never hold credentials"),
        ("plan.matching.user_id", "7", "content.plan.matching.user_id", "never hold credentials"),
        ("plan.matching.base_url", "x", "content.plan.matching.base_url", "never hold credentials"),
        ("plan.categories.playlists.options.server", "https://plex.example.com:32400",
         "content.plan.categories.playlists.options.server", "address"),
        ("plan.categories.playlists.options.server", "admin:hunter2@nas.example.org",
         "content.plan.categories.playlists.options.server", "address"),
        ("plan.categories.playlists.options.server", "see www.example.com/x",
         "content.plan.categories.playlists.options.server", "address"),
        ("plan.categories.playlists.options.folder", "/mnt/music", "content.plan.categories.playlists.options.folder",
         "file path"),
        ("plan.categories.playlists.options.folder", "C:\\Music", "content.plan.categories.playlists.options.folder",
         "file path"),
        ("plan.categories.playlists.options.folder", "~/Music", "content.plan.categories.playlists.options.folder",
         "file path"),
        ("plan.categories.playlists.options.library", "6f1c0d9e-3b5a-4c1e-9f0a-2d7b8e4a1c3f",
         "content.plan.categories.playlists.options.library", "id of someone's server"),
        ("plan.categories.playlists.options.key", "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8",
         "content.plan.categories.playlists.options.key", "token or key"),
        ("plan.categories.playlists.options.key", "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.sig",
         "content.plan.categories.playlists.options.key", "token or key"),
        ("plan.categories.playlists.options.key", "enc:gAAAAABk", "content.plan.categories.playlists.options.key",
         "encrypted"),
        ("description", "Connect to https://my.server", "content.description", "address"),
        ("author", "me@example.com", "content", "address"),
        ("plan.automation_policy", {"mode": "allow_all"}, "content.plan.automation_policy", "suppress or defer"),
        ("plan.automation_policy", {"mode": "allow_selected", "workflow_ids": []}, "content.plan.automation_policy",
         "suppress or defer"),
        ("min_sonara", "99.0.0", "content.min_sonara", "needs Sonara 99.0.0"),
        ("plan.categories.cookies", {"enabled": True}, "content.plan.categories.cookies", "unknown category"),
        ("plan.media_mode", "teleport", "content.plan.media_mode", "one of"),
    ],
)  # fmt: skip
def test_the_validator_refuses_anything_of_one_server(ten: None, path: str, value: Any, where: str,
                                                      message: str) -> None:  # fmt: skip
    found = _fields(_with(path, value))
    assert any(where == key or key.startswith(where) for key in found), found
    assert any(message in m for key, ms in found.items() if key.startswith(where) for m in ms), found


def test_the_validator_refuses_other_formats_and_versions(ten: None) -> None:
    assert "content.format" in _fields({**PRESET, "format": "sonara-flow"})
    newer = _fields({**PRESET, "format_version": 2})["content.format_version"][0]
    assert "newer Sonara" in newer
    assert _fields({**PRESET, "plan": {**PRESET["plan"], "categories": {"playlists": {"enabled": False}}}})[
        "content.plan.categories"] == ["enable at least one kind of data"]  # fmt: skip
    assert "unknown keys" in _fields({**PRESET, "plan_id": "x"})["content"][0]
    too_big = _with("plan.categories.playlists.options", {"x": "a" * (templates.MAX_OPTIONS + 10)})
    assert "at most 8 KB" in _fields(too_big)["content.plan.categories.playlists.options"][0]


def test_a_template_for_a_newer_sonara_is_refused_here() -> None:
    from sonara.services.modules import manifest as mf

    if mf.parse_version(sonara.__version__) >= mf.parse_version("1.10.0"):
        pytest.skip("this Sonara already runs 1.10.0")
    assert "needs Sonara 1.10.0" in _fields(copy.deepcopy(PRESET))["content.min_sonara"][0]


# --- the official presets and workflows (sonara-templates) --------------------------------------------------------

PRESETS = ("zero-copy-nas-migration", "plex-to-sonara", "navidrome-to-sonara", "spotify-history-import",
           "lastfm-historical-merge", "lidarr-collection-migration", "hybrid-cloud-migration", "portable-sonara-export")  # fmt: skip
WORKFLOWS = ("post-migration-quality-audit", "parallel-migration")


def _templates_repo() -> Path | None:
    given = os.environ.get("SONARA_TEMPLATES_DIR")
    found = Path(given) if given else Path(__file__).resolve().parents[4] / "sonara-templates"
    return found if (found / "plans").is_dir() else None


def test_the_official_plan_presets_validate(ten: None) -> None:
    repo = _templates_repo()
    if repo is None:
        pytest.skip("sonara-templates (with plans) isn't checked out next to this repository")
    listing = json.loads((repo / "templates.json").read_text(encoding="utf-8"))
    listed = {entry["file"] for entry in listing["plans"]}
    for name in PRESETS:
        path = repo / "plans" / f"{name}.sonara-migration-plan.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        out = templates.validate_plan_template(data)
        assert out["min_sonara"] == "1.10.0" and out["author"] and out["version"], name
        assert out["plan"]["automation_policy"]["mode"] in ("suppress", "defer"), name
        assert f"plans/{name}.sonara-migration-plan.json" in listed, name
    lidarr = templates.validate_plan_template(json.loads((repo / "plans" / "lidarr-collection-migration"
                                                          ".sonara-migration-plan.json").read_text("utf-8")))  # fmt: skip
    assert lidarr["plan"]["automation_policy"] == {"mode": "defer"}
    assert {"monitoring", "quality_profiles"} <= set(lidarr["plan"]["categories"])


def test_the_migration_workflows_import_on_this_server(monkeypatch: pytest.MonkeyPatch,
                                                       capsys: pytest.CaptureFixture[str]) -> None:  # fmt: skip
    repo = _templates_repo()
    if repo is None:
        pytest.skip("sonara-templates (with plans) isn't checked out next to this repository")
    from sonara.services.flow import portable
    from sonara.services.flow.nodes import modules as module_nodes

    monkeypatch.setattr(portable, "__version__", "1.10.0")
    monkeypatch.setattr(module_nodes, "OFFLINE", module_nodes.OFFLINE)  # check_files turns it on
    paths = [str(repo / "workflows" / f"{name}.sonara-flow.json") for name in WORKFLOWS]
    assert portable.check_files(paths) == 0, capsys.readouterr().out
    audit = json.loads(Path(paths[0]).read_text(encoding="utf-8"))
    types = [n["type"] for n in audit["graph"]["nodes"]]
    assert "action.migration.quality_analysis" in types and "action.migration.notify" in types
    assert not any("approve" in t for t in types)


# --- Flow ---------------------------------------------------------------------------------------------------------

MIGRATION_ACTIONS = ("action.migration.preview", "action.migration.start", "action.migration.pause",
                     "action.migration.resume", "action.migration.retry", "action.migration.request_review",
                     "action.migration.report", "action.migration.sync", "action.migration.reconcile_collections",
                     "action.migration.quality_analysis", "action.migration.suggest_monitoring",
                     "action.migration.replicate", "action.migration.notify")  # fmt: skip


def test_the_migration_actions_are_registered_and_none_approves() -> None:
    for type_name in MIGRATION_ACTIONS:
        found = flow_nodes.get(type_name)
        assert found is not None, type_name
        assert found.group == "Migration" and found.category == "action" and found.description, type_name
        # the node's own permission; the services check the rest (quality.use, collections.use, migration.use)
        expected = {"action.migration.reconcile_collections": "collections.use",
                    "action.migration.replicate": "storage.manage"}.get(type_name, "migration.use")  # fmt: skip
        assert found.permission == expected, type_name
    migration_nodes = [n.type for n in flow_nodes.all_nodes() if n.type.startswith("action.migration.")]
    assert sorted(migration_nodes) == sorted(MIGRATION_ACTIONS)
    assert not any("approve" in t for t in migration_nodes)
    start = flow_nodes.get("action.migration.start")
    assert start is not None and "can never approve" in start.description


def test_migration_action_checks() -> None:
    preview = flow_nodes.get("action.migration.preview")
    assert preview is not None
    assert ("migration_job_id", "Choose a migration or a source.") in preview.check({}, "personal")
    assert not preview.check({"migration_source_id": "0b0e3c55-5e2a-4b8e-9b0b-1f1f1f1f1f1f"}, "personal")
    # system workflows act as a person
    pause = flow_nodes.get("action.migration.pause")
    assert pause is not None and pause.check({"migration_job_id": "{{trigger.migration_job_id}}"}, "system")


def test_the_migration_entity_fields_and_trigger_values() -> None:
    assert (
        entities.KEYS["migration_job_id"] == "migration"
        and entities.ENTITIES["migration"].label == "Migration"
    )
    produced = {path for path, _, _ in triggers.ENTITY_PRODUCES["migration"]}
    assert {"state", "adapter", "media_mode", "match_rate", "rollback_available", "storage_permits",
            "followup_pending", "review_items"} <= produced  # fmt: skip
    for key in ("migration.adapter", "migration.state", "migration.step", "migration.media_mode",
                "migration.automation_policy", "migration.match_rate", "migration.review_items",
                "migration.rollback_available", "migration.storage_permits", "migration.followup_pending"):  # fmt: skip
        assert key in fields.FIELDS, key
    states = {value for value, _ in fields.FIELDS["migration.state"].options or ()}
    assert {"ready", "running", "completed", "completed_with_errors", "rolled_back"} <= states
    policies = {value for value, _ in fields.FIELDS["migration.automation_policy"].options or ()}
    assert policies == {"suppress", "defer", "allow_selected", "allow_all"}
    adapters = {value for value, _ in fields.FIELDS["migration.adapter"].options or ()}
    assert {"plex", "lidarr", "files"} <= adapters
