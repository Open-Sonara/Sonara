"""Sonara Visualizer test helpers (Phase 44). Nothing here contacts the internet; rows are inserted directly and committed.

**People** (music, plays and private listening are re-exported from ``insights_helpers``)

* ``make_user(db, "ana", role="user"|"restricted"|"admin")``, ``as_user(app, "ana")``: their own signed-in client,
  ``api_key(api, "visualizer:read")``: headers of a new key of theirs. ``make_device(db, user, "TV", "browser")``.
* ``private_now(db, user)``: a private session that runs. ``set_settings(db, enabled=False)`` (server group),
  ``set_preferences(db, user, enabled=False)`` (their own).
* ``demo_guest(app, monkeypatch)``: the client of a guest of the demo.

**Documents** (made from the engine's own catalog, so they fit whatever layers it has)

* ``document("My picture", …)``: a valid one: a layer, a mapping and a control. ``layer_with("number")`` finds a layer that has
  a parameter like that, ``moving()`` one the sound can move.
* ``foreign(document)``: the same with keys this version doesn't know. ``HOSTILE``: named documents nobody may store.
* ``picture()``: a small PNG as base64; ``with_picture(document)``: a file with it inside (None without image layers).

**Rows**

* ``make_preset(db, user, "Night", visibility="server", **document changes)``, ``make_image(db, user, "texture")`` (a row, no
  file), ``mark(db, user, ref, favorite=True)``.
* ``covered_song(db, "Title", colors=["#1f7a6d", …])``: a track whose album has a cover with these colors.

**What happened**

* ``with recorded_events(monkeypatch) as seen:`` realtime events ``seen.realtime`` and hook events ``seen.hooks``.
"""

from __future__ import annotations

import base64
import io
import json
import uuid
from collections.abc import Iterator, Sequence
from copy import deepcopy
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import Artwork, Track, User, VisualizerImage, VisualizerMark, VisualizerPreset
from sonara.services.visualizer import catalog, presets
from sonara.services.visualizer.catalog import Kind
from tests.helpers import ApiClient, login
from tests.insights_helpers import (
    deactivate,
    genre,
    make_album,
    make_device,
    make_user,
    private_session,
    recorded_events,
    song,
)
from tests.timemachine_helpers import PASSWORD

__all__ = ["API", "HOSTILE", "api_key", "as_user", "covered_song", "deactivate", "demo_guest", "document", "foreign",
           "genre", "layer_with", "make_album", "make_device", "make_image", "make_preset", "make_user", "mark", "moving",
           "picture", "private_now", "private_session", "recorded_events", "set_preferences", "set_settings", "song",
           "with_picture"]  # fmt: skip

API = "/api/v1/visualizer"


# --- people ---------------------------------------------------------------------------------------------------------------


def as_user(app: Any, name: str) -> ApiClient:
    """A signed-in client of its own for somebody ``make_user`` made."""
    raw = TestClient(app, base_url="http://testserver")
    raw.__enter__()
    return login(raw, name, PASSWORD)


def api_key(api: ApiClient, *scopes: str) -> dict[str, str]:
    made = api.post("/api/v1/me/api-keys", json={"name": "test", "scopes": list(scopes)})
    assert made.status_code == 201, made.text
    return {"Authorization": f"Bearer {made.json()['token']}"}


def private_now(db: Session, user: User) -> None:
    now = utcnow()
    private_session(db, user, now - timedelta(minutes=5), now + timedelta(hours=1))


def set_settings(db: Session, **values: Any) -> None:
    """Change the server's ``visualizer`` settings group (validated, committed, cache forgotten)."""
    from sonara.services import settings as settings_service
    from sonara.services.settings import VisualizerSettings
    from sonara.services.visualizer import config

    current = settings_service.get_group(db, "visualizer", VisualizerSettings).model_dump()
    settings_service.put_group(db, "visualizer", VisualizerSettings.model_validate({**current, **values}))
    db.commit()
    config.invalidate()


def set_preferences(db: Session, user: User, **changes: Any) -> None:
    """Change the person's own settings (validated, committed)."""
    from sonara.services.visualizer import preferences

    preferences.update(db, user, changes)
    db.commit()


def demo_guest(app: Any, monkeypatch: pytest.MonkeyPatch) -> ApiClient:
    """A guest of the demo (the server has to be set up already)."""
    from sonara.core.config import get_settings

    monkeypatch.setattr(get_settings(), "demo_mode", True)
    raw = TestClient(app, base_url="http://testserver")
    raw.__enter__()
    api = ApiClient(raw)
    made = api.post("/api/v1/auth/demo")
    assert made.status_code in (200, 201), made.text
    return api


