"""Sonara Watch (Phase 37) foundation without a database: plain text from external sources, the clock seam, event
payload guards and registrations, history actions, settings and preferences validation, the frozen vocabularies,
the module manifest's ``watch_targets``, API key scopes, item keys, the stubs' contract and the registries every
builder relies on."""

from __future__ import annotations

import importlib.util
import uuid
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, get_args

import pytest
from pydantic import ValidationError

from sonara.core.errors import ValidationFailed
from sonara.core.text import ELLIPSIS, plain_text
from sonara.services.settings import WatchSettings
from sonara.services.watch import clock, preferences, types
from sonara.services.watch import events as watch_events
from sonara.services.watch import history as watch_history
from sonara.services.watch.base import NotSupported, not_built

MIGRATION = Path(__file__).resolve().parents[2] / "migrations" / "versions" / "20261220_0069_watch.py"


def _migration() -> Any:
    spec = importlib.util.spec_from_file_location("migration_0069", MIGRATION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --- core/text.plain_text -----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, ""),
        ("  New   album\n\tannounced  ", "New album announced"),
        ("<p>Out <b>May 2</b></p><p>Pre-save now</p>", "Out May 2 Pre-save now"),
        ("<script>alert(1)</script>Safe<style>p{}</style>", "Safe"),
        ("<svg><text>hidden</text></svg>A<iframe src=x>frame</iframe>B", "AB"),
        ("Tom &amp; Jerry &lt;3 &#x27;live&#x27;", "Tom & Jerry <3 'live'"),
        ("&amp;lt;b&amp;gt;", "&lt;b&gt;"),  # references decoded once, never twice
        ("Rock‮evil​⁦x⁩", "Rockevilx"),  # bidi overrides and zero-width characters go
        ("a\x00b\x07c", "a b c"),  # control characters become spaces
        ("<a href='javascript:alert(1)'>link</a> text", "link text"),
        ("<p>unclosed <b>tags", "unclosed tags"),
        (12345, "12345"),
    ],
)  # fmt: skip
def test_plain_text_strips_markup_and_invisible_characters(raw: object, expected: str) -> None:
    assert plain_text(raw, 200) == expected


def test_plain_text_caps_the_length() -> None:
    assert plain_text("x" * 50, 10) == "x" * 9 + ELLIPSIS
    assert len(plain_text("word " * 100, 20)) == 20
    assert plain_text("abc", 1) == "a"
    with pytest.raises(ValueError, match="max_len"):
        plain_text("abc", 0)


# --- the clock seam -----------------------------------------------------------------------------------------------


def test_clock_is_one_patchable_seam(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = datetime(2026, 12, 31, 23, 30, tzinfo=UTC)
    monkeypatch.setattr(clock, "now", lambda: fixed)
    assert clock.today_utc() == date(2026, 12, 31)
    # a release stated in Tokyo is already out on January 1st; one without a zone follows UTC
    assert clock.release_today(SimpleNamespace(release_timezone="Asia/Tokyo")) == date(2027, 1, 1)  # type: ignore[arg-type]
    assert clock.release_today(SimpleNamespace(release_timezone=None)) == date(2026, 12, 31)  # type: ignore[arg-type]
    assert clock.release_today(SimpleNamespace(release_timezone="Not/AZone")) == date(2026, 12, 31)  # type: ignore[arg-type]
    assert clock.in_zone(datetime(2026, 6, 1, 12), "America/New_York").hour == 8  # naive = UTC
    assert clock.zone(None) is UTC and clock.zone("") is UTC
    assert clock.zone_for(None, None) is UTC  # type: ignore[arg-type]
    # the announce step (moved from refresh) reads the same seam
    from sonara.services.collections import announce

    assert announce.clock is clock


# --- events -------------------------------------------------------------------------------------------------------


def test_event_payloads_refuse_paths_secrets_and_listening_and_cap_id_lists() -> None:
    group = uuid.uuid4()
    data = watch_events.clean({"release_group_id": group, "date": date(2026, 5, 1),
                               "release_group_ids": [uuid.uuid4() for _ in range(150)]})  # fmt: skip
    assert data["release_group_id"] == str(group) and data["date"] == "2026-05-01"
    assert len(data["release_group_ids"]) == watch_events.MAX_IDS and data["count"] == 150
    for key in ("path", "feed_url", "token", "api_secret", "password", "listening", "play_count", "history"):
        with pytest.raises(ValueError, match="never carry"):
            watch_events.clean({key: "x"})
    with pytest.raises(ValueError, match="unknown watch system event"):
        watch_events.emit_system(None, "watch.release_due", {})  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="unknown watch user event"):
        watch_events.emit_user(None, "watch.release_delayed", uuid.uuid4(), {})  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="unknown watch real-time event"):
        watch_events.publish(None, [uuid.uuid4()], "watch.made_up", {})  # type: ignore[arg-type]


