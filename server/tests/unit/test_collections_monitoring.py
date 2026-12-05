"""Sonara Collections (Phase 35, B2): the pure parts of monitoring — inheritance with sources and mode presets,
acquisition limits, release types and dates, exclusion rules, profile settings and portable files, digest text."""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from typing import Any

import pytest

from sonara.core.errors import ValidationFailed
from sonara.services.collections import digest, exclusions, monitoring, profiles, refresh
from sonara.services.collections.exclusions import Item
from sonara.services.settings import CollectionSettings


def _levels(artist: dict[str, Any] | None = None, profile: dict[str, Any] | None = None,
            library: dict[str, Any] | None = None, cfg: CollectionSettings | None = None) -> Any:  # fmt: skip
    cfg = cfg or CollectionSettings()
    levels = [("artist", artist or {}), ("profile", profile or {}), ("library", library or {}),
              ("server", monitoring.server_level(cfg))]  # fmt: skip
    return monitoring.resolve(levels, cfg)


class _User:
    def __init__(self, *perms: str) -> None:
        self.perms = set(perms)

    def has_permission(self, perm: str) -> bool:
        return perm in self.perms


def test_server_defaults_with_sources() -> None:
    eff = _levels()
    assert (eff["mode"].value, eff["mode"].source) == ("full", "server")
    # the mode presets the toggles; the server's own toggles only count for "custom"
    assert (eff["existing"].value, eff["existing"].source) == (True, "mode")
    assert (eff["future"].value, eff["alternatives"].value, eff["videos"].value) == (True, False, False)
    assert (eff["release_types"].value, eff["release_types"].source) == (["album", "ep"], "server")
    assert (eff["acquisition_mode"].value, eff["notify"].value) == ("disabled", True)
    assert (eff["refresh_interval_hours"].value, eff["refresh_interval_hours"].source) == (168, "server")
    custom = CollectionSettings(monitoring_defaults={"mode": "custom", "existing": False, "videos": True})
    eff = _levels(cfg=custom)
    assert (eff["existing"].value, eff["existing"].source) == (False, "server")
    assert eff["videos"].value is True


def test_each_setting_comes_from_the_most_specific_level() -> None:
    eff = _levels(artist={"notify": False}, profile={"acquisition_mode": "suggest", "release_types": ["album"]},
                  library={"mode": "existing", "release_types": ["album", "single"]})  # fmt: skip
    assert (eff["notify"].value, eff["notify"].source) == (False, "artist")
    assert (eff["acquisition_mode"].value, eff["acquisition_mode"].source) == ("suggest", "profile")
    assert (eff["release_types"].value, eff["release_types"].source) == (["album"], "profile")
    assert (eff["mode"].value, eff["mode"].source) == ("existing", "library")
    assert (eff["future"].value, eff["future"].source) == (False, "mode")


def test_a_toggle_against_the_mode_makes_it_custom() -> None:
    eff = _levels(artist={"alternatives": True}, profile={"mode": "full"})
    assert (eff["mode"].value, eff["mode"].source) == ("custom", "artist")
    assert (eff["alternatives"].value, eff["alternatives"].source) == (True, "artist")
    assert (eff["existing"].value, eff["existing"].source) == (True, "mode")
    # a less specific level's toggle doesn't override a more specific mode
    eff = _levels(artist={"mode": "future"}, library={"existing": True})
    assert (eff["mode"].value, eff["existing"].value, eff["existing"].source) == ("future", False, "mode")
    # studio presets the release types; asking for EPs too makes it custom
    eff = _levels(artist={"mode": "studio"})
    assert (eff["release_types"].value, eff["release_types"].source) == (["album"], "mode")
    eff = _levels(artist={"mode": "studio", "release_types": ["album", "ep"]})
    assert eff["mode"].value == "custom" and eff["release_types"].value == ["album", "ep"]


def test_profiles_never_refresh_more_often_than_the_server() -> None:
    eff = _levels(profile={"refresh_interval_hours": 24})
    setting = eff["refresh_interval_hours"]
    assert (setting.value, setting.source, setting.limited) == (168, "profile", "server_interval")
    assert _levels(profile={"refresh_interval_hours": 336})["refresh_interval_hours"].value == 336


