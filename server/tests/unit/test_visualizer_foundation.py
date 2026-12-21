"""Phase 44, without a database: the Visualizer's names agree everywhere they're written (tables, events, hooks, Sonara
Flow, API keys, modules, templates, themes, workspace, Celery), and what waits for a builder isn't offered."""

from __future__ import annotations

import importlib
import json
import pkgutil
import re
import threading
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any, get_args

import pytest
from fastapi import FastAPI, File, Form, UploadFile
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import CheckConstraint, String

from sonara.api import v1, visualizer_common
from sonara.core.errors import PayloadTooLarge
from sonara.db.base import Base
from sonara.models import visualizer as models
from sonara.services.visualizer import (
    capabilities,
    catalog,
    config,
    devices,
    documents,
    events,
    merges,
    preferences,
    refs,
    registry,
    templates,
    tick,
)

SERVER = Path(__file__).parents[2]


def _values(table: str, column: str) -> set[str]:
    """What a column's CHECK allows."""
    for constraint in Base.metadata.tables[table].constraints:
        if isinstance(constraint, CheckConstraint) and constraint.name is not None:
            text = str(constraint.sqltext)
            if re.search(rf"\b{column} IN \(", text):
                return set(re.findall(r"'([^']+)'", text))
    raise AssertionError(f"{table}.{column} has no vocabulary")


# --- the engine's files -----------------------------------------------------------------------------------------------------


def test_the_catalog_has_everything_the_server_relies_on() -> None:
    found = catalog.catalog()
    needed = {"layers", "effects", "layer_effects", "mappings", "nodes", "edges", "controls", "control_targets", "assets",
              "asset_bytes", "document_bytes", "code_bytes", "code_total_bytes", "name", "description", "author",
              "license", "note", "label", "tags", "tag", "text", "gradient_stops"}  # fmt: skip
    assert needed <= set(found.limits)
    assert found.categories and found.layers and found.builtin
    assert (
        {"bass", "beat", "energy"} <= set(found.sources)
        and "normal" in found.blends
        and "linear" in found.curves
    )
    assert {
        "preset",
        "artwork",
        "theme",
        "custom",
    } <= found.palette_sources and "fixed" in found.palette_behaviors
    kinds = {"number", "integer", "boolean", "choice", "color", "gradient", "text", "image", "band", "code"}
    for group in (found.layers, found.effects, found.nodes):
        for kind in group.values():
            assert kind.flashing in models.FLASHING and kind.motion in models.MOTION, kind.type
            for spec in kind.params.values():
                assert spec["type"] in kinds and spec["label"] and "default" in spec, (
                    f"{kind.type}.{spec['key']}"
                )
                assert 0 <= float(spec.get("flash") or 0) <= 1, f"{kind.type}.{spec['key']}"
    for name in found.categories:
        assert len(name) <= 40  # the column
    for entry in found.builtin:
        assert re.fullmatch(refs.BUILTIN_ID, str(entry["id"])), entry["id"]
    assert catalog.builtin(refs.parse(catalog.default_ref()).id) is not None
    assert len(json.dumps(found.raw)) < 1_000_000


def test_a_persons_palette_offers_what_the_engine_can_do() -> None:
    fields = preferences.Palette.model_fields
    assert set(get_args(fields["source"].annotation)) == set(catalog.catalog().palette_sources)
    assert set(get_args(fields["behavior"].annotation)) == set(catalog.catalog().palette_behaviors)


# --- names -------------------------------------------------------------------------------------------------------------------