def test_watch_events_are_registered_everywhere() -> None:
    from sonara.api.events_api import CHANNEL_PERMISSIONS
    from sonara.services import events as realtime
    from sonara.services import hooks
    from sonara.services.flow.nodes.triggers import EVENTS
    from sonara.services.modules.manifest import HOOK_EVENTS

    assert not set(watch_events.SYSTEM) & set(watch_events.USER)
    for event in watch_events.SYSTEM:
        assert HOOK_EVENTS[event] == ("system", "library:read"), event
        assert hooks.EVENT_PERMISSIONS[event] == ("collections.use",), event
    for event in watch_events.USER:
        assert HOOK_EVENTS[event] == ("user", "library:read"), event
        assert event not in hooks.EVENT_PERMISSIONS, event
    for event in (*watch_events.SYSTEM, *watch_events.USER):
        info = EVENTS[event]
        assert info.group == "Watch" and info.label and info.description, event
        assert "job_id" not in info.payload, event
        assert not any(k.endswith(("_path", "_url")) or k in ("path", "url") for k in info.payload), event
    assert {e for e in HOOK_EVENTS if e.startswith("watch.")} == {*watch_events.SYSTEM, *watch_events.USER}
    for event in watch_events.REALTIME:
        assert event in realtime.TYPES, event
    assert realtime.CHANNEL_SCOPES["watch"] == "library:read"
    assert CHANNEL_PERMISSIONS["watch"] == "library.stream"


# --- history ------------------------------------------------------------------------------------------------------


def test_history_actions_have_labels_and_refuse_private_details() -> None:
    from sonara.services.collections.history import LABELS

    assert len(set(watch_history.ACTIONS)) == len(watch_history.ACTIONS)
    assert [a for a in watch_history.ACTIONS if a not in LABELS] == []
    with pytest.raises(ValueError, match="unknown watch history action"):
        watch_history.record(None, "made_up", user_id=None)  # type: ignore[arg-type]
    for key in ("url", "feed_url", "path", "token", "listening", "plays"):
        with pytest.raises(ValueError, match="never stores"):
            watch_history.record(None, "followed", user_id=uuid.uuid4(), details={key: "x"})  # type: ignore[arg-type]


# --- settings and preferences -------------------------------------------------------------------------------------


def test_watch_settings_defaults_keep_everything_automatic_off_or_bounded() -> None:
    cfg = WatchSettings()
    assert cfg.provider_requests_per_day == {"deezer": 2000, "listenbrainz": 24, "musicbrainz": 2000}
    assert cfg.release_retry_hours == [1, 6, 24, 72] and cfg.reminder_offsets_days == [7, 1, 0]
    assert (
        cfg.interval_due_hours
        <= cfg.interval_near_hours
        <= cfg.interval_far_hours
        <= cfg.interval_inactive_hours
    )
    assert cfg.digest_frequency == "daily" and cfg.calendar_feeds_enabled
    assert WatchSettings(reminder_offsets_days=[0, 7, 1, 7]).reminder_offsets_days == [7, 1, 0]


