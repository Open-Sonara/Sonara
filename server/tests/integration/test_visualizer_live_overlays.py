"""Overlays for streaming software (Phase 44): making them, whose they are, what their page may show without an account, and how fast
an address stops working."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.websockets import WebSocketDisconnect

from sonara.core.crypto import decrypt_secret
from sonara.core.errors import ValidationFailed
from sonara.models import Album, Artwork, AuditLog, TrackLyrics, WidgetToken
from sonara.services.visualizer import accounts, catalog, live, overlays
from sonara.services.visualizer.templates import Package
from tests import visualizer_helpers as v
from tests.visualizer_live_helpers import Studio, eventually, token_of

pytestmark = pytest.mark.integration

URL = f"{v.API}/overlays"
#: one of Sonara's own that isn't what everybody starts with
PRESET = next(r for r in (f"builtin:{i}" for i in catalog.builtin_documents()) if r != catalog.default_ref())


@pytest.fixture
def studio(app: Any, client: TestClient, db: Session) -> Iterator[Studio]:
    made = Studio(app, client, db)
    yield made
    live.hub.reset()


def _ok(answer: Any, status: int = 200) -> Any:
    assert answer.status_code == status, answer.text
    return answer.json() if answer.content else None


def _fails(answer: Any, status: int, code: str) -> dict[str, Any]:
    assert answer.status_code == status, answer.text
    error: dict[str, Any] = answer.json()["error"]
    assert error["code"] == code, error
    return error


# --- one's own ------------------------------------------------------------------------------------------------------------


def test_an_overlay_from_beginning_to_end(studio: Studio) -> None:
    made = _ok(studio.api.post(URL, json={"name": "  Stream \n one "}), 201)
    assert made["name"] == "Stream one" and made["state"] == "active" and made["reason"] is None
    assert made["path"].startswith("/overlay#viz_") and made["connected"] == 0
    options = made["options"]
    assert options["transparent"] is True and options["preset"] is None and options["show"]["album"] is False
    assert [e["kind"] for e in options["elements"]] == ["visual", "artwork", "track"]

    changed = _ok(studio.api.patch(f"{URL}/{made['id']}", json={"options": {"preset": PRESET, "fps": 60}}))
    assert changed["options"]["preset"] == PRESET and changed["options"]["fps"] == 60
    assert changed["path"] == made["path"]  # the address stays
    renamed = _ok(studio.api.patch(f"{URL}/{made['id']}", json={"name": "Second"}))
    assert renamed["name"] == "Second" and renamed["options"] == changed["options"]

    again = _ok(studio.api.post(f"{URL}/{made['id']}/rotate"))
    assert again["path"] != made["path"] and again["id"] == made["id"]
    listed = _ok(studio.api.get(URL))
    assert [i["id"] for i in listed["items"]] == [made["id"]] and listed["limit"] == overlays.MAX_OVERLAYS
    assert listed["items"][0]["path"] == again["path"]  # copied again whenever they want

    row = studio.db.scalars(select(WidgetToken)).one()
    token = token_of(again)
    assert token.encode() not in row.token_hash + (row.token_encrypted or b"")  # only encrypted
    assert decrypt_secret(row.token_encrypted or b"") == token and len(token) > 40

    assert studio.api.delete(f"{URL}/{made['id']}").status_code == 204
    _fails(studio.api.get(f"{URL}/{made['id']}"), 404, "not_found")
    said = studio.db.scalars(select(AuditLog).where(AuditLog.action.startswith("visualizer.overlay"))).all()
    assert [a.action.rsplit(".", 1)[1] for a in sorted(said, key=lambda a: a.created_at)] == [
        "create", "update", "update", "rotate", "revoke"]  # fmt: skip
    for entry in said:  # ids and codes only
        assert "Second" not in str(entry.details) and "viz_" not in str(entry.details)


def test_whose_an_overlay_is(studio: Studio, monkeypatch: pytest.MonkeyPatch) -> None:
    mine = studio.overlay()["id"]
    for api in (studio.ben_api, studio.admin):  # an administrator is somebody else too
        assert _ok(api.get(URL))["items"] == []
        for method, body in (("get", None), ("patch", {"name": "x"}), ("delete", None)):
            answer = getattr(api, method)(f"{URL}/{mine}", **({"json": body} if body else {}))
            _fails(answer, 404, "not_found")
        _fails(api.post(f"{URL}/{mine}/rotate"), 404, "not_found")
    with TestClient(studio.app, base_url="http://testserver") as nobody:
        assert nobody.get(URL).status_code == 401
        key = {"Authorization": f"Bearer {studio.key('visualizer:read', 'playback:read', 'playback:write')}"}
        for method in ("get", "post"):
            assert (
                nobody.request(method, URL, headers=key, json={}).status_code == 403
            )  # no key makes or lists one
    v.make_user(studio.db, "rob", role="restricted")
    _fails(v.as_user(studio.app, "rob").post(URL, json={}), 403, "forbidden")
    assert studio.api.client.post(URL, json={}).status_code == 403  # without the CSRF header
    guest = v.demo_guest(studio.app, monkeypatch)
    _fails(guest.post(URL, json={}), 403, "demo_restricted")
    assert _ok(guest.get(URL))["items"] == []


def test_a_widgets_address_opens_no_overlay_and_the_other_way_round(studio: Studio) -> None:
    overlay = studio.overlay()
    widget = _ok(studio.api.post("/api/v1/me/widgets", json={"name": "Blog"}), 201)
    listed = _ok(studio.api.get("/api/v1/me/widgets"))
    assert overlay["id"] not in str(listed)
    _fails(studio.api.delete(f"/api/v1/me/widgets/{overlay['id']}"), 404, "not_found")
    _fails(studio.api.get(f"{URL}/{widget['id']}"), 404, "not_found")
    token = str(widget.get("token") or widget["url"].rsplit("/", 1)[-1].split(".")[0])
    _fails(studio.opens(token), 404, "not_found")
    with TestClient(studio.app, base_url="http://testserver") as nobody:
        assert nobody.get(f"/api/v1/public/widgets/{token_of(overlay)}.json").status_code == 404
        with (
            pytest.raises(WebSocketDisconnect) as refused,
            nobody.websocket_connect(f"/api/v1/ws?widget={token_of(overlay)}") as ws,
        ):
            ws.receive_json()
        assert refused.value.code == 4401


@pytest.mark.parametrize(("options", "path"), [
    ({"width": 100_000}, "options.width"), ({"fps": 0}, "options.fps"), ({"background": "red"}, "options.background"),
    ({"background": "#fff;}</style>"}, "options.background"), ({"nonsense": 1}, "options.nonsense"),
    ({"preset": "builtin:nothing-like-this"}, "options.preset"), ({"preset": "https://example.com/x.json"}, "options.preset"),
    ({"preset": f"preset:{uuid.uuid4()}"}, "options.preset"), ({"controls": {"amount": 1}}, "options.controls"),
    ({"player": str(uuid.uuid4())}, "options.player"), ({"show": {"title": "yes please"}}, "options.show.title"),
    ({"show": {"lyric": True}}, "options.show.lyric"), ({"font": "Comic Sans"}, "options.font"),
    ({"elements": [{"id": "a", "kind": "html"}]}, "options.elements.0.kind"),
    ({"elements": [{"id": "../x", "kind": "track"}]}, "options.elements.0.id"),
    ({"elements": [{"id": "a", "kind": "track"}] * 2}, "options.elements"),
    ({"elements": [{"id": f"a{n}", "kind": "track"} for n in range(50)]}, "options.elements"),
    ({"elements": [{"id": "a", "kind": "track", "x": -5}]}, "options.elements.0.x"),
])  # fmt: skip
def test_options_nobody_can_have(studio: Studio, options: dict[str, Any], path: str) -> None:
    error = _fails(studio.api.post(URL, json={"options": options}), 422, "validation_error")
    assert path in error["details"]["fields"], error
    assert _ok(studio.api.get(URL))["items"] == []


def test_presets_and_devices_of_other_people(studio: Studio) -> None:
    hers, his = v.make_preset(studio.db, studio.ana, "Mine"), v.make_preset(studio.db, studio.ben, "His")
    device = v.make_device(studio.db, studio.ben, "Ben's")
    _ok(
        studio.api.post(URL, json={"options": {"preset": f"preset:{hers.id}", "controls": {"amount": 1}}}),
        201,
    )
    for options in ({"preset": f"preset:{his.id}"}, {"player": str(device.id)}):
        _fails(studio.api.post(URL, json={"options": options}), 422, "validation_error")
    _ok(studio.api.post(URL, json={"options": {"player": str(studio.phone.id)}}), 201)


def test_how_many_and_how_large(studio: Studio, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(overlays, "MAX_OVERLAYS", 2)
    for _ in range(2):
        studio.overlay()
    error = _fails(studio.api.post(URL, json={}), 409, "conflict")
    assert error["details"] == {"limit": 2}
    _ok(studio.ben_api.post(URL, json={}), 201)  # everybody has their own
    _fails(studio.api.post(URL, json={"name": "x" * 40_000}), 413, "payload_too_large")
    _fails(studio.api.post(URL, json={"name": "x\x00"}), 422, "validation_error")
    mine = _ok(studio.api.get(URL))["items"][0]["id"]
    _fails(studio.api.patch(f"{URL}/{mine}", json={}), 422, "validation_error")


# --- what its page shows without an account ----------------------------------------------------------------------------------


def test_what_the_page_of_an_overlay_gets(studio: Studio) -> None:
    source = studio.plays(position=30)
    source.palette(["#112233"])
    source.preset(PRESET)
    everything = {
        "title": True,
        "artist": True,
        "album": True,
        "artwork": True,
        "progress": True,
        "lyrics": False,
    }
    overlay = studio.overlay({"show": everything})
    assert eventually(lambda: (live.hub.playing(studio.ana.id).preset or {}).get("ref") == PRESET)
    answer = studio.opens(overlay)
    page = _ok(answer)
    assert answer.headers["cache-control"] == "no-store" and "noindex" in answer.headers["x-robots-tag"]
    assert page["preset"]["ref"] == PRESET and page["preset"]["document"]["scene"]["layers"]
    assert page["options"] == overlay["options"] and "flash" in str(page["safety"])
    track = page["track"]
    assert (
        track["title"] == "Night Drive" and track["album"] == "Night Drive album" and track["artwork"] is True
    )
    assert (
        page["state"]["track_id"] is None
        and page["state"]["duration"] == 200
        and page["state"]["position"] >= 30
    )
    assert page["palette"]["colors"] == ["#112233"]
    text = answer.text  # nothing that says who or where, and not which row it is
    for secret in (
        str(studio.tune.id),
        str(studio.ana.id),
        str(studio.laptop.id),
        "ana",
        "Laptop",
        token_of(overlay),
    ):
        assert secret not in text, secret
    source.gone()


def test_only_what_is_ticked(studio: Studio) -> None:
    source = studio.plays()
    nothing = dict.fromkeys(("title", "artist", "album", "artwork", "progress", "lyrics"), False)
    overlay = studio.overlay({"show": nothing, "preset": PRESET})
    page = _ok(studio.opens(overlay))
    assert set(page["track"]) == {"key"} and page["state"]["duration"] == 0
    _fails(studio.opens(overlay, "/artwork"), 404, "not_found")
    _fails(studio.opens(overlay, "/lyrics"), 404, "not_found")
    with studio.shows(overlay) as obs:
        hello = obs.next("hello")
        assert "preset" not in hello["streams"] and "waveform" not in hello["streams"]  # it draws its own
        state = obs.until("state", lambda s: s["state"])
        assert set(state["track"]) == {"key"} and state["track"]["key"] == page["track"]["key"]
        obs.say({"type": "follow", "session": str(studio.phone.id)})
        assert obs.next("error")["code"] == "not_allowed"
        obs.say({"type": "subscribe", "streams": ["waveform", "preset", "levels"], "hz": 30})
        granted = obs.next("subscribed")
        assert granted["streams"] == ["levels"] and granted["denied"] == ["preset", "waveform"]
    # the same track has another name for another overlay
    other = _ok(studio.opens(studio.overlay()))
    assert other["track"]["key"] != page["track"]["key"]
    source.gone()


def test_the_cover_of_what_plays(studio: Studio, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from sonara.services.library import artwork

    monkeypatch.setattr(artwork, "artwork_dir", lambda: tmp_path)
    for track, content in ((studio.tune, b"first"), (studio.other, b"second")):
        album = studio.db.get(Album, track.album_id)
        assert album is not None
        cover = studio.db.get(Artwork, album.artwork_id)
        assert cover is not None
        path = tmp_path / cover.storage_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    source, overlay = studio.plays(), studio.overlay()
    key = _ok(studio.opens(overlay))["track"]["key"]
    answer = studio.opens(overlay, "/artwork", key=key, size=300)
    assert answer.status_code == 200 and answer.content == b"first"
    assert answer.headers["cache-control"] == "no-store"
    source.state(studio.other.id)
    assert eventually(lambda: studio.opens(overlay, "/artwork").content == b"second")
    _fails(studio.opens(overlay, "/artwork", key=key), 404, "not_found")  # never a cover for another track
    source.gone()


def test_the_lyrics_of_what_plays(studio: Studio) -> None:
    source = studio.plays()
    studio.db.add(TrackLyrics(track_id=studio.tune.id, status="found", source="lrcred", provider_id="USABC2600001",
                              synced_lrc="[00:01.00]Hello\n[00:04.00]Goodbye", offset_ms=120))  # fmt: skip
    studio.db.commit()
    _fails(studio.opens(studio.overlay(), "/lyrics"), 404, "not_found")  # not ticked
    overlay = studio.overlay({"show": {"lyrics": True}})
    key = _ok(studio.opens(overlay))["track"]["key"]
    found = _ok(studio.opens(overlay, "/lyrics", key=key))
    assert found["key"] == key and [line["text"] for line in found["lines"]] == ["Hello", "Goodbye"]
    assert found["offset_ms"] == 120 and found["source"] == "lrcred" and "lrc.red" in found["source_url"]
    source.state(studio.other.id)
    assert eventually(lambda: studio.opens(overlay, "/lyrics").status_code == 404)  # there are none
    source.gone()


def test_pictures_of_its_preset_only(studio: Studio) -> None:
    kind, spec = v.layer_with("image")
    used, private = (v.make_image(studio.db, studio.ana, attached=True) for _ in range(2))
    document = v.document("With a picture")
    document["scene"]["layers"].append(
        {"id": "picture", "type": kind.type, "params": {spec["key"]: f"asset:{used.id}"}}
    )
    preset = v.make_preset(studio.db, studio.ana, value=document)
    for row in (used, private):
        path = accounts.images_dir() / str(studio.ana.id) / f"{row.id}.webp"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"picture")
    overlay = studio.overlay({"preset": f"preset:{preset.id}"})
    answer = studio.opens(overlay, f"/images/{used.id}")
    assert answer.status_code == 200 and answer.headers["content-type"] == "image/webp"
    _fails(studio.opens(overlay, f"/images/{private.id}"), 404, "not_found")
    _fails(studio.opens(overlay, "/images/../../etc"), 404, "not_found")
    _fails(studio.opens(studio.overlay(), f"/images/{used.id}"), 404, "not_found")


def test_a_preset_that_is_gone_leaves_a_picture(studio: Studio) -> None:
    preset = v.make_preset(studio.db, studio.ana, "Soon gone")
    overlay = studio.overlay({"preset": f"preset:{preset.id}", "controls": {"amount": 1}})
    studio.db.delete(preset)
    studio.db.commit()
    page = _ok(studio.opens(overlay))
    assert page["preset"]["ref"].startswith("builtin:") and page["preset"]["document"]


# --- what stays private --------------------------------------------------------------------------------------------------------


def _hides(studio: Studio, overlay: dict[str, Any]) -> bool:
    page = _ok(studio.opens(overlay))
    hidden = page["state"] is None
    assert hidden == (page["track"] is None) and (not hidden or page["palette"] is None)
    if hidden:  # the preset the player shows says something about the evening, too
        assert page["preset"]["ref"] != PRESET
        assert studio.opens(overlay, "/artwork").status_code == 404
    return hidden


def test_what_an_overlay_never_shows(studio: Studio) -> None:
    source, overlay = studio.plays(), studio.overlay({"hide_explicit": True})
    source.preset(PRESET)
    source.palette(["#112233"])
    assert eventually(lambda: not _hides(studio, overlay))
    with studio.shows(overlay) as obs:
        obs.until("state", lambda s: s["state"])
        profile = {"now_playing": True, "handle": "ana"}
        artist = studio.tune.artist_links[0].artist_id
        _ok(studio.api.put("/api/v1/me/public-profile", json={**profile, "hidden_artist_ids": [str(artist)]}))
        assert obs.next("state")["state"] is None  # at once, not with the next track
        assert _hides(studio, overlay)
        source.frame(bass=1)
        obs.quiet("frame", "palette", "preset")
        _ok(studio.api.put("/api/v1/me/public-profile", json={**profile, "hidden_artist_ids": []}))
        assert obs.until("state", lambda s: s["state"])["track"]["title"] == "Night Drive"
        # an explicit track, with the option
        studio.other.explicit = True
        studio.db.commit()
        source.state(studio.other.id)
        assert obs.next("state")["state"] is None and eventually(lambda: _hides(studio, overlay))
        assert not _hides(studio, studio.overlay())  # another overlay without the option
        # a private session
        source.state(studio.tune.id)
        obs.until("state", lambda s: s["state"])
        _ok(studio.api.put("/api/v1/me/public-profile", json={"private_minutes": 5}))
        assert obs.next("state")["state"] is None and _hides(studio, overlay)
    source.gone()


def test_a_hidden_playlist(studio: Studio) -> None:
    playlist = _ok(studio.api.post("/api/v1/playlists", json={"name": "Secret"}), 201)["id"]
    _ok(studio.api.put("/api/v1/me/public-profile", json={"hidden_playlist_ids": [playlist]}))
    overlay = studio.overlay()
    studio.reports(studio.tune, source_kind="playlist", source_ref=playlist)
    assert _hides(studio, overlay)
    studio.reports(studio.tune, source_kind="album", source_ref=str(studio.tune.album_id))
    assert not _hides(studio, overlay)


# --- how it ends ----------------------------------------------------------------------------------------------------------------


def test_a_new_address_and_a_deleted_overlay(studio: Studio) -> None:
    source, overlay = studio.plays(), studio.overlay()
    with studio.shows(overlay) as obs:
        obs.until("state", lambda s: s["state"])
        assert _ok(studio.api.get(f"{URL}/{overlay['id']}"))["connected"] == 1
        fresh = _ok(studio.api.post(f"{URL}/{overlay['id']}/rotate"))
        assert obs.next("bye")["reason"] == "revoked" and obs.closed() == 4401
    _fails(studio.opens(overlay), 404, "not_found")
    with studio.shows(overlay) as obs:
        assert obs.next("bye")["reason"] == "unauthenticated" and obs.closed() == 4401
    with studio.shows(fresh) as obs:
        obs.until("state", lambda s: s["state"])
        assert studio.api.delete(f"{URL}/{overlay['id']}").status_code == 204
        assert obs.next("bye")["reason"] == "revoked" and obs.closed() == 4401
    _fails(studio.opens(fresh), 404, "not_found")
    source.gone()


def test_a_page_that_is_open_takes_over_changes(studio: Studio) -> None:
    source, overlay = studio.plays(), studio.overlay()
    phone = studio.plays(studio.other, studio.phone)
    source_track = "Morning"  # the phone took over
    with studio.shows(overlay) as obs:
        assert obs.until("state", lambda s: s["state"])["track"]["title"] == source_track
        options = {"player": str(studio.laptop.id), "show": {"artist": False}, "preset": PRESET}
        _ok(studio.api.patch(f"{URL}/{overlay['id']}", json={"options": options}))
        assert obs.next("overlay") == {"type": "overlay", "action": "reload"}
        track = obs.until("state", lambda s: s["state"] and s["track"]["title"] == "Night Drive")["track"]
        assert "artists" not in track
        page = _ok(studio.opens(overlay))
        assert page["track"]["title"] == "Night Drive" and page["preset"]["ref"] == PRESET
    source.gone()
    phone.gone()


def test_every_reason_is_the_same_404(studio: Studio, monkeypatch: pytest.MonkeyPatch) -> None:
    from sonara.services.vault import recovery_mode

    overlay = studio.overlay()
    messages = {
        _fails(studio.opens(t), 404, "not_found")["message"]
        for t in ("", "viz_nothing", "wgt_x", "viz_" + "x" * 500)
    }
    with TestClient(studio.app, base_url="http://testserver") as nobody:
        messages.add(_fails(nobody.get("/api/v1/public/visualizer/overlay"), 404, "not_found")["message"])
        # never in the address
        in_address = nobody.get(f"/api/v1/public/visualizer/overlay?token={token_of(overlay)}")
        messages.add(_fails(in_address, 404, "not_found")["message"])
    v.set_settings(studio.db, overlays=False)
    messages.add(_fails(studio.opens(overlay), 404, "not_found")["message"])
    assert _ok(studio.api.get(f"{URL}/{overlay['id']}"))["reason"] == "server"
    v.set_settings(studio.db, overlays=True)
    v.set_preferences(studio.db, studio.ana, privacy={"overlays": False})
    messages.add(_fails(studio.opens(overlay), 404, "not_found")["message"])
    assert _ok(studio.api.get(f"{URL}/{overlay['id']}"))["state"] == "off"
    v.set_preferences(studio.db, studio.ana, privacy={"overlays": True})
    _ok(studio.opens(overlay))
    with monkeypatch.context() as patch:
        patch.setattr(recovery_mode, "is_active", lambda *a, **k: True)
        messages.add(_fails(studio.opens(overlay), 404, "not_found")["message"])
    row = studio.db.scalars(select(WidgetToken)).one()
    row.revoked_at = row.created_at  # what a restored backup does to every address
    studio.db.commit()
    messages.add(_fails(studio.opens(overlay), 404, "not_found")["message"])
    listed = _ok(studio.api.get(f"{URL}/{overlay['id']}"))
    assert listed["state"] == "revoked" and listed["path"] is None
    back = _ok(studio.api.post(f"{URL}/{overlay['id']}/rotate"))
    assert back["state"] == "active" and _ok(studio.opens(back))
    v.deactivate(studio.db, studio.ana)
    messages.add(_fails(studio.opens(back), 404, "not_found")["message"])
    assert len(messages) == 1


def test_guessing_is_slow(studio: Studio, monkeypatch: pytest.MonkeyPatch) -> None:
    from sonara.api.v1 import visualizer_public

    monkeypatch.setattr(visualizer_public, "PER_IP", 3)
    for _ in range(3):
        _fails(studio.opens("viz_nothing"), 404, "not_found")
    _fails(studio.opens("viz_nothing"), 429, "rate_limited")


# --- templates ------------------------------------------------------------------------------------------------------------------


def test_an_overlay_from_a_template(studio: Studio) -> None:
    package = Package("open-sonara.corner", "1.0.0", "Corner")
    content = {"options": {"preset": PRESET, "width": 640, "height": 360}}
    first = overlays.install_template(studio.db, studio.ana, content, package)
    second = overlays.install_template(studio.db, studio.ana, content, package)
    studio.db.commit()
    assert first["overlay_id"] != second["overlay_id"] and first["name"] == "Corner"
    items = _ok(studio.api.get(URL))["items"]
    assert len(items) == 2 and items[0]["options"]["width"] == 640
    preset = v.make_preset(studio.db, studio.ana)
    for bad in ({}, {"options": 3}, {"options": {}, "script": "x"}, {"options": {"preset": f"preset:{preset.id}"}},
                {"options": {"player": str(studio.laptop.id)}}, {"options": {"width": 1}}):  # fmt: skip
        with pytest.raises(ValidationFailed):
            overlays.check_template(bad)
