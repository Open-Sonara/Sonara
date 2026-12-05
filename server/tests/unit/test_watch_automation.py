"""Sonara Watch (Phase 37, WP): the pure parts of monitoring profiles (the new keys, Watch's names for existing ones,
the per-type actions map, the officials), Flow's release fields and Watch actions (registered, checked), Rewind's
hidden Watch cards, and the eleven official Watch workflow templates against this server's node catalogue."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from sonara.core.errors import ValidationFailed
from sonara.services.collections import definitions, monitoring, profiles
from sonara.services.collections.monitoring import Setting
from sonara.services.flow import fields
from sonara.services.flow import nodes as flow_nodes
from sonara.services.flow.nodes import triggers
from sonara.services.settings import CollectionSettings
from sonara.services.watch import compositions, insights
from sonara.services.watch import profiles as watch_profiles


def _settings(**values: Any) -> dict[str, Setting]:
    return {key: Setting(value, "profile") for key, value in values.items()}


# --- profile keys ------------------------------------------------------------------------------------------------


def test_action_types_cover_every_release_and_version_type() -> None:
    assert set(definitions.RELEASE_WORDS) <= set(watch_profiles.RELEASE_ACTION_TYPES)
    assert set(compositions.VERSION_TYPES) <= {*watch_profiles.RELEASE_ACTION_TYPES,
                                               *watch_profiles.VERSION_ACTION_TYPES}  # fmt: skip
    assert watch_profiles.ACTION_TYPES[0] == "default"
    assert len(set(watch_profiles.ACTION_TYPES)) == len(watch_profiles.ACTION_TYPES)


def test_watch_profile_keys_validate_and_old_profiles_stay_valid() -> None:
    data = profiles.validate_settings({
        "actions": {"album": "auto", "single": "ask", "cover": "wishlist", "default": "notify"},
        "reminders": True, "reminder_offsets": [7, 1, 0], "video_policy": "wishlist", "video_kinds": ["official"],
        "collaboration_roles": ["featured"], "regions": ["GB", "US"], "refresh_priority": 10,
        "playlist_behaviour": ["notify"],
    })  # fmt: skip
    assert data["actions"] == {"album": "auto", "cover": "wishlist", "default": "notify", "single": "ask"}
    assert data["reminder_offsets"] == [7, 1, 0]
    # an old profile (Phase 35 keys only) still validates unchanged
    old = {"mode": "full", "release_types": ["album", "ep"], "acquisition_mode": "ask", "notify": True}
    assert profiles.validate_settings(old) == old
    for bad in ({"actions": {"album": "always"}}, {"actions": {"podcast": "auto"}}, {"reminder_offsets": []},
                {"reminder_offsets": [1, 2, 3, 4, 5, 6]}, {"video_policy": "steal"}, {"video_kinds": ["bootleg"]},
                {"collaboration_roles": ["janitor"]}, {"regions": ["Atlantis"]}, {"refresh_priority": 1000},
                {"playlist_behaviour": ["delete"]}):  # fmt: skip
        with pytest.raises(ValidationFailed):
            profiles.validate_settings(bad)


def test_watch_names_for_existing_keys_are_aliases() -> None:
    data = profiles.validate_settings({"version_types": ["cover"], "version_confidence": 0.9, "max_versions": 5,
                                       "priority": 3, "collaborations": ["remixer"]})  # fmt: skip
    assert data == {"versions": ["cover"], "min_confidence": 0.9, "max_versions_per_composition": 5,
                    "refresh_priority": 3, "collaboration_roles": ["remixer"]}  # fmt: skip
    with pytest.raises(ValidationFailed):  # both names with different values
        profiles.validate_settings({"versions": ["cover"], "version_types": ["remix"]})
    # a portable profile using Watch's names imports under the stored names
    parsed = profiles.parse_portable({"format": profiles.FORMAT, "format_version": 1, "name": "Mine",
                                      "settings": {"version_types": ["nightcore"], "max_versions": 3}})  # fmt: skip
    assert parsed["settings"] == {"versions": ["nightcore"], "max_versions_per_composition": 3}
    assert parsed["ignored"] == []


# --- the actions map ---------------------------------------------------------------------------------------------


def test_action_for_follows_the_map_then_the_types_then_the_mode() -> None:
    eff = _settings(actions={"single": "ask", "cover": "wishlist"}, release_types=["album", "single"],
                    excluded_release_types=["live"], versions=["cover", "remix"], acquisition_mode="auto",
                    video_policy="external")  # fmt: skip
    assert watch_profiles.action_for(eff, "single") == "ask"  # its own action
    assert watch_profiles.action_for(eff, "cover") == "wishlist"
    assert watch_profiles.action_for(eff, "live") == "ignore"  # excluded
    assert watch_profiles.action_for(eff, "ep") == "notify"  # a release type the profile doesn't monitor
    assert watch_profiles.action_for(eff, "nightcore") == "notify"  # a version type it doesn't collect
    assert watch_profiles.action_for(eff, "album") == "auto"  # the acquisition mode
    assert watch_profiles.action_for(eff, "video") == "notify"  # music videos follow video_policy
    eff["actions"] = Setting({"default": "wishlist"}, "profile")
    assert watch_profiles.action_for(eff, "album") == "wishlist"
    eff = _settings(acquisition_mode="suggest")
    assert watch_profiles.action_for(eff, "album") == "notify"
    assert watch_profiles.action_for(_settings(video_policy="acquire"), "video") == "auto"
    assert watch_profiles.action_for({}, "album") == "notify"


def test_release_word() -> None:
    assert watch_profiles.release_word("album", ["live"]) == "live"
    assert (
        watch_profiles.release_word("album", ["Spokenword"]) == "album"
    )  # not a release word: the primary type
    assert watch_profiles.release_word("single", []) == "single"
    assert watch_profiles.release_word(None, None) == "other"
    assert watch_profiles.release_word("weird", None) == "other"


def test_collections_effective_settings_get_the_default_profile_level() -> None:
    eff = monitoring.resolve([("artist", {}), ("profile", {}), ("default_profile", {"acquisition_mode": "suggest"}),
                              ("library", {"acquisition_mode": "ask"}),
                              ("server", monitoring.server_level(CollectionSettings()))],
                             CollectionSettings())  # fmt: skip
    assert (eff["acquisition_mode"].value, eff["acquisition_mode"].source) == ("suggest", "default_profile")


# --- officials ---------------------------------------------------------------------------------------------------


def test_official_profiles_cover_the_spec_and_stay_conservative() -> None:
    names = {name for name, _, _ in profiles.OFFICIAL.values()}
    for spec_name in ("Casual Listener", "Release Day Collector", "Flexible Audiophile", "Discography Collector",
                      "Nightcore Enthusiast", "Music Video Collector", "Independent Music Explorer",
                      "Minimal Storage Listener", "Hybrid Cloud Listener"):  # fmt: skip
        assert spec_name in names, spec_name
    for key, (_, description, data) in profiles.OFFICIAL.items():
        assert profiles.validate_settings(data), key
        assert description and description.endswith("."), key
        assert not profiles._beyond(CollectionSettings(), data), key
    # of the new officials only Release Day Collector acquires on its own (Phase 35's Album Collector and
    # Completionist already did)
    automatic = {k for k, (_, _, d) in profiles.OFFICIAL.items()
                 if d.get("acquisition_mode") == "auto" or "auto" in (d.get("actions") or {}).values()}  # fmt: skip
    assert automatic <= {"release_day_collector", "album_collector", "completionist"}
    assert profiles.OFFICIAL["cloud_streaming"][2]["acquisition_mode"] == "wishlist"
    assert profiles.OFFICIAL["music_video_collector"][2]["video_policy"] == "acquire"
    assert profiles.OFFICIAL["nightcore_enthusiast"][2]["versions"] == ["cover", "nightcore"]


# --- Flow --------------------------------------------------------------------------------------------------------


WATCH_ACTIONS = ("action.watch.follow_artist", "action.watch.monitor_release", "action.watch.monitor_composition",
                 "action.watch.create_search", "action.watch.refresh", "action.watch.apply_profile",
                 "action.watch.pause", "action.watch.resume", "action.watch.create_reminder",
                 "action.watch.discovery_wishlist", "action.watch.report")  # fmt: skip


def test_watch_actions_are_registered_with_permissions() -> None:
    for type_name in WATCH_ACTIONS:
        found = flow_nodes.get(type_name)
        assert found is not None, type_name
        assert found.permission in ("library.stream", "collections.use"), type_name
        assert found.group == "Watch" and found.description, type_name
    for type_name in ("action.collection.monitor_artist", "action.collection.set_profile",
                      "action.collection.acquire", "action.quality.analyze", "action.notify.in_app",
                      "action.notify.request_review", "action.playlist.add_track"):  # fmt: skip
        assert flow_nodes.get(type_name) is not None, type_name


def test_watch_action_checks() -> None:
    follow = flow_nodes.get("action.watch.follow_artist")
    assert follow is not None
    assert ("monitor", "Follow, monitor, or both.") in follow.check(
        {"follow": False, "monitor": False}, "personal"
    )
    search = flow_nodes.get("action.watch.create_search")
    assert search is not None
    assert any(k == "filters" for k, _ in search.check({"name": "x", "filters": "{nope"}, "personal"))
    assert any(k == "filters" for k, _ in search.check({"name": "x", "filters": "{}"}, "personal"))
    assert not any(k == "filters" for k, _ in search.check({"name": "x", "filters": '{"genre": "jazz"}'},
                                                           "personal"))  # fmt: skip
    reminder = flow_nodes.get("action.watch.create_reminder")
    assert reminder is not None
    for bad in ("7, x", "400", "1,2,3,4,5,6"):
        assert any(k == "offsets" for k, _ in reminder.check({"offsets": bad}, "personal")), bad
    assert not any(k == "offsets" for k, _ in reminder.check({"offsets": "7, 1, 0"}, "personal"))


def test_release_fields_and_entities() -> None:
    for key in ("artist.followed", "release.type", "release.lifecycle", "release.release_date",
                "release.date_precision", "release.date_confidence", "release.days_until", "release.confirmed",
                "release.upcoming", "release.available", "release.in_library", "release.followed",
                "release.monitored", "release.genres", "monitoring_target.kind", "discovery.confidence"):  # fmt: skip
        assert key in fields.FIELDS, key
    precision = fields.FIELDS["release.date_precision"]
    assert {value for value, _ in precision.options or ()} >= {"day", "month", "year"}
    assert "release" in triggers.ENTITY_PRODUCES and "monitoring_target" in triggers.ENTITY_PRODUCES
    # values nothing sets (an unavailable or archived lifecycle, a window, an official date) aren't offered as choices
    for key, name in (("release.lifecycle", "lifecycle"), ("release.date_precision", "precision"),
                      ("release.date_confidence", "confidence")):  # fmt: skip
        offered = {value for value, _ in fields.FIELDS[key].options or ()}
        assert offered and not offered & set(fields.NEVER_SET[name]), key
    assert {"cancelled", "withdrawn", "delayed"} <= {
        v for v, _ in fields.FIELDS["release.lifecycle"].options or ()
    }


def test_watch_descriptions_say_what_the_code_does() -> None:
    from sonara.services.watch import collaborations, searches

    # the collaboration trigger names every role a credit watch can follow (built from ROLES)
    collab = triggers.EVENTS["watch.collaboration_discovered"].description
    assert all(role in collab for role in collaborations.ROLES)
    # unfollowing no longer stops monitoring
    assert "unfollowed" not in triggers.EVENTS["artist.monitoring_disabled"].description
    # "Create discovery search": the filters it lists are the API's, and its example is a valid search
    node = flow_nodes.get("action.watch.create_search")
    assert node is not None
    for key in searches.FILTERS:
        assert (key in node.description) == (key != "composer"), key
    spec = next(f for f in node.fields if f.key == "filters")
    example = json.loads(spec.placeholder or "{}")
    assert searches.validate_filters(example)["genre"] == "synthwave"
    with pytest.raises(ValidationFailed):
        searches.validate_filters({"genre": "synthwave", "types": ["album"]})


# --- Rewind ------------------------------------------------------------------------------------------------------


def test_rewind_cards_can_be_hidden_per_card() -> None:
    section = {"discovery": [{"type": "watch_artists_followed", "count": 2},
                             {"type": "watch_releases_discovered", "count": 4}],
               "acquisition": [], "playback": [{"type": "watch_release_to_listen", "median_days": 1}]}  # fmt: skip
    hidden = insights.without(section, {"watch_releases_discovered", "watch_release_to_listen"})
    assert hidden == {"discovery": [{"type": "watch_artists_followed", "count": 2}], "acquisition": [],
                      "playback": []}  # fmt: skip
    assert insights.without(None, {"x"}) is None
    assert set(insights.CARDS) == {
        *insights.DISCOVERY_CARDS,
        *insights.ACQUISITION_CARDS,
        *insights.PLAYBACK_CARDS,
    }
    assert "collection_artists_monitored" not in insights.CARDS  # Collections' card, not repeated


# --- the official Watch workflow templates -----------------------------------------------------------------------

WATCH_TEMPLATES = ("new-release-day", "release-radar", "monitor-favorite-artists", "upcoming-release-reminder",
                   "automatic-discography-completion", "flexible-lossless-collection", "hybrid-cloud-collection",
                   "discover-new-covers", "missing-music-video-collection", "weekly-collection-report",
                   "collection-budget-protection")  # fmt: skip


def _templates_dir() -> Path | None:
    given = os.environ.get("SONARA_TEMPLATES_DIR")
    found = Path(given) if given else Path(__file__).resolve().parents[4] / "sonara-templates"
    return found / "workflows" if (found / "workflows").is_dir() else None


def test_the_eleven_watch_templates_import_on_this_server(monkeypatch: pytest.MonkeyPatch,
                                                          capsys: pytest.CaptureFixture[str]) -> None:  # fmt: skip
    """The eleven §53.41 workflows (sonara-templates, next to this repository or ``SONARA_TEMPLATES_DIR``) parse,
    their node types and settings check against this server's catalogue, and the new ones ask for 1.9.0. The
    version is monkeypatched (WX12) until the release bumps it."""
    folder = _templates_dir()
    if folder is None:
        pytest.skip("sonara-templates isn't checked out next to this repository")
    from sonara.services.flow import portable

    monkeypatch.setattr(portable, "__version__", "1.9.0")
    paths = [str(folder / f"{name}.sonara-flow.json") for name in WATCH_TEMPLATES]
    failed = portable.check_files(paths)
    out = capsys.readouterr().out
    assert failed == 0, out
    for path in paths:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        assert portable.mf.parse_version(data["min_sonara"]) <= portable.mf.parse_version("1.9.0")
        assert data["author"] and data["version"]
    for name in ("release-radar", "upcoming-release-reminder", "discover-new-covers"):
        data = json.loads((folder / f"{name}.sonara-flow.json").read_text(encoding="utf-8"))
        assert data["min_sonara"] == "1.9.0", name