@pytest.mark.parametrize(("mode", "wanted", "perms", "auto_on", "expected", "why"), [
    ("manual", "auto", ("acquisition.request",), True, "suggest", "manual_mode"),
    ("full", "auto", (), True, "wishlist", "acquisition_permission"),
    ("full", "ask", (), True, "wishlist", "acquisition_permission"),
    ("full", "auto", ("acquisition.request",), False, "ask", "auto_acquire_disabled"),
    ("full", "auto", ("acquisition.request",), True, "auto", None),
    ("full", "wishlist", (), False, "wishlist", None),
])  # fmt: skip
def test_acquisition_never_exceeds_what_the_person_may_do(mode: str, wanted: str, perms: tuple[str, ...],
                                                          auto_on: bool, expected: str, why: str | None) -> None:  # fmt: skip
    cfg = CollectionSettings(auto_acquire_enabled=auto_on)
    eff = _levels(artist={"mode": mode, "acquisition_mode": wanted}, cfg=cfg)
    monitoring.limit_acquisition(_User(*perms), cfg, eff)  # type: ignore[arg-type]
    assert (eff["acquisition_mode"].value, eff["acquisition_mode"].limited) == (expected, why)


def test_modes_fit_kinds() -> None:
    assert "selected" not in monitoring.modes_for("artist") and "studio" in monitoring.modes_for("artist")
    assert monitoring.modes_for("release_group") == ("manual", "selected", "full", "completionist", "custom")
    assert "existing" not in monitoring.modes_for("recording_set")


def test_release_types_and_dates() -> None:
    fits = refresh.release_type_fits
    assert fits("album", [], ["album", "ep"]) and fits("ep", [], ["album", "ep"])
    assert not fits("album", ["live"], ["album", "ep"])  # live albums need "live"
    assert fits("album", ["live"], ["album", "live"]) and fits("album", ["live"], ["live"])
    assert not fits("single", [], ["album"]) and not fits("album", [], ["live"])
    assert fits(None, ["compilation"], [])  # nothing chosen: everything
    today = "2026-12-04"
    upcoming = [refresh.is_upcoming(v, today) for v in ("2027", "2026", "2026-12", "2027-01", "2026-12-05",
                                                        "2026-12-04", None)]  # fmt: skip
    # a month or a year is still to come until it has ended (WC11), whatever its first day
    assert upcoming == [True, True, True, True, True, False, False]


def test_exclusion_rules_validate() -> None:
    clean = exclusions.clean({"presets": ["karaoke", "bootlegs", "karaoke"], "genres": [" Rock ", "rock"],
                              "rules": {"all": [{"field": "release_year", "op": "lt", "value": 2000}]}})  # fmt: skip
    assert clean["presets"] == ["bootlegs", "karaoke"] and clean["genres"] == ["Rock", "rock"]
    assert exclusions.clean({}) == {}
    for bad in ({"presets": ["nope"]}, {"rules": {"field": "bitrate", "op": "eq", "value": 1}},
                {"rules": {"field": "release_year", "op": "contains", "value": 1}},
                {"rules": {"field": "release_year", "op": "lt", "value": "x"}}, {"unknown": 1}, []):  # fmt: skip
        with pytest.raises(ValueError, match=r"."):
            exclusions.clean(bad)
    deep: dict[str, Any] = {"field": "title", "op": "eq", "value": "x"}
    for _ in range(12):
        deep = {"not": deep}
    assert exclusions.validate_conditions(deep)
    assert {f["id"] for f in exclusions.field_catalogue()} >= {"release_year", "release_country", "release_language",
                                                              "release_status", "release_type", "duration_s",
                                                              "version", "genre", "tag"}  # fmt: skip


def _reason(item: Item, **rules: Any) -> str | None:
    return exclusions.reason_for(item, [exclusions.Rules.model_validate(rules)], {"preferred_language": "en"})