@pytest.mark.parametrize(
    "change",
    [
        {"provider_requests_per_day": {"Music Brainz": 10}},
        {"provider_requests_per_day": {"musicbrainz": -1}},
        {"release_retry_hours": [24, 6]},
        {"release_retry_hours": [1, 1]},
        {"release_retry_hours": []},
        {"interval_due_hours": 30, "interval_near_hours": 24},
        {"interval_far_hours": 24 * 30, "interval_inactive_hours": 24 * 14},
        {"backoff_min_minutes": 24 * 60, "backoff_max_hours": 1},
        {"reminder_offsets_days": [400]},
        {"batch_detection_days": 91},
        {"search_min_interval_hours": 1},
        {"digest_frequency": "hourly"},
        {"made_up": 1},
    ],
)  # fmt: skip
def test_watch_settings_refuse_inconsistent_values(change: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        WatchSettings.model_validate(change)


def test_preferences_validate_and_normalize() -> None:
    prefs = preferences.WatchPreferences.model_validate(
        {"regions": ["us", " GB", "US"], "languages": ["EN", "jpn"], "reminder_offsets": [0, 3, 3, 14],
         "generated_playlists": {"release_radar": True}, "relevance_weights": {"genres": 2.5},
         "events": {"reminder": False}, "quiet_hours": {"enabled": True, "start": "23:00", "end": "06:30"}})  # fmt: skip
    assert prefs.regions == ["US", "GB"] and prefs.languages == ["en", "jpn"]
    assert prefs.reminder_offsets == [14, 3, 0]
    assert preferences.wants(prefs, "reminder") is False and preferences.wants(prefs, "discovery") is True
    defaults = preferences.WatchPreferences()
    assert (
        defaults.default_sort == "chronological" and defaults.personalization and not defaults.radar.enabled
    )
    for bad in ({"regions": ["USA"]}, {"languages": ["english"]}, {"reminder_offsets": [366]},
                {"generated_playlists": {"made_up": True}}, {"relevance_weights": {"popularity": 1}},
                {"relevance_weights": {"genres": 9}}, {"events": {"made_up": False}},
                {"quiet_hours": {"start": "25:00"}}, {"radar": {"size": 5}}, {"default_sort": "random"},
                {"made_up": 1}):  # fmt: skip
        with pytest.raises(ValidationError):
            preferences.WatchPreferences.model_validate(bad)


def test_stored_preferences_fall_back_field_by_field() -> None:
    loaded = preferences._load({"regions": ["NOT A REGION"], "personalization": False, "gone": 1,
                                "radar": {"enabled": True}})  # fmt: skip
    assert loaded.regions == [] and loaded.personalization is False and loaded.radar.enabled is True
    assert preferences._load(None) == preferences.WatchPreferences()
    assert preferences._load(["not", "a", "dict"]) == preferences.WatchPreferences()


def test_quiet_hours_in_the_persons_time_zone(monkeypatch: pytest.MonkeyPatch) -> None:
    from zoneinfo import ZoneInfo

    prefs = preferences.WatchPreferences.model_validate({"quiet_hours": {"enabled": True, "start": "22:00",
                                                                         "end": "07:00"}})  # fmt: skip
    monkeypatch.setattr(preferences, "get", lambda db, user: prefs)
    monkeypatch.setattr(clock, "zone_for", lambda db, user: ZoneInfo("Europe/Berlin"))
    assert preferences.in_quiet_hours(None, uuid.uuid4(), datetime(2026, 7, 1, 21, 30, tzinfo=UTC))  # type: ignore[arg-type]  # 23:30 there
    assert not preferences.in_quiet_hours(None, uuid.uuid4(), datetime(2026, 7, 1, 12, 0, tzinfo=UTC))  # type: ignore[arg-type]
    assert preferences.in_quiet_hours(None, uuid.uuid4(), datetime(2026, 7, 1, 4, 59, tzinfo=UTC))  # type: ignore[arg-type]
    prefs.quiet_hours.end = "22:00"
    assert not preferences.in_quiet_hours(None, uuid.uuid4(), datetime(2026, 7, 1, 21, 30, tzinfo=UTC))  # type: ignore[arg-type]


def test_server_managed_preference_keys() -> None:
    from sonara.api.v1.me import SERVER_MANAGED

    assert {"watch", "quality", "quality_notifications", "collections", "notification_frequency"} <= set(
        SERVER_MANAGED
    )


# --- frozen vocabularies ------------------------------------------------------------------------------------------


def test_vocabularies_match_their_frozen_copies() -> None:
    from sonara.models import collections as collection_models
    from sonara.models import watch as watch_models

    migration = _migration()
    assert collection_models._WATCH_LIFECYCLES == watch_models.LIFECYCLES == migration.LIFECYCLES
    assert collection_models._WATCH_PRECISIONS == watch_models.DATE_PRECISIONS == migration.DATE_PRECISIONS
    assert collection_models._WATCH_CONFIDENCES == watch_models.DATE_CONFIDENCES == migration.DATE_CONFIDENCES
    assert watch_models.TARGET_KINDS == migration.TARGET_KINDS == types.TARGET_KINDS
    assert collection_models.REFERENCE_KINDS == migration.REFERENCE_KINDS
    assert set(watch_models.LIFECYCLES_UPCOMING) < set(watch_models.LIFECYCLES)
    assert {"watch_refresh", "watch_preview", "watch_report"} <= set(collection_models.JOB_KINDS)
    assert set(get_args(types.Lifecycle)) == set(watch_models.LIFECYCLES)


def test_shared_lists_agree() -> None:
    from sonara.services import workspace
    from sonara.services.watch import notify, overview, relevance, targets

    assert tuple(relevance.DEFAULT_WEIGHTS) == preferences.RELEVANCE_FACTORS
    assert set(preferences.LISTENING_FACTORS) <= set(preferences.RELEVANCE_FACTORS)
    assert notify.KINDS == preferences.NOTIFY_EVENTS
    assert tuple(overview.OWNERS) == types.METRICS == workspace.WATCH_WIDGETS
    assert tuple(targets.KIND_MODULES) == types.TARGET_KINDS == tuple(targets.REFERENCE_KINDS)
    for module, function in [entry for entry in overview.OWNERS.values() if entry is not None]:
        assert callable(getattr(importlib.import_module(f"sonara.services.watch.{module}"), function))
    for kind in types.TARGET_KINDS:
        assert callable(targets.preparer(kind)) and callable(targets.executor(kind))
    from sonara.models.collections import REFERENCE_KINDS

    assert set(targets.REFERENCE_KINDS.values()) <= set(REFERENCE_KINDS)
    from sonara.services.watch import inbox

    for module, function in inbox.SOURCES:
        assert callable(getattr(importlib.import_module(f"sonara.services.watch.{module}"), function))


# --- item keys, dedupe keys, dates --------------------------------------------------------------------------------


def test_item_keys_are_stable_and_path_safe() -> None:
    group = uuid.uuid4()
    assert types.item_key("rg", group) == f"rg:{group}"
    assert types.item_key("artist", "name:ac/dc 100%") == "artist:name:ac%2Fdc 100%25"
    with pytest.raises(ValueError, match="unknown item key prefix"):
        types.item_key("made_up", 1)
    with pytest.raises(ValueError, match="200"):
        types.item_key("change", "x" * 200)
    assert [types.date_precision(v) for v in ("2026-05-01", "2026-05", "2026", None, "", "May")] == [
        "day", "month", "year", "unknown", "unknown", "unknown"]  # fmt: skip


def test_change_dedupe_keys_fit_the_column() -> None:
    from sonara.services.watch import changes

    assert changes.dedupe_key("addition", "rg", 1, None) == "addition|rg|1|"
    long = changes.dedupe_key("announcement", "x" * 300)
    assert len(long) <= 200 and long.startswith("announcement|sha256:")
    assert long == changes.dedupe_key("announcement", "x" * 300)
    assert long != changes.dedupe_key("announcement", "y" * 300)


# --- the stubs ----------------------------------------------------------------------------------------------------


def test_unbuilt_parts_answer_not_supported() -> None:
    from sonara.services.collections.base import NotSupported as CollectionsNotSupported
    from sonara.services.watch import calendar, radar, targets

    with pytest.raises(NotSupported) as exc:
        not_built("Something")
    assert exc.value.status_code == 501 and exc.value.code == "not_supported"
    assert isinstance(
        exc.value, CollectionsNotSupported
    )  # passes that tolerate Collections' tolerate Watch's
    # one stub per line, by owner: each builder deletes its own line once that function works
    stubs = [
        lambda: radar.get(None, None),  # type: ignore[arg-type]  # WD
        lambda: targets.run_due(None, None),  # type: ignore[arg-type]  # WS
        lambda: calendar.metrics(None, None),  # type: ignore[arg-type]  # WN
    ]
    for call in stubs:
        with pytest.raises(NotSupported):
            call()


# --- module manifests ---------------------------------------------------------------------------------------------

BASE: dict[str, Any] = {"id": "community.example.labels", "name": "Labels", "version": "1.0.0",
                        "sonara_api_version": "1", "runtime": "container", "entrypoint": "http://labels:8080",
                        "capabilities": ["external_service"], "permissions": ["watch:targets"],
                        "provider": {"capabilities": ["watch_targets", "label_releases"]},
                        "watch_targets": [{"key": "bandcamp_label", "label": "Bandcamp label",
                                           "fields": {"label": {"type": "string", "title": "Label", "required": True}},
                                           "min_interval_minutes": 720}]}  # fmt: skip


def _manifest(**patch: Any) -> dict[str, Any]:
    import copy

    data = copy.deepcopy(BASE)
    data.update(patch)
    return data


def test_manifest_watch_targets() -> None:
    from sonara.services.modules import manifest as mf

    m = mf.validate(BASE)
    assert m.watch_targets[0].key == "bandcamp_label" and m.watch_targets[0].min_interval_minutes == 720
    assert "watch_targets" in mf.PROVIDER_CAPABILITIES and "watch:targets" in mf.PERMISSIONS
    target = BASE["watch_targets"][0]
    for data, message in [
        (_manifest(permissions=[]), "watch:targets"),
        (_manifest(provider={"capabilities": ["label_releases"]}), "watch_targets capability"),
        (_manifest(watch_targets=[]), "needs watch_targets"),
        ({**_manifest(watch_targets=[]), "permissions": []}, "needs watch_targets"),
        (_manifest(runtime="static", entrypoint=None), "static"),
        (_manifest(watch_targets=[target, target]), "used twice"),
        (_manifest(watch_targets=[{**target, "key": "Bad-Key"}]), "key"),
        (_manifest(watch_targets=[{**target, "min_interval_minutes": 5}]), "min_interval_minutes"),
        (_manifest(watch_targets=[{**target, "fields": {"token": {"type": "string", "title": "T", "secret": True}}}]),
         "never secret"),
    ]:  # fmt: skip
        with pytest.raises(ValidationFailed) as exc:
            mf.validate(data)
        assert message in str(exc.value.details), (message, exc.value.details)


def test_protocol_describes_watch_targets() -> None:
    from sonara.services.modules import protocol

    contract = protocol.describe()
    assert "watch_check" in contract["provider_operations"]
    section = contract["watch_targets"]
    assert section["needs"] == "watch:targets" and section["capability"] == "watch_targets"
    assert section["max_items"] == 25


# --- API keys, registries -----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "scope"),
    [("GET", "/api/v1/watch/overview", "library:read"), ("PUT", "/api/v1/watch/preferences", "library:write"),
     ("POST", "/api/v1/watch/targets", "library:write"), ("GET", "/api/v1/watch/discoveries/rg:x", "library:read"),
     ("GET", "/api/v1/discover/external", "library:read"), ("GET", "/api/v1/me/following", "library:read"),
     ("POST", "/api/v1/me/following", "library:write"), ("GET", "/api/v1/me/wishlist", "library:read"),
     ("POST", "/api/v1/me/wishlist/x/acquire", "downloads:write"),
     ("PUT", "/api/v1/me/discovery-preferences", "library:write"),
     ("GET", "/api/v1/discover/acquisition-rules", None), ("GET", "/api/v1/watchful", None)],
)  # fmt: skip
def test_api_keys_cover_the_watch_routes(method: str, path: str, scope: str | None) -> None:
    from sonara.services.api_keys import needed_scope

    assert needed_scope(method, path) == scope