def test_tables_and_modules_have_the_same_words() -> None:
    from sonara.models.developer import WIDGET_KINDS
    from sonara.models.vault import BIN_ENTITIES, REVISION_ENTITIES
    from sonara.services.modules.registry import TemplateEntry
    from sonara.services.templates import KINDS, PERMISSIONS, TemplateManifest

    assert "visualizer_overlay" in WIDGET_KINDS and _values("widget_tokens", "kind") == set(WIDGET_KINDS)
    for name in ("visualizer_preset", "visualizer_collection"):
        assert name in BIN_ENTITIES and name in REVISION_ENTITIES
    declared = {k for k in KINDS if k.startswith("visualizer_")}
    assert declared == {
        "visualizer_preset",
        "visualizer_collection",
        "visualizer_timeline",
        "visualizer_overlay",
    }
    assert all(PERMISSIONS[k] == registry.USE for k in declared)
    for model in (TemplateManifest, TemplateEntry):
        assert declared <= set(get_args(model.model_fields["kind"].annotation))
    assert set(templates.kinds()) <= declared and "visualizer_preset" in templates.kinds()
    for table in ("visualizer_marks", "visualizer_usage"):
        column = Base.metadata.tables[table].c.preset_ref.type
        assert isinstance(column, String) and (column.length or 0) >= refs.LENGTH


def test_events_are_known_everywhere() -> None:
    from sonara.api.events_api import CHANNEL_PERMISSIONS, _channels
    from sonara.models.developer import API_SCOPES
    from sonara.services.events import CHANNEL_SCOPES, TYPES
    from sonara.services.flow.nodes.triggers import EVENTS as FLOW_EVENTS
    from sonara.services.flow.nodes.triggers import is_private
    from sonara.services.hooks import USER_PERMISSIONS
    from sonara.services.modules.manifest import HOOK_EVENTS, PERMISSIONS

    assert {n for n in HOOK_EVENTS if n.startswith("visualizer.")} == set(registry.EVENTS)
    for name, event in registry.EVENTS.items():
        assert HOOK_EVENTS[name] == ("user", registry.MODULE_READ) and name in FLOW_EVENTS, name
        assert set(event.payload.values()) <= {"text", "number", "boolean", "date", "list"}, name
        assert event.label[:1].isupper() and event.description.endswith("."), name
        assert not is_private(name), name
    assert USER_PERMISSIONS[registry.MODULE_READ] == registry.READ and registry.MODULE_READ in PERMISSIONS
    assert {t for t in TYPES if t.startswith("visualizer.")} == set(registry.REALTIME_TYPES)
    assert (
        CHANNEL_PERMISSIONS["visualizer"] == registry.READ and CHANNEL_SCOPES["visualizer"] == registry.SCOPE
    )
    assert registry.SCOPE in API_SCOPES
    assert "visualizer" in _channels({registry.READ}, None)
    assert "visualizer" in _channels({registry.READ}, [registry.SCOPE])
    assert "visualizer" not in _channels({registry.READ}, ["library:read"])
    assert "visualizer" not in _channels({"library.view"}, None)


def test_what_leaves_in_an_event_is_ids_and_counts() -> None:
    kept = events.clean({"device_id": uuid.UUID(int=1), "preset_ref": "builtin:aurora", "seconds": 4, "code": None,
                         "fields": ["safety", "palette"]})  # fmt: skip
    assert kept == {"device_id": "00000000-0000-0000-0000-000000000001", "preset_ref": "builtin:aurora", "seconds": 4,
                    "code": None, "fields": ["safety", "palette"]}  # fmt: skip
    for wrong in ({"scene": {}}, "My evening preset", "x" * 200, "void main() {}", [["a"]]):
        with pytest.raises(ValueError, match="ids, references, codes and counts only"):
            events.clean({"value": wrong})