def test_exclusion_presets_lists_and_trees() -> None:
    assert _reason(Item(versions={"karaoke"}), presets=["karaoke"]) == "preset:karaoke"
    assert _reason(Item(status="bootleg"), presets=["unofficial"]) == "preset:unofficial"
    assert _reason(Item(status="official"), presets=["unofficial", "bootlegs"]) is None
    assert _reason(Item(secondary_types=["compilation"]), presets=["compilation_appearances"]) is not None
    assert _reason(Item(media_kind="video"), presets=["music_videos"]) == "preset:music_videos"
    assert _reason(Item(edition_kinds=["regional"]), presets=["regional_duplicates"]) is not None
    assert _reason(Item(edition_kinds=["regional"], preferred=True), presets=["regional_duplicates"]) is None
    assert _reason(Item(language="de"), presets=["alternative_language"]) == "preset:alternative_language"
    assert _reason(Item(title="Track Commentary"), presets=["commentary"]) == "preset:commentary"
    artist = uuid.uuid4()
    assert _reason(Item(artist_id=str(artist)), artist_ids=[artist]) == "artist"
    assert _reason(Item(genres=["Rock"]), genres=["rock"]) == "genre"
    assert _reason(Item(tags=["Skip"]), tags=["skip"]) == "tag"
    tree = {"any": [{"field": "release_year", "op": "lt", "value": 2000},
                    {"field": "release_status", "op": "in", "value": ["promotion"]}]}  # fmt: skip
    assert _reason(Item(release_year=1999), rules=tree) == "rule"
    assert _reason(Item(release_year=2010, status="promotion"), rules=tree) == "rule"
    assert _reason(Item(release_year=2010, status="official"), rules=tree) is None
    assert _reason(Item(duration_s=30), rules={"field": "duration_s", "op": "lt", "value": 60}) == "rule"
    assert (
        _reason(Item(versions={"live"}), rules={"field": "version", "op": "contains", "value": "live"})
        == "rule"
    )


def test_mode_reasons() -> None:
    start = "2026-01-01"
    future = {
        "started": start,
        "existing": False,
        "future": True,
        "alternatives": True,
        "videos": True,
        "bonus": True,
    }
    assert exclusions.mode_reason(Item(release_date="2025-05-01"), future) == "mode:existing_releases_off"
    assert exclusions.mode_reason(Item(release_date="2026-03-01"), future) is None
    assert exclusions.mode_reason(Item(release_date="2026"), future) == "mode:existing_releases_off"
    existing = {**future, "existing": True, "future": False}
    assert exclusions.mode_reason(Item(release_date="2026-03-01"), existing) == "mode:future_releases_off"
    full = {**future, "existing": True}
    assert (
        exclusions.mode_reason(Item(secondary_types=["live"]), {**full, "studio": True})
        == "mode:not_a_studio_album"
    )
    assert exclusions.mode_reason(Item(bonus=True), {**full, "bonus": False}) == "mode:bonus_track"
    assert exclusions.mode_reason(Item(bonus=True, preferred=True), {**full, "bonus": False}) is None
    assert (
        exclusions.mode_reason(Item(versions={"acoustic"}), {**full, "alternatives": False})
        == "mode:alternative_recording"
    )
    assert exclusions.mode_reason(Item(versions={"remastered"}), {**full, "alternatives": False}) is None
    assert exclusions.mode_reason(Item(media_kind="video"), {**full, "videos": False}) == "mode:videos_off"
    later = (date.today() + timedelta(days=30)).isoformat()
    assert exclusions.mode_reason(Item(release_date=later), full) == "mode:not_released_yet"
    assert exclusions.mode_reason(Item(release_date="1990"), {}) is None  # not monitored: no mode rules


