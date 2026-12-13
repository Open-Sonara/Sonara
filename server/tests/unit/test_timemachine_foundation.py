"""Sonara Time Machine (Phase 41) foundation, without a database: registries agree with the hook, Flow, realtime,
notification, API key, Celery and settings registries; recording and source keys; event payloads carry ids, codes,
day dates and counts only; the cross-builder stubs are documented and typed and say who builds them."""

from __future__ import annotations

import importlib
import inspect
import uuid
from datetime import date, datetime

import pytest
from pydantic import ValidationError

from sonara.services.settings import TimeMachineSettings
from sonara.services.timemachine import events, keys, registry
from sonara.services.timemachine.aggregates import watermark

STUBS = {  # module: (owner, public functions)
    "mixes": ("BM", ("generate", "save_playlist", "refresh_dynamic")),
    "sessions": ("BM", ("list_sessions", "get")),
    "identity": ("BM", ("resolve",)),
    "on_this_day": ("BM", ("collect",)),
    "forgotten": ("BR", ("candidates", "detect_rediscovered")),
    "milestones": ("BR", ("list_milestones",)),
    "missing": ("BR", ("list_missing",)),
    "artists": ("BR", ("journey",)),
    "recommend": ("BE", ("for_period",)),
    "eras": ("BE", ("get_era",)),
    "compare": ("BE", ("compare",)),
    "rewind": ("BV", ("generate", "save")),
}


def test_registries_are_complete_and_consistent() -> None:
    from sonara.api.events_api import CHANNEL_PERMISSIONS, _channels
    from sonara.models.developer import API_SCOPES
    from sonara.services.api_keys import needed_scope
    from sonara.services.events import CHANNEL_SCOPES, SESSION_ONLY, TYPES
    from sonara.services.flow.nodes.triggers import EVENTS as FLOW_EVENTS
    from sonara.services.modules.manifest import HOOK_EVENTS
    from sonara.services.notifications import CATEGORIES as NOTIFICATIONS
    from sonara.services.notifications import PRIVATE_CATEGORIES

    assert len(registry.EVENTS) == 10
    for name, info in registry.EVENTS.items():
        assert HOOK_EVENTS[name] == ("user", "statistics:read"), name
        assert name in FLOW_EVENTS and info.payload and info.label and info.description, name
        assert set(info.payload.values()) <= {"text", "number", "boolean", "date", "list"}, name
    assert {name for name in HOOK_EVENTS if name.startswith("timemachine.")} == set(registry.EVENTS)
    assert set(registry.REALTIME_TYPES) <= set(TYPES)
    assert (
        CHANNEL_PERMISSIONS["timemachine"] == "library.stream"
        and CHANNEL_SCOPES["timemachine"] == SESSION_ONLY
    )
    assert "timemachine" in _channels({"library.stream"}, None)
    assert "timemachine" not in _channels({"library.view"}, None)
    assert "timemachine" not in _channels({"library.stream"}, list(API_SCOPES))  # never API keys
    category = NOTIFICATIONS["timemachine"]
    assert category.permission == "library.stream" and category.mutable and not category.digest
    assert "timemachine" in PRIVATE_CATEGORIES  # modules never receive it
    for path in ("/api/v1/timemachine/overview", "/api/v1/timemachine/periods/statistics"):
        assert needed_scope("GET", path) == "statistics:read" and needed_scope("POST", path) is None
    for path in (
        "/api/v1/timemachine/images/a",
        "/api/v1/timemachine/shares",
        "/api/v1/timemachine/shared-with-me",
    ):
        assert needed_scope("GET", path) is None
    assert set(registry.JOB_OWNERS) == set(registry.JOB_KINDS)
    assert set(registry.ALGORITHM_VERSIONS) >= {"aggregate"}
    assert set(registry.REFERENCE_REASONS) == {
        "deleted",
        "file_missing",
        "storage_unavailable",
        "not_imported",
        "unmatched_reference",
        "version_missing",
    }
    assert registry.warning("gaps")["message"]
    with pytest.raises(ValueError, match="unknown Time Machine warning"):
        registry.warning("nope")
    with pytest.raises(ValueError, match="unknown Time Machine event"):
        registry.event("timemachine.nope")


def test_celery_tasks_queue_and_settings() -> None:
    from sonara.worker import tasks_timemachine  # noqa: F401 - registers the tasks
    from sonara.worker.app import QUEUES, celery_app

    assert "timemachine" in QUEUES
    assert celery_app.conf.task_routes["timemachine.*"] == {"queue": "timemachine"}
    assert {"timemachine.job", "timemachine.tick"} <= set(celery_app.tasks)
    assert "sonara.worker.tasks_timemachine" in celery_app.conf.include
    s = TimeMachineSettings()
    assert (s.enabled, s.max_concurrent_jobs, s.allow_sharing) == (True, 1, True)
    for bad in ({"max_concurrent_jobs": 0}, {"max_concurrent_jobs": 5}, {"unknown": 1}):
        with pytest.raises(ValidationError):
            TimeMachineSettings.model_validate(bad)