def test_api_keys_read_four_things_and_nothing_else() -> None:
    from sonara.services.api_keys import needed_scope

    def allowed(method: str, path: str, scopes: list[str]) -> bool:
        return needed_scope(method, path) in scopes

    base = "/api/v1/visualizer"
    for path in ("presets", "presets/builtin:aurora", "collections", "palette", "analysis"):
        assert allowed("GET", f"{base}/{path}", [registry.SCOPE]), path
        assert not allowed("GET", f"{base}/{path}", ["library:read"]), path
        for method in ("POST", "PATCH", "PUT", "DELETE"):
            assert not allowed(method, f"{base}/{path}", [registry.SCOPE]), f"{method} {path}"
    for path in ("capabilities", "settings", "settings/devices/x", "rules", "pick", "images", "images/x", "usage",
                 "timelines", "sessions", "overlays", "lights", "lights/x/test", "presetsx", ""):  # fmt: skip
        for method in ("GET", "POST"):
            assert not allowed(method, f"{base}/{path}".rstrip("/"), [registry.SCOPE, "library:read"]), path


def test_every_route_says_who_may_call_and_guards_its_body() -> None:
    names = [n for _, n, _ in pkgutil.iter_modules(v1.__path__) if n.startswith("visualizer")]
    found = [r for n in names for r in importlib.import_module(f"{v1.__name__}.{n}").router.routes]
    assert len(names) >= 10 and len(found) >= 10
    for route in found:
        assert isinstance(route, visualizer_common._GuardedRoute), route.path
        asked = {d.call.__name__ for d in _dependencies(route.dependant) if d.call is not None}
        assert asked & {"require_library_stream", "require_library_stream_visualizer_use", "_manager"}, (
            route.path
        )


def _dependencies(node: Any) -> Iterator[Any]:
    for child in node.dependencies:
        yield child
        yield from _dependencies(child)


def test_the_page_and_a_pin_have_names_the_sidebar_takes() -> None:
    from sonara.services.workspace import DESTINATIONS, KEY

    page = next(d for d in DESTINATIONS if d.id == "visualizer")
    assert page.permission == registry.READ
    for ref in (catalog.default_ref(), refs.to_row("00000000-0000-0000-0000-000000000001")):  # type: ignore[arg-type]
        assert re.match(KEY, f"visualizer:{ref}"), ref
    for wrong in ("visualizer:", "visualizer:builtin:../x", "visualizer:preset:1", "visualizer:aurora"):
        assert not re.match(KEY, wrong), wrong


def test_locks_schedules_and_queues() -> None:
    from sonara.services.blend import jobs as blend_jobs
    from sonara.services.insights import jobs as insights_jobs
    from sonara.services.timemachine import jobs as timemachine_jobs
    from sonara.worker import tasks_visualizer  # noqa: F401 - registers the tasks
    from sonara.worker.app import celery_app

    others = {blend_jobs.LOCK_CLASS, insights_jobs.LOCK_CLASS, timemachine_jobs.LOCK_CLASS}
    assert registry.LOCK_CLASS not in others
    source = "\n".join(p.read_text(encoding="utf-8") for p in (SERVER / "sonara").rglob("*.py"))
    taken = {int(n) for n in re.findall(r"LOCK_CLASS\w* = (\d+)", source)}
    assert (
        registry.LOCK_CLASS in taken and len(re.findall(rf"LOCK\w* = {registry.LOCK_CLASS}\b", source)) == 1
    )
    assert "visualizer.tick" in celery_app.tasks  # (its schedule: test_scheduler_and_migrations)


def test_demo_guests_make_presets_but_send_nothing_out() -> None:
    from sonara.services.demo import GUEST_PERMISSIONS, RESTRICTED
    from sonara.services.permissions import PERMISSIONS, SYSTEM_ROLES

    assert registry.USE in PERMISSIONS and registry.USE in GUEST_PERMISSIONS
    assert {"uploads", "public_sharing", "lights"} <= set(RESTRICTED)
    holders = {name for name, (_, _, held) in SYSTEM_ROLES.items() if registry.USE in held}
    assert holders == {"admin", "library_manager", "user"}


# --- what waits for a builder ----------------------------------------------------------------------------------------------------