# --- documents ------------------------------------------------------------------------------------------------------------


def layer_with(kind: str, **facts: Any) -> tuple[Kind, dict[str, Any]]:
    """(layer type, one of its parameters) with a parameter of this kind; ``facts`` are what its spec says besides."""
    for layer in catalog.catalog().layers.values():
        for spec in layer.params.values():
            if spec["type"] == kind and all(spec.get(k) == v for k, v in facts.items()):
                return layer, dict(spec)
    raise LookupError(f"no layer has a parameter {kind} {facts}")


def moving() -> tuple[Kind, dict[str, Any]]:
    """A layer and a number of it the sound can move."""
    return layer_with("number", animatable=True)


def _layer(ident: str, kind: Kind, **params: Any) -> dict[str, Any]:
    return {"id": ident, "type": kind.type, "params": params}


def document(name: str = "My picture", **meta: Any) -> dict[str, Any]:
    """A valid document: one layer whose number follows the bass, with a control for it."""
    kind, spec = moving()
    path = f"layers.main.params.{spec['key']}"
    return {
        "format": "sonara.visualizer.preset",
        "version": 1,
        "meta": {"name": name, "description": "Made in a test.", "author": "Ana", "version": "1.0.0",
                 "license": "CC0-1.0", "category": next(iter(catalog.catalog().categories)), "tags": ["test"], **meta},
        "accessibility": {"flashing": kind.flashing, "motion": kind.motion},
        "scene": {
            "background": {"color": "palette:bg"},
            "layers": [_layer("main", kind)],
            "effects": [],
            "palette": {"source": "preset", "colors": ["#1f7a6d", "#59c9a5"], "behavior": "fixed"},
            "mappings": [{"id": "m1", "source": "bass", "target": path, "mode": "set", "min": spec["min"],
                          "max": spec["min"], "attack": 200, "release": 400}],
            "speed": 1,
        },
        "controls": [{"id": "amount", "label": "Amount", "type": "number", "targets": [{"path": path}]}],
    }  # fmt: skip


def foreign(value: dict[str, Any] | None = None) -> dict[str, Any]:
    """A valid document from somewhere else: with keys this version doesn't know, on every level."""
    out = deepcopy(value or document("From elsewhere"))
    out["exported_with"] = "Something 3.1"
    out["meta"]["rating"] = 5
    out["scene"]["layers"][0]["secret"] = {"deep": [1, 2, 3]}
    out["scene"]["camera2"] = {}
    return out


def _with(change: Any) -> dict[str, Any]:
    out = document("Hostile")
    change(out)
    return out


def _set(path: str, value: Any) -> dict[str, Any]:
    def change(out: dict[str, Any]) -> None:
        node: Any = out
        *above, key = path.split(".")
        for step in above:
            node = node[int(step)] if isinstance(node, list) else node[step]
        node[int(key) if isinstance(node, list) else key] = value

    return _with(change)


def _deep(levels: int) -> Any:
    value: Any = 1
    for _ in range(levels):
        value = [value]
    return value


def _hostile() -> dict[str, dict[str, Any]]:
    """Documents that must never be stored, whatever layers the engine has."""
    many = [{**document()["scene"]["layers"][0], "id": f"l{n}"} for n in range(500)]
    return {
        "not a preset": {"hello": "world"},
        "another format": _set("format", "winamp"),
        "a newer version": _set("version", 99),
        "a version that is text": _set("version", "1"),
        "no scene": _with(lambda d: d.pop("scene")),
        "no name": _set("meta.name", ""),
        "a name without end": _set("meta.name", "x" * 5000),
        "a name that hides something": _set("meta.name", "\x00"),
        "an unknown category": _set("meta.category", "malware"),
        "a homepage that runs something": _set("meta.homepage", "javascript:alert(1)"),
        "a homepage with a password": _set("meta.homepage", "https://user:secret@example.com/"),
        "a homepage that is markup": _set("meta.homepage", 'https://example.com/"><script>'),
        "too many tags": _set("meta.tags", [f"tag{n}" for n in range(400)]),
        "a layer nobody has": _set("scene.layers.0.type", "eval"),
        "a type that is an object": _set("scene.layers.0.type", {"toString": "x"}),
        "an id with a path in it": _set("scene.layers.0.id", "../../etc/passwd"),
        "an id of a prototype": _set("scene.layers.0.id", "__proto__"),
        "the same id twice": _with(lambda d: d["scene"]["layers"].append(dict(d["scene"]["layers"][0]))),
        "too many layers": _set("scene.layers", many),
        "layers that are no list": _set("scene.layers", {"0": {}}),
        "not a number": _set("scene.speed", "fast"),
        "a number out of range": _set("scene.speed", 1e9),
        "a number that is true": _set("scene.speed", True),
        "an infinite number": _set("scene.speed", float("inf")),
        "a color that is an address": _set("scene.palette.colors", ["url(https://example.com/x)", "#ffffff"]),
        "a color that is markup": _set("scene.background.color", "red;}</style><script>"),
        "a target that isn't there": _set("scene.mappings.0.target", "layers.other.opacity"),
        "a target outside the scene": _set("scene.mappings.0.target", "window.location"),
        "a connection beyond the range": _set("scene.mappings.0.max", 1e8),
        "a source nobody has": _set("scene.mappings.0.source", "microphone"),
        "a control without a target": _set("controls.0.targets", []),
        "a control for something else": _set("controls.0.targets.0.path", "constructor.prototype"),
        "pictures smuggled in": _set("assets", [{"id": "a", "name": "a", "mime": "image/png", "data": picture()}]),
        "half a character": _set("meta.description", "\ud800"),
        "lists without end": _set("scene.layers.0.params", _deep(200)),
    }  # fmt: skip