def test_recording_and_source_keys() -> None:
    track, ext = uuid.uuid4(), uuid.uuid4()
    assert keys.recording_key(track, ext, "T", "A") == f"t:{track}"
    assert keys.recording_key(None, ext, "T", "A") == f"x:{ext}"
    snapshot = keys.recording_key(None, None, "Lost  Song", "NOBODY")
    assert snapshot == keys.snapshot_key("lost song", "Nobody") and len(snapshot) == 34
    assert keys.snapshot_key("Song", "A") != keys.snapshot_key(
        "Song A", ""
    )  # the separator keeps fields apart
    assert keys.parse(f"t:{track}") == ("t", str(track)) and keys.track_id(f"t:{track}") == track
    assert keys.external_id(f"x:{ext}") == ext and keys.track_id(f"x:{ext}") is None
    for bad in ("t:nope", "s:abc", "q:1", "", f"x:{track}x"):
        with pytest.raises(ValueError):  # noqa: PT011 - uuid and key errors both
            keys.parse(bad)
    assert keys.source_key(None, None) == "native" and keys.source_key("migration", None) == "imported"
    assert keys.source_key("migration", ext) == str(ext)


def test_watermark_is_the_month_holding_today_minus_32_days() -> None:
    assert watermark(date(2026, 6, 15)) == date(2026, 5, 1)
    assert watermark(date(2026, 6, 1)) == date(2026, 4, 1)
    assert watermark(date(2026, 1, 20)) == date(2025, 12, 1)


@pytest.mark.parametrize(
    "payload",
    [
        {"title": "Bohemian Rhapsody"},
        {"note": "a summer with my friends"},
        {"date": datetime(2025, 1, 1, 12)},
        {"nested": {"a": 1}},
        {"items": [[1]]},
        {"path": "/srv/music/a.flac"},
    ],
)
def test_event_payloads_refuse_personal_text(payload: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="Time Machine event payloads"):
        events.clean(payload)


def test_event_payloads_keep_ids_codes_days_and_counts() -> None:
    sid = uuid.uuid4()
    cleaned = events.clean({"id": sid, "kind": "first_listen", "date": date(2025, 3, 1), "day": "2025-03-02",
                            "count": 3, "ok": True, "keys": [f"t:{sid}", keys.snapshot_key("a", "b")],
                            "none": None})  # fmt: skip
    assert cleaned == {"id": str(sid), "kind": "first_listen", "date": "2025-03-01", "day": "2025-03-02",
                       "count": 3, "ok": True, "keys": [f"t:{sid}", keys.snapshot_key("a", "b")], "none": None}  # fmt: skip
    assert len(events.clean({"many": list(range(500))})["many"]) == events.MAX_LIST


@pytest.mark.parametrize("module_name", sorted(STUBS))
def test_cross_builder_stubs_are_documented_typed_and_unbuilt(module_name: str) -> None:
    owner, names = STUBS[module_name]
    module = importlib.import_module(f"sonara.services.timemachine.{module_name}")
    assert module.__doc__ and owner in module.__doc__
    for name in names:
        fn = getattr(module, name)
        assert name in module.__all__ and fn.__doc__, name
        signature = inspect.signature(fn)
        assert signature.return_annotation is not inspect.Signature.empty, name
        assert all(p.annotation is not inspect.Parameter.empty for p in signature.parameters.values()), name
        args = [None] * sum(1 for p in signature.parameters.values() if p.default is inspect.Parameter.empty
                            and p.kind is p.POSITIONAL_OR_KEYWORD)  # fmt: skip
        with pytest.raises(NotImplementedError, match=owner):
            fn(*args)


def test_share_subjects_register_per_kind() -> None:
    from sonara.services.timemachine import jobs, shares

    def build(db: object, user: object, subject_id: object, redactions: dict[str, bool]) -> dict[str, object]:
        return {}

    jobs.load_modules()  # the real builders register first; the one replaced is put back
    previous = shares._subjects.get("memory")
    try:
        shares.register_subject("memory", build)  # type: ignore[arg-type]
        assert shares.subject("memory") is build and "memory" in shares.registered()
    finally:
        if previous is None:
            shares._subjects.pop("memory", None)
        else:
            shares._subjects["memory"] = previous
    with pytest.raises(ValueError, match="unknown Time Machine share subject"):
        shares.register_subject("nonsense", build)  # type: ignore[arg-type]