def test_nothing_is_offered_that_nobody_provides(monkeypatch: pytest.MonkeyPatch) -> None:
    from sonara.models import User
    from sonara.services.settings import VisualizerSettings

    monkeypatch.setattr(config, "settings", lambda db: VisualizerSettings())
    monkeypatch.setattr(User, "permission_codes", property(lambda self: {registry.READ}))
    registry.load()
    monkeypatch.setattr(capabilities, "_providers", {})
    found = capabilities.of(None, User())  # type: ignore[arg-type]
    assert [found[part] for part in capabilities.PARTS] == [False] * len(capabilities.PARTS)
    assert found["can_edit"] is False and found["default_preset"] == catalog.default_ref()
    capabilities.provides("lights")(lambda db, user: True)
    assert capabilities.of(None, User())["lights"] is True  # type: ignore[arg-type]
    with pytest.raises(RuntimeError):
        capabilities.provides("lights")(lambda db, user: True)
    with pytest.raises(ValueError, match="unknown part"):
        capabilities.provides("smell")


def test_everything_that_registers_itself_is_found() -> None:
    registry.load()
    assert "marks.prune" in tick.steps()
    assert merges._handlers and "visualizer_preset" in templates.kinds()


def test_who_asks_while_the_modules_load_waits_for_all_of_them(monkeypatch: pytest.MonkeyPatch) -> None:
    registry.load()
    monkeypatch.setattr(registry, "_loaded", False)
    started, go_on, answered = threading.Event(), threading.Event(), threading.Event()
    real = importlib.import_module

    def slowly(name: str, package: str | None = None) -> Any:
        if not started.is_set():
            registry.load()  # a module that asks a registry while it's imported isn't held up by itself
            started.set()
            assert go_on.wait(10)
        return real(name, package)

    monkeypatch.setattr(importlib, "import_module", slowly)
    first = threading.Thread(target=registry.load)
    second = threading.Thread(target=lambda: (registry.load(), answered.set()))
    first.start()
    assert started.wait(10)
    second.start()
    assert not answered.wait(0.2)
    go_on.set()
    first.join(30)
    second.join(30)
    assert answered.is_set() and registry._loaded


# --- settings ---------------------------------------------------------------------------------------------------------------------


def test_what_no_longer_validates_falls_back_alone() -> None:
    stored = {
        "palette": {"source": "smell", "locked": True, "look": "sepia"},
        "keep_choice": "always",
        "safety": "no",
        "old": 1,
    }
    found = preferences.tolerant(preferences.VisualizerPreferences, stored)
    assert (
        found.palette.source == "preset" and found.palette.locked is True and found.palette.look == "normal"
    )
    assert found.keep_choice == "always" and found.safety == preferences.Safety()
    assert preferences.tolerant(preferences.VisualizerPreferences, "x") == preferences.VisualizerPreferences()


def test_sections_change_only_what_they_name() -> None:
    before = preferences.VisualizerPreferences.model_validate(
        {"safety": {"flashing": "reduced", "speed": 0.5}}
    )
    found = preferences.merged(
        preferences.VisualizerPreferences, before, {"safety": {"speed": None, "contrast": 1.2}}
    )
    assert (found.safety.flashing, found.safety.speed, found.safety.contrast) == ("reduced", 1.0, 1.2)
    assert preferences.changed_fields(before, found) == ["safety"]
    back = preferences.merged(preferences.VisualizerPreferences, found, {"safety": None})
    assert back.safety == preferences.Safety()


def test_nothing_strong_happens_by_default() -> None:
    mine, here = preferences.VisualizerPreferences(), devices.DeviceSettings()
    assert mine.safety.flashing == "standard" and here.strong_allowed is False
    assert mine.privacy.waveform_to_apps is False and mine.privacy.usage is False
    with pytest.raises(ValidationError):
        devices.DeviceSettings.model_validate({"sync_offset_ms": 100_000})