def test_profile_settings_and_server_limits() -> None:
    data = profiles.validate_settings(
        {"mode": "studio", "release_types": ["ep", "album", "album"], "versions": []}
    )
    assert data == {"mode": "studio", "release_types": ["album", "ep"]}
    for bad in ({"colour": "red"}, {"acquisition_mode": "always"}, {"exclusions": {"presets": ["nope"]}},
                {"min_confidence": 2}, {"events": {"nope": True}}, {"storage": {"secret_key": "x"}}):  # fmt: skip
        with pytest.raises(ValidationFailed):
            profiles.validate_settings(bad)
    beyond = profiles._beyond(CollectionSettings(), {"max_acquisitions_per_week": 1000, "min_confidence": 0.6,
                                                     "refresh_interval_hours": 24, "max_versions_per_composition": 40,
                                                     "max_storage_gb": 100})  # fmt: skip
    assert {k for k, _, _ in beyond} == {"max_acquisitions_per_week", "min_confidence", "refresh_interval_hours",
                                         "max_versions_per_composition", "max_storage_gb"}  # fmt: skip
    assert not profiles._beyond(
        CollectionSettings(max_storage_gb=0), {"max_storage_gb": 100}
    )  # 0: no extra limit


def test_portable_profiles_carry_no_server_ids() -> None:
    data, stripped = profiles._portable_settings({
        "storage": {"location_id": str(uuid.uuid4()), "replicate": True},
        "exclusions": {"artist_ids": [str(uuid.uuid4())], "presets": ["karaoke"]}})  # fmt: skip
    assert data == {"storage": {"replicate": True}, "exclusions": {"presets": ["karaoke"]}}
    assert {s["field"] for s in stripped} == {"storage.location_id", "exclusions.artist_ids"}
    good = {
        "format": profiles.FORMAT,
        "format_version": 1,
        "name": "Mine",
        "settings": {"mode": "full", "shiny": 1},
    }
    parsed = profiles.parse_portable(good)
    assert parsed["settings"] == {"mode": "full"} and parsed["ignored"] == ["shiny"]
    for bad in ({**good, "format": "sonara-flow"}, {**good, "format_version": 2}, {**good, "name": ""},
                {**good, "settings": {"mode": "always"}}, "text", {**good, "min_sonara": "99.0.0"}):  # fmt: skip
        with pytest.raises(ValidationFailed):
            profiles.parse_portable(bad)


def test_official_profiles_are_valid_and_honest() -> None:
    assert list(profiles.OFFICIAL) == ["casual_listener", "release_day_collector", "audiophile",
                                       "discography_collector", "nightcore_enthusiast", "music_video_collector",
                                       "independent_explorer", "minimal_storage", "cloud_streaming",
                                       "album_collector", "completionist"]  # fmt: skip
    for _, _description, data in profiles.OFFICIAL.values():
        assert profiles.validate_settings(data)
        assert "password" not in str(data) and "location_id" not in str(data)
    # Phase 36: Audiophile's quality is Sonara Quality's Flexible Audiophile profile (no "future phase" left)
    assert "future phase" not in profiles.OFFICIAL["audiophile"][1]
    assert profiles.OFFICIAL["audiophile"][2]["quality"]["profile_key"] == "flexible_audiophile"
    assert profiles.OFFICIAL["minimal_storage"][2]["quality"] == {"profile_key": "storage_efficient"}
    assert not profiles._beyond(CollectionSettings(), profiles.OFFICIAL["completionist"][2])


def test_digest_text_and_events() -> None:
    assert digest.text({"missing_found": 2, "album_completed": 1}) == (
        "2 missing recordings found · 1 album completed"
    )
    # release and monitoring events are Sonara Watch's digest's since Phase 37 (WX29): not counted here, and
    # notifications about them (or anything else this digest doesn't count) are never held for it (QD14)
    assert (
        digest.text({"acquisition_failed": 1, "monitoring_started": 3, "new_release": 2})
        == "1 acquisition failed"
    )
    assert digest.WATCH_EVENTS.isdisjoint(digest.SUMMARIZED) and digest.SUMMARIZED <= digest.EVENT_KEYS
    assert digest.summarizes({"event": "acquisition_completed"}) and not digest.summarizes(
        {"event": "new_release"}
    )
    assert not digest.summarizes({"event": "approval_required"}) and not digest.summarizes(None)
    assert len(digest.EVENTS) == len(digest.EVENT_KEYS) == 14  # people still choose each of them