def test_registries() -> None:
    from sonara.api.v1.settings import _GROUP_PERMISSIONS
    from sonara.services import notifications, workspace
    from sonara.services.collections import jobs as collection_jobs
    from sonara.services.flow.nodes import BUILTIN_MODULES
    from sonara.services.flow.nodes.base import ENTITY_FIELDS
    from sonara.services.flow.portable import STORED_FIELDS
    from sonara.services.settings import GROUPS

    assert GROUPS["watch"] is WatchSettings and _GROUP_PERMISSIONS["watch"] == "acquisition.manage"
    category = notifications.CATEGORIES["watch"]
    assert category.permission == "library.stream" and category.digest is True
    assert notifications.DIGEST_DEFAULTS["watch"] == "watch"
    destination = next(d for d in workspace.DESTINATIONS if d.id == "watch")
    assert (destination.group, destination.permission) == ("library", "library.stream")
    assert workspace.PANELS["watch_dashboard"]().model_dump() == {
        "widgets": list(types.METRICS),
        "hidden": [],
    }
    with pytest.raises(ValidationError):
        workspace.PANELS["watch_dashboard"].model_validate({"widgets": ["made_up"]})
    collection_jobs._load_handlers()
    assert {"watch_refresh", "watch_preview", "watch_report"} <= set(collection_jobs._HANDLERS)
    assert "sonara.services.flow.nodes.actions_watch" in BUILTIN_MODULES
    for picker in ("release_group", "monitoring_target"):
        assert picker in ENTITY_FIELDS and picker in STORED_FIELDS


def test_celery_knows_the_watch_tasks() -> None:
    from sonara.worker import tasks_watch  # noqa: F401 - registers the tasks
    from sonara.worker.app import celery_app

    for name in ("watch.detect", "watch.targets", "watch.reminders", "watch.digest", "watch.radar",
                 "watch.cleanup"):  # fmt: skip
        assert name in celery_app.tasks, name
    assert "sonara.worker.tasks_watch" in celery_app.conf.include