# --- bodies ------------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("body", "deep"), [
    (b"", False),
    (b'{"a": [1, {"b": []}]}', False),
    (b"[" * 41, True),
    (b"[" * 40, False),
    (b'{"a":' * 100_000, True),
    (b'"' + b"[" * 1000 + b'"', False),  # brackets in a text
    (b'{"a": "\\"' + b"[" * 1000 + b'"}', False),  # after an escaped quote
    (b'"' + b"[" * 1000, False),  # a text that never ends: the parser refuses it
    (b"[]" * 1000, False),
    (b"]" * 1000 + b"[" * 1050, True),
])  # fmt: skip
def test_bodies_that_go_too_deep_are_found_before_they_are_parsed(body: bytes, deep: bool) -> None:
    assert visualizer_common.too_deep(body) is deep


def _deep_by_hand(body: bytes) -> bool:
    """The rule, one byte at a time: what :func:`too_deep` has to agree with."""
    depth, at = 0, 0
    while at < len(body):
        byte = body[at : at + 1]
        if byte == b'"':
            at += 1
            while at < len(body) and body[at : at + 1] != b'"':
                at += 2 if body[at : at + 1] == b"\\" else 1
        elif byte in b"[{":
            depth += 1
            if depth > visualizer_common.MAX_DEPTH:
                return True
        elif byte in b"]}":
            depth -= 1
        at += 1
    return False


def test_the_quick_look_at_a_body_agrees_with_the_rule() -> None:
    import random

    pieces = [b"[", b"]", b"{", b"}", b'"', b"\\", b"a", b":", b",", b" ", b'\\"', b"[" * 39, b"]" * 7]
    found = {True: 0, False: 0}
    for seed in range(3000):
        rng = random.Random(seed)
        body = b"".join(rng.choice(pieces) for _ in range(rng.randrange(0, 120)))
        deep = _deep_by_hand(body)
        found[deep] += 1
        assert visualizer_common.too_deep(body) is deep, body
    assert min(found.values()) > 100  # both answers were really tried


def test_looking_through_a_large_body_takes_no_time() -> None:
    import time

    visualizer_common.too_deep(b"[]" * 50)  # numpy is imported on first use
    started = time.perf_counter()
    for body in (
        b'"' + b"\\" * registry.BODY_IMPORT,
        b'"a' * (registry.BODY_IMPORT // 2),
        b"{}" * (registry.BODY_IMPORT // 2),
        b"[" * registry.BODY_IMPORT,
    ):
        visualizer_common.too_deep(body)
    # Python going through it byte by byte took seconds here, on the event loop; this takes well under one on a busy machine.
    assert time.perf_counter() - started < 2.5


def test_a_picture_gets_through_the_guard_and_a_large_one_does_not() -> None:
    """Brackets in a file mean nothing, and its size counts before anything is read into the form."""
    router = visualizer_common.visualizer_router()

    @router.post("/pictures")
    @visualizer_common.body_limit(50_000)
    def pictures(kind: str = Form(), file: UploadFile = File()) -> dict[str, Any]:
        return {"kind": kind, "bytes": len(file.file.read())}

    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    sent = {"file": ("a.png", b"[{" * 5000, "image/png")}
    answer = client.post("/visualizer/pictures", data={"kind": "texture"}, files=sent)
    assert answer.json() == {"kind": "texture", "bytes": 10_000}
    with pytest.raises(PayloadTooLarge):
        client.post("/visualizer/pictures", data={"kind": "x"}, files={"file": ("a.png", b"\0" * 60_000)})


def test_a_document_fits_into_the_body_it_comes_in() -> None:
    limits = catalog.catalog().limits
    assert limits["document_bytes"] < registry.BODY_DOCUMENT
    # pictures grow by a third as base64; the document and another program's text come with them
    assert (
        limits["asset_bytes"] * 4 / 3 + limits["document_bytes"] + registry.MAX_SOURCE_TEXT
        < registry.BODY_IMPORT
    )
    assert documents.FORMAT == "sonara.visualizer.preset"