def picture(size: int = 8) -> str:
    """A small PNG as base64."""
    out = io.BytesIO()
    Image.new("RGB", (size, size), "#1f7a6d").save(out, "PNG")
    return base64.b64encode(out.getvalue()).decode()


HOSTILE: dict[str, dict[str, Any]] = _hostile()


def with_picture(value: dict[str, Any] | None = None) -> dict[str, Any]:
    """A file with a picture inside, used by a layer that takes one."""
    kind, spec = layer_with("image")
    out = deepcopy(value or document("With a picture"))
    out["scene"]["layers"].append(_layer("picture", kind, **{spec["key"]: "asset:photo"}))
    out["assets"] = [{"id": "photo", "name": "Photo", "mime": "image/png", "data": picture()}]
    return out


# --- rows -----------------------------------------------------------------------------------------------------------------


def make_preset(
    db: Session, user: User, name: str = "Night", *, visibility: str = "private",
    value: dict[str, Any] | None = None, **meta: Any,
) -> VisualizerPreset:  # fmt: skip
    row, _ = presets.create(db, user, value or document(name, **meta), visibility=visibility)
    db.commit()
    return row


def make_image(db: Session, user: User, kind: str = "texture", *, attached: bool = False) -> VisualizerImage:
    """A row without a file behind it."""
    row = VisualizerImage(user_id=user.id, kind=kind, sha256=uuid.uuid4().hex * 2, width=8, height=8, bytes=100,
                          attached_at=utcnow() if attached else None)  # fmt: skip
    db.add(row)
    db.commit()
    return row


def mark(db: Session, user: User, ref: str, **values: Any) -> VisualizerMark:
    row = VisualizerMark(user_id=user.id, preset_ref=ref, **values)
    db.add(row)
    db.commit()
    return row


def covered_song(
    db: Session, title: str, *, artist: str = "Artist",
    colors: Sequence[str] = ("#1f7a6d", "#59c9a5", "#071324"), **more: Any,
) -> Track:  # fmt: skip
    """A track whose album has a cover with these colors, the main one first (no file behind it)."""
    cover = Artwork(sha256=uuid.uuid4().bytes * 2, mime_type="image/webp", width=600, height=600,
                    storage_path=f"test/{uuid.uuid4()}.webp", source="user",
                    dominant_colors={"primary": colors[0], "vivid": colors[min(1, len(colors) - 1)],
                                     "palette": list(colors)})  # fmt: skip
    db.add(cover)
    db.flush()
    album = make_album(db, f"{title} album", artist)
    album.artwork_id = cover.id
    db.commit()
    return song(db, title, artist=artist, album=album, **more)


def size_of(value: Any) -> int:
    return len(json.dumps(value).encode())


def pages(api: ApiClient, url: str, **params: Any) -> Iterator[list[dict[str, Any]]]:
    """All pages of a list."""
    cursor: str | None = None
    while True:
        asked = {**params, **({"cursor": cursor} if cursor else {})}
        answer = api.get(url, params=asked)
        assert answer.status_code == 200, answer.text
        yield answer.json()["items"]
        cursor = answer.json()["next_cursor"]
        if cursor is None:
            return
