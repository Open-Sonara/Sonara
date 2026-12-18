"""Covers of Sonara Blends (Phase 42) with a database: drawn in a job when what they show changed, never over an upload;
only albums and artists everybody may see and only people who are named; gone at once when someone isn't to be seen
anymore; designs from ``blend_artwork`` templates, uploads without their metadata, a module's cover, the recycle bin. What
is drawn from what: ``unit/test_blend_cover.py``."""

from __future__ import annotations

import base64
import io
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import Forbidden, ValidationFailed
from sonara.models import (
    Album,
    Artwork,
    AuditLog,
    Blend,
    BlendArtworkDesign,
    BlendEntry,
    BlendJob,
    Playlist,
    Track,
    User,
    VaultRecycleBin,
)
from sonara.services import templates
from sonara.services.blend import (
    access,
    artwork,
    config,
    consent,
    cover,
    extensions,
    jobs,
    library,
    service,
    signals,
)
from sonara.services.library import artwork as images
from sonara.services.modules import registry as module_registry
from sonara.services.vault import recovery_mode, recycle
from tests import blend_helpers as h
from tests import blend_library_helpers as lh
from tests.blend_automation_helpers import FakeBlendModule, blender, choose, extension, install
from tests.helpers import ApiClient, login

__all__ = ["blender"]

pytestmark = pytest.mark.integration

API = "/api/v1"


def _png(color: tuple[int, int, int], size: tuple[int, int] = (64, 64)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, "PNG")
    return out.getvalue()


def _album(db: Session, name: str, color: tuple[int, int, int], **more: Any) -> Track:
    track = h.song(db, f"{name} song", album=name, **more)
    album = db.get(Album, track.album_id)
    assert album is not None
    album.artwork_id = images.store_image(db, _png(color), source="embedded").id
    db.flush()
    return track


@pytest.fixture
def people(db: Session) -> dict[str, User]:
    return {n: h.make_user(db, n) for n in ("ana", "ben", "cleo")}


@pytest.fixture
def songs(db: Session) -> list[Track]:
    return [
        _album(db, "Red", (200, 0, 0)),
        _album(db, "Green", (0, 160, 0), explicit=True),
        _album(db, "Blue", (0, 0, 200)),
    ]


@pytest.fixture
def blend(db: Session, people: dict[str, User], songs: list[Track]) -> Blend:
    blend = h.make_blend(db, *people.values(), name="Road trip")
    h.snapshot(db, blend, [h.entry(s) for s in songs])
    db.commit()
    return blend


def _api(app: Any, name: str) -> ApiClient:
    return login(TestClient(app), name, h.PASSWORD)


def _choose(db: Session, blend: Blend, owner: User, **choice: Any) -> None:
    blend, granted = access.get_blend(db, owner, blend.id, "configure", lock=True)
    artwork.choose(db, blend, actor=owner, granted=granted, **choice)
    db.commit()


def _draw(db: Session, dispatched: list[Any]) -> list[str]:
    """Run the cover jobs that were queued, here (new ones too); returns their statuses. Other Blend jobs (a new member's
    taste profile, a refresh) stay where they are."""
    db.commit()
    statuses: list[str] = []
    for _ in range(100):
        found = next((m for m in dispatched if m[0] == jobs.TASK and _is_cover(db, m)), None)
        if found is None:
            break
        dispatched.remove(found)
        statuses.append(jobs.run(uuid.UUID(found[1]["job_id"]), worker_id="test"))
        db.commit()
    db.expire_all()
    return statuses


def _drawn(db: Session, blend: Blend) -> Artwork:
    db.refresh(blend)
    row = db.get(Artwork, blend.artwork_id) if blend.artwork_id is not None else None
    assert row is not None
    return row


def _tiles(db: Session, blend: Blend) -> list[str]:
    """What the cover shows now: the colors of its pictures, or the letters."""
    plan = artwork.drawing(db, blend)
    assert plan is not None
    out = []
    for tile in plan.drawing.tiles:
        if tile.picture is None:
            out.append(tile.letters)
            continue
        picture = artwork._open(db, tile.picture)
        assert picture is not None
        out.append("RGB"[max(range(3), key=lambda i: picture.convert("RGB").getpixel((5, 5))[i])])  # type: ignore[index]
    return out


def _files(row: Artwork) -> list[Path]:
    return [images.artwork_dir() / row.storage_path,
            *(images.artwork_dir() / images.thumbnail_relative_path(row.storage_path, s) for s in row.thumbnail_sizes)]  # fmt: skip


# --- choosing and drawing ---------------------------------------------------------------------------------------------


def test_a_cover_is_chosen_and_drawn(
    db: Session, app: Any, blend: Blend, people: dict[str, User], dispatched: list[Any]
) -> None:
    ana = _api(app, "ana")
    url = f"{API}/blends/{blend.id}/artwork"
    first = ana.get(url).json()
    assert (first["mode"], first["artwork_url"], first["state"]) == ("auto", None, "ready")
    assert len(first["cover_urls"]) == 3 and first["can_change"] and first["title_drawn"]
    assert [x["id"] for x in first["layouts"]] == list(cover.LAYOUTS)
    chosen = ana.put(url, json={"mode": "generated", "layout": "mosaic"})
    assert chosen.status_code == 200 and chosen.json()["state"] == "drawing"
    assert _draw(db, dispatched) == ["completed"]
    shown = _api(app, "ben").get(url).json()
    assert shown["state"] == "ready" and not shown["can_change"] and shown["cover_urls"] == []
    picture = ana.get(shown["artwork_url"])
    with Image.open(io.BytesIO(picture.content)) as image:
        assert image.size == (cover.SIZE, cover.SIZE)
    assert ana.get(f"{API}/blends/{blend.id}").json()["artwork_url"] == shown["artwork_url"]
    assert "inputs_hash" not in str(ana.get(f"{API}/blends/{blend.id}").json())
    # back to the mosaic: the picture is deleted
    row = _drawn(db, blend)
    cover_id, files = row.id, _files(row)
    assert row.source == "generated" and all(f.is_file() for f in files)
    assert ana.delete(url).json()["mode"] == "auto"
    db.expire_all()
    assert db.get(Artwork, cover_id) is None and not any(f.exists() for f in files)
    assert ana.get(shown["artwork_url"]).status_code == 404


def test_who_may_change_it(db: Session, app: Any, blend: Blend, people: dict[str, User]) -> None:
    h.make_user(db, "eve")
    url = f"{API}/blends/{blend.id}/artwork"
    ben, eve = _api(app, "ben"), _api(app, "eve")
    file = {"file": ("a.png", _png((1, 2, 3)), "image/png")}
    for api, code in ((ben, 403), (eve, 404)):
        assert api.put(url, json={"mode": "generated"}).status_code == code
        assert api.post(url, files=file).status_code == code
        assert api.delete(url).status_code == code
        assert api.post(f"{url}/refresh").status_code == code
    assert eve.get(url).status_code == 404 and ben.get(url).status_code == 200
    # the mosaic and uploads aren't drawn
    refused = _api(app, "ana").post(f"{url}/refresh")
    assert refused.status_code == 409 and refused.json()["error"]["details"]["reason"] == "not_drawn"


def test_a_preview_before_choosing(db: Session, app: Any, blend: Blend, people: dict[str, User]) -> None:
    """What a layout or a design would look like, before it's chosen: the picture everybody would get, nothing stored."""
    url = f"{API}/blends/{blend.id}/artwork/preview"
    ana = _api(app, "ana")
    shown = ana.get(url, params={"layout": "initials", "show_title": "false"})
    assert shown.status_code == 200 and shown.headers["content-type"] == "image/png"
    assert "no-store" in shown.headers["cache-control"]
    with Image.open(io.BytesIO(shown.content)) as image:
        assert image.size == (artwork.PREVIEW_EDGE, artwork.PREVIEW_EDGE)
    people["cleo"].restrictions = {"hide_explicit": True}
    db.commit()
    plan = cover.compose(cover.LAYOUTS["mosaic"], artwork._parts(db, blend, cover.LAYOUTS["mosaic"]))
    assert len(plan.tiles) == 2  # Green is explicit: not for Cleo, so for nobody, in a preview too
    assert ana.get(url, params={"layout": "mosaic"}).status_code == 200
    mine = artwork.save_design(db, people["ana"], _manifest()["content"])
    bens = artwork.save_design(db, people["ben"], _manifest()["content"])
    db.commit()
    assert ana.get(url, params={"design_id": str(mine.id)}).status_code == 200
    assert ana.get(url, params={"design_id": str(bens.id)}).status_code == 404
    assert ana.get(url, params={"layout": "hearts"}).status_code == 422
    db.expire_all()
    stored = db.get(Blend, blend.id)
    assert stored is not None and stored.artwork_id is None and config.load(stored).artwork.mode == "auto"
    # only who may change the cover, and nobody outside the Blend
    h.make_user(db, "eve")
    assert _api(app, "ben").get(url).status_code == 403
    assert _api(app, "eve").get(url).status_code == 404


def test_the_audit_log_doesnt_name_an_anonymous_owner(
    db: Session, app: Any, blend: Blend, people: dict[str, User]
) -> None:
    url = f"{API}/blends/{blend.id}/artwork"
    _api(app, "ana").put(url, json={"mode": "generated"})
    h.share(db, blend, people["ana"], anonymous=True)
    _api(app, "ana").put(url, json={"show_title": False})
    rows = db.scalars(
        select(AuditLog).where(AuditLog.action == "blend.cover").order_by(AuditLog.created_at)
    ).all()
    assert [r.actor_id for r in rows] == [people["ana"].id, None]
    assert all(r.details == {"mode": "generated"} for r in rows)


def test_drawn_again_only_when_it_looks_different(
    db: Session, blend: Blend, people: dict[str, User], songs: list[Track], dispatched: list[Any]
) -> None:
    _choose(db, blend, people["ana"], mode="generated")
    assert _draw(db, dispatched) == ["completed"]
    before = _drawn(db, blend).id
    snapshot_id = blend.current_snapshot_id
    assert snapshot_id is not None
    # the same covers in another playlist, and a track without a cover: nothing to do
    again = h.snapshot(db, blend, [*(h.entry(s) for s in songs), h.entry(h.song(db, "No cover"))])
    signals.send(db, blend, "generated", job_id=None, snapshot_id=again.id)
    assert _draw(db, dispatched) == [] and _drawn(db, blend).id == before
    # someone joins: their initials aren't on this one
    h.join(db, blend, h.make_user(db, "dan"))
    signals.send(db, blend, "member_joined", member_id=h.member(db, blend, people["ben"]).id)
    assert _draw(db, dispatched) == []
    # a track is taken out of the playlist by hand
    entry = db.scalar(
        select(BlendEntry).where(BlendEntry.snapshot_id == again.id, BlendEntry.track_id == songs[0].id)
    )
    assert entry is not None
    entry.removed_at = func.now()
    db.flush()
    signals.send(db, blend, "playlist_changed", snapshot_id=again.id)
    assert _draw(db, dispatched) == ["completed"] and _drawn(db, blend).id != before
    assert db.get(Artwork, before) is None
    # the name is on it
    second = _drawn(db, blend).id
    blend, granted = access.get_blend(db, people["ana"], blend.id, "configure", lock=True)
    service.update_settings(db, blend, {"name": "Winter"}, actor=people["ana"], granted=granted)
    assert _draw(db, dispatched) == ["completed"] and _drawn(db, blend).id != second
    _choose(db, blend, people["ana"], show_title=False)
    assert _draw(db, dispatched) == ["completed"]
    third, version = _drawn(db, blend).id, blend.version
    blend, granted = access.get_blend(db, people["ana"], blend.id, "configure", lock=True)
    service.update_settings(db, blend, {"name": "Summer"}, actor=people["ana"], granted=granted)
    assert _draw(db, dispatched) == [] and _drawn(db, blend).id == third
    # asked for: drawn, and the same
    db.refresh(blend)
    assert artwork.refresh(db, blend) is None and artwork.refresh(db, blend, force=True) is not None
    assert _draw(db, dispatched) == ["completed"] and _drawn(db, blend).id == third
    assert blend.version == version + 1  # drawing isn't a change somebody else could run into


def test_a_change_while_it_is_drawn(
    db: Session, blend: Blend, people: dict[str, User], dispatched: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _choose(db, blend, people["ana"], mode="generated")
    titles: list[str] = []
    real = cover.draw

    def draw(drawing: cover.Drawing, open_picture: Any) -> bytes:
        titles.append(drawing.title)
        if len(titles) == 1:
            blend.name = "Winter"
            db.commit()
        return real(drawing, open_picture)

    monkeypatch.setattr(cover, "draw", draw)
    assert _draw(db, dispatched) == ["completed"]
    assert titles == ["Road trip", "Winter"]
    plan = artwork.drawing(db, blend)
    assert plan is not None and config.load(blend).artwork.inputs_hash == plan.digest


# --- what may be on it ------------------------------------------------------------------------------------------------


def test_only_what_every_participant_may_see(
    db: Session, blend: Blend, people: dict[str, User], dispatched: list[Any]
) -> None:
    _choose(db, blend, people["ana"], mode="generated")
    assert _draw(db, dispatched) == ["completed"]
    assert _tiles(db, blend) == ["R", "G", "B"]
    before = _drawn(db, blend).id
    people["cleo"].restrictions = {"hide_explicit": True}
    db.commit()
    assert _tiles(db, blend) == ["R", "B"]  # Green is explicit: not for Cleo, so for nobody
    signals.send(db, blend, "playlist_changed", snapshot_id=blend.current_snapshot_id)
    assert _draw(db, dispatched) == ["completed"] and _drawn(db, blend).id != before
    # Cleo leaves: everyone who is left may see it
    lh.leaves(db, blend, people["cleo"])
    assert _tiles(db, blend) == ["R", "G", "B"]


def test_artists_come_from_the_playlist(db: Session, blend: Blend, people: dict[str, User]) -> None:
    track = h.song(db, "Sung", artist="Singer")
    singer = track.primary_artists[0]
    singer.artwork_id = images.store_image(db, _png((10, 200, 10)), source="cover_art_archive").id
    h.snapshot(db, blend, [h.entry(track)])
    _choose(db, blend, people["ana"], mode="generated", layout="artists")
    assert _tiles(db, blend) == ["G"]


def test_initials_only_of_people_who_are_named(
    db: Session, blend: Blend, people: dict[str, User], dispatched: list[Any]
) -> None:
    ana, ben, cleo = people["ana"], people["ben"], people["cleo"]
    _choose(db, blend, ana, mode="generated", layout="initials")
    assert _draw(db, dispatched) == ["completed"]
    assert sorted(_tiles(db, blend)) == sorted(cover.initials(p.display_name) for p in (ana, ben, cleo))
    first = _drawn(db, blend)
    first_id, files = first.id, _files(first)
    # a kept playlist shows the cover too
    keep = h.keep(db, blend, ana)
    keep.artwork_id = first_id
    db.commit()

    # Cleo becomes anonymous: the old picture is gone before anything new is drawn
    consent.change(db, blend, h.member(db, blend, cleo), consent.Choices(anonymous=True))
    db.commit()
    db.expire_all()
    assert (
        blend.artwork_id is None and db.get(Artwork, first_id) is None and not any(f.exists() for f in files)
    )
    assert db.get(Playlist, keep.id).artwork_id is None  # type: ignore[union-attr]
    assert _draw(db, dispatched) == ["completed"]
    letters = [cover.initials(p.display_name) for p in (ana, ben)]
    assert _tiles(db, blend) == [*letters, "+1"]

    # Ben leaves
    second = _drawn(db, blend).id
    lh.leaves(db, blend, ben)
    db.expire_all()
    assert blend.artwork_id is None and db.get(Artwork, second) is None
    assert _draw(db, dispatched) == ["completed"] and _tiles(db, blend) == [letters[0], "+1"]


def test_a_cover_with_initials_reaches_no_playlist_that_can_be_shared(
    db: Session, app: Any, blend: Blend, people: dict[str, User], dispatched: list[Any]
) -> None:
    """Kept copies show the covers of their tracks, never the Blend's, and its picture can't be uploaded as a playlist's
    cover. A copy that has it anyway (from before) loses it when it stops following the Blend: an ordinary playlist can be
    shared, made public and copied. An old picture nothing else shows goes then."""
    ana, ben, cleo = people["ana"], people["ben"], people["cleo"]
    _choose(db, blend, ana, mode="generated", layout="initials")
    assert _draw(db, dispatched) == ["completed"]
    drawn = _drawn(db, blend)
    first, picture = drawn.id, (images.artwork_dir() / drawn.storage_path).read_bytes()
    apis = {p.username: _api(app, p.username) for p in (ben, cleo)}
    kept = {}
    for name, api in apis.items():
        answer = api.put(f"{API}/blends/{blend.id}/keep", json={"keep": True})
        assert answer.status_code == 200 and answer.json()["playlist_id"], answer.text
        kept[name] = uuid.UUID(answer.json()["playlist_id"])
        assert (
            api.get(f"{API}/playlists/{kept[name]}").json()["artwork_url"] is None
        )  # the mosaic of its tracks
    mine = apis["ben"].post(f"{API}/playlists", json={"name": "Mine"}).json()["id"]
    for target in (kept["ben"], mine):
        sent = apis["ben"].put(
            f"{API}/playlists/{target}/artwork", files={"file": ("c.png", picture, "image/png")}
        )
        assert sent.status_code == 409, sent.text
    # copies from before carry it, and the Blend draws another one: the old picture stays for them
    for name in ("ben", "cleo"):
        db.get(Playlist, kept[name]).artwork_id = first  # type: ignore[union-attr]
    db.commit()
    _choose(db, blend, ana, mode="generated", layout="gradient")
    assert _draw(db, dispatched) == ["completed"] and _drawn(db, blend).id != first
    files = _files(db.get(Artwork, first))  # type: ignore[arg-type]
    shared = apis["ben"].patch(f"{API}/playlists/{kept['ben']}", json={"visibility": "authenticated"})
    assert shared.status_code == 403  # not while a Blend keeps it
    lh.leaves(db, blend, ben)
    db.expire_all()
    assert db.get(Playlist, kept["ben"]).artwork_id is None and db.get(Artwork, first) is not None  # type: ignore[union-attr]
    shared = apis["ben"].patch(f"{API}/playlists/{kept['ben']}", json={"visibility": "authenticated"})
    assert shared.status_code == 200 and shared.json()["artwork_url"] is None, shared.text
    copy = apis["ben"].post(f"{API}/playlists/{kept['ben']}/duplicate", json={})
    assert copy.status_code == 201 and copy.json()["artwork_url"] is None, copy.text
    # the last copy that showed it lets go: the picture goes
    lh.leaves(db, blend, cleo)
    db.expire_all()
    assert db.get(Playlist, kept["cleo"]).artwork_id is None and db.get(Artwork, first) is None  # type: ignore[union-attr]
    assert not any(f.exists() for f in files)


def test_someone_leaving_doesnt_take_a_cover_without_people(
    db: Session, blend: Blend, people: dict[str, User], dispatched: list[Any]
) -> None:
    _choose(db, blend, people["ana"], mode="generated", layout="mosaic")
    _draw(db, dispatched)
    before = _drawn(db, blend).id
    lh.leaves(db, blend, people["ben"])
    assert _draw(db, dispatched) == [] and _drawn(db, blend).id == before


def test_a_picture_with_a_missing_file(
    db: Session, blend: Blend, people: dict[str, User], songs: list[Track], dispatched: list[Any]
) -> None:
    album = db.get(Album, songs[0].album_id)
    assert album is not None and album.artwork_id is not None
    for file in _files(db.get(Artwork, album.artwork_id)):  # type: ignore[arg-type]
        file.unlink()
    _choose(db, blend, people["ana"], mode="generated")
    assert _draw(db, dispatched) == ["completed"] and _drawn(db, blend)


# --- a picture of one's own -------------------------------------------------------------------------------------------


def test_an_upload_stays_until_something_else_is_chosen(
    db: Session, app: Any, blend: Blend, people: dict[str, User], dispatched: list[Any]
) -> None:
    ana = _api(app, "ana")
    url = f"{API}/blends/{blend.id}/artwork"
    photo = Image.new("RGB", (2000, 1000), (9, 99, 199))
    exif = photo.getexif()
    exif[0x0112], exif[0x010F] = 6, "Camera of Ana"  # lying on its side
    data = io.BytesIO()
    photo.save(data, "JPEG", exif=exif)
    sent = ana.post(url, files={"file": ("photo.jpg", data.getvalue(), "image/jpeg")})
    assert sent.status_code == 200 and sent.json()["mode"] == "uploaded", sent.text
    stored = ana.get(sent.json()["artwork_url"]).content
    with Image.open(io.BytesIO(stored)) as image:
        assert image.size == (800, 1600) and not dict(image.getexif())
    assert b"Camera" not in stored
    # nothing draws over it
    signals.send(db, blend, "playlist_changed", snapshot_id=blend.current_snapshot_id)
    lh.leaves(db, blend, people["ben"])
    assert artwork.refresh(db, blend, force=True) is None and _draw(db, dispatched) == []
    first = _drawn(db, blend).id
    # another one replaces it; the same again changes nothing
    second = {"file": ("b.png", _png((5, 6, 7)), "image/png")}
    assert ana.post(url, files=second).json()["mode"] == "uploaded"
    db.expire_all()
    assert _drawn(db, blend).id != first and db.get(Artwork, first) is None
    current = _drawn(db, blend).id
    assert ana.post(url, files=second).status_code == 200
    assert _drawn(db, blend).id == current
    # used elsewhere too: kept when the Blend lets go of it
    playlist = h.keep(db, blend, people["cleo"])
    playlist.artwork_id = current
    db.commit()
    assert (
        ana.put(url, json={"mode": "generated"}).json()["artwork_url"] is not None
    )  # until the new one is there
    assert _draw(db, dispatched) == ["completed"]
    assert _drawn(db, blend).source == "generated" and db.get(Artwork, current) is not None


def test_not_every_file_is_a_picture(db: Session, app: Any, blend: Blend) -> None:
    ana = _api(app, "ana")
    url = f"{API}/blends/{blend.id}/artwork"
    for data in (b"", b"<svg xmlns='http://www.w3.org/2000/svg'/>", _png((1, 1, 1), (8, 8))):
        refused = ana.post(url, files={"file": ("x.png", data, "image/png")})
        assert refused.status_code == 422 and "file" in refused.json()["error"]["details"]["fields"]
    # nor can one be claimed
    for choice in (
        {"mode": "uploaded"},
        {"mode": "template"},
        {"mode": "template", "template_id": str(uuid.uuid4())},
    ):
        refused = ana.patch(f"{API}/blends/{blend.id}", json={"artwork": choice})
        assert refused.status_code == 422, refused.text
    made = ana.post(
        f"{API}/blends", json={"name": "X", "type": "group", "settings": {"artwork": {"mode": "uploaded"}}}
    )
    assert made.status_code == 422, made.text


# --- designs ----------------------------------------------------------------------------------------------------------


def _manifest(**changes: Any) -> dict[str, Any]:
    design = {"layout": {"kind": "row", "tiles": 3, "gap": 10}, "text": {"position": "top"}}
    content = {"format": cover.FORMAT, "version": 1, "name": "Stripes", "description": "", "design": design}
    return {"id": "io.github.someone.stripes", "kind": "blend_artwork", "name": "Stripes", "version": "1.0.0",
            "content": {**content, **changes}}  # fmt: skip


def test_a_template_becomes_a_design_and_a_blend_gets_a_copy(
    db: Session, app: Any, blend: Blend, people: dict[str, User], dispatched: list[Any]
) -> None:
    assert "blend_artwork" in module_registry.TEMPLATE_KINDS
    ana = people["ana"]
    applied = templates.apply(db, ana, templates.validate(_manifest()))
    db.commit()
    assert applied["kind"] == "blend_artwork" and applied["name"] == "Stripes"
    api, url = _api(app, "ana"), f"{API}/blends/{blend.id}/artwork"
    [mine] = api.get(f"{API}/blends/artwork/designs").json()["items"]
    assert mine["id"] == applied["design_id"] and mine["template_id"] == "io.github.someone.stripes"
    assert cover.parse(mine["content"])[0] == "Stripes"
    assert db.get(Blend, blend.id).artwork_id is None  # type: ignore[union-attr]  # nothing changed by itself
    chosen = api.put(url, json={"design_id": mine["id"]}).json()
    assert chosen["mode"] == "template" and chosen["design"] == {"name": "Stripes", "description": ""}
    assert _draw(db, dispatched) == ["completed"]
    drawn = _drawn(db, blend).id
    # deleting one's own leaves the Blend's copy; choosing the same again changes nothing
    assert api.put(url, json={"design_id": mine["id"]}).status_code == 200
    assert _draw(db, dispatched) == []
    assert api.delete(f"{API}/blends/artwork/designs/{mine['id']}").json() == {"deleted": True}
    assert api.get(f"{API}/blends/artwork/designs").json()["items"] == []
    assert api.get(url).json()["design"]["name"] == "Stripes" and _drawn(db, blend).id == drawn
    # and back to it after something else
    assert api.put(url, json={"mode": "generated", "layout": "gradient"}).json()["design"] is None
    assert api.put(url, json={"mode": "template"}).json()["design"]["name"] == "Stripes"


def test_designs_are_ones_own(db: Session, app: Any, blend: Blend, people: dict[str, User]) -> None:
    bens = artwork.save_design(db, people["ben"], _manifest()["content"])
    db.commit()
    ana = _api(app, "ana")
    assert ana.get(f"{API}/blends/artwork/designs").json()["items"] == []
    assert ana.delete(f"{API}/blends/artwork/designs/{bens.id}").status_code == 404
    assert ana.put(f"{API}/blends/{blend.id}/artwork", json={"design_id": str(bens.id)}).status_code == 404
    wrong = {"mode": "auto", "design_id": str(bens.id)}
    assert ana.put(f"{API}/blends/{blend.id}/artwork", json=wrong).status_code == 422
    patched = ana.patch(
        f"{API}/blends/{blend.id}", json={"artwork": {"mode": "template", "template_id": str(bens.id)}}
    )
    assert patched.status_code == 422
    made = ana.post(f"{API}/blends/artwork/designs", json={"content": _manifest()["content"], "name": "Mine"})
    assert made.status_code == 201 and made.json()["name"] == "Mine"
    bad = _manifest(design={"image": "https://example.com/a.png"})["content"]
    refused = ana.post(f"{API}/blends/artwork/designs", json={"content": bad})
    assert (
        refused.status_code == 422 and "content.design.image" in refused.json()["error"]["details"]["fields"]
    )


def test_applying_a_design_template_needs_blend(
    db: Session, people: dict[str, User], monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = templates.validate(_manifest())
    with pytest.raises(ValidationFailed):
        templates.validate(_manifest(design={"layout": {"kind": "spiral"}}))
    kid = h.make_user(db, "kid", role="restricted")
    assert not kid.has_permission("blend.use")
    with pytest.raises(Forbidden):
        templates.apply(db, kid, manifest)
    monkeypatch.setattr(artwork, "MAX_DESIGNS", 1)
    templates.apply(db, people["ana"], manifest)
    with pytest.raises(Exception, match="up to 1 cover designs"):
        templates.apply(db, people["ana"], manifest)
    h.set_settings(db, enabled=False)
    with pytest.raises(Exception, match="turned off"):
        templates.apply(db, people["ben"], manifest)


# --- modules ----------------------------------------------------------------------------------------------------------


@pytest.fixture
def allowing(db: Session, blend: Blend, people: dict[str, User]) -> None:
    """Everyone allows extensions and has a taste of their own: a module is asked about them."""
    rock = h.genre(db, "Rock")
    for user in people.values():
        h.share(db, blend, user, modules=True)
        h.store_profile(db, user, h.make_profile(genres={rock: 1}))


def test_a_module_draws_it_or_sonara_does(
    db: Session,
    blend: Blend,
    people: dict[str, User],
    songs: list[Track],
    dispatched: list[Any],
    blender: FakeBlendModule,
    allowing: None,
) -> None:
    """Through the real ``extensions.run``, a module over HTTP: its picture, or Sonara's own when it fails, and the job
    says so. Only a cover extension makes the cover drawn again with each playlist, and a design is drawn as it is."""
    install(db, extension("artwork", "cover"), extension("strategy", "rank"))
    blender.answers["cover"] = {"png": base64.b64encode(_png((250, 250, 0), (300, 300))).decode()}
    _choose(db, blend, people["ana"], mode="generated")
    assert _draw(db, dispatched) == ["completed"] and blender.calls == []  # none chosen: no module is asked
    first = _drawn(db, blend).id
    # a strategy draws no covers: the cover stays as it is, also with the next playlist of the same music
    choose(db, blend, "rank")
    signals.send(db, blend, "updated", fields=("rules",))
    h.snapshot(db, blend, [h.entry(s) for s in songs])
    signals.send(db, blend, "playlist_changed", snapshot_id=blend.current_snapshot_id)
    assert _draw(db, dispatched) == [] and _drawn(db, blend).id == first and blender.calls == []
    choose(db, blend, "rank", "cover")
    signals.send(db, blend, "updated", fields=("rules",))
    assert _draw(db, dispatched) == ["completed"]
    (call,) = blender.calls
    assert (
        call["path"] == f"/sonara/v1/blend/cover/{extensions.BLEND_KINDS['artwork']}" and call["user"] is None
    )
    assert call["body"]["size"] == cover.SIZE and len(call["body"]["participants"]) == 3
    assert not any(
        name in call["raw"] for name in ("Ana", "Ben", "Cleo", "Road trip", "Red")
    )  # no names, no titles
    assert (_drawn(db, blend).width, _drawn(db, blend).height) == (300, 300)
    # with the next playlist it fails: Sonara's own, and the job says so
    blender.answers["cover"] = 500
    h.snapshot(db, blend, [h.entry(h.song(db, "Else"))])
    signals.send(db, blend, "generated", job_id=None, snapshot_id=blend.current_snapshot_id)
    assert _draw(db, dispatched) == ["completed"] and _drawn(db, blend).width == cover.SIZE
    assert len(blender.calls) == 2
    last = db.scalar(
        select(BlendJob).where(BlendJob.kind == "artwork").order_by(BlendJob.created_at.desc()).limit(1)
    )
    assert last is not None and last.result["warnings"] == ["module_failed:cover"]
    # a design somebody chose is drawn as it is
    _choose(db, blend, people["ana"],
            design_id=artwork.save_design(db, people["ana"], _manifest()["content"]).id)  # fmt: skip
    assert _draw(db, dispatched) == ["completed"] and len(blender.calls) == 2


# --- the Vault --------------------------------------------------------------------------------------------------------


def test_a_blend_from_the_recycle_bin_draws_its_cover_again(
    db: Session, blend: Blend, people: dict[str, User], dispatched: list[Any]
) -> None:
    ana = people["ana"]
    design = artwork.save_design(db, ana, _manifest()["content"])
    _choose(db, blend, ana, design_id=design.id)
    _draw(db, dispatched)
    cover_id, blend_id = _drawn(db, blend).id, blend.id
    service.delete(db, blend, actor=ana)
    db.commit()
    db.expire_all()
    assert db.get(Artwork, cover_id) is None
    entry = db.scalar(select(VaultRecycleBin).where(VaultRecycleBin.entity_type == "blend"))
    assert entry is not None
    recycle.restore(db, entry.id, actor=ana)
    db.commit()
    assert "completed" in _draw(db, dispatched)
    back = db.get(Blend, blend_id)
    assert back is not None and _drawn(db, back).source == "generated"
    assert (
        db.scalar(select(BlendArtworkDesign.name).where(BlendArtworkDesign.blend_id == blend_id)) == "Stripes"
    )


def _is_cover(db: Session, message: tuple[str, dict[str, Any]]) -> bool:
    job = db.get(BlendJob, uuid.UUID(message[1]["job_id"]))
    return job is not None and job.kind == "artwork"


def test_an_upload_comes_back_from_the_recycle_bin(
    db: Session, app: Any, blend: Blend, people: dict[str, User]
) -> None:
    url = f"{API}/blends/{blend.id}/artwork"
    _api(app, "ana").post(url, files={"file": ("b.png", _png((5, 6, 7)), "image/png")})
    cover_id, blend_id = _drawn(db, blend).id, blend.id
    service.delete(db, blend, actor=people["ana"])
    db.commit()
    entry = db.scalar(select(VaultRecycleBin).where(VaultRecycleBin.entity_type == "blend"))
    assert entry is not None
    recycle.restore(db, entry.id, actor=people["ana"])
    db.commit()
    db.expire_all()
    back = db.get(Blend, blend_id)
    assert back is not None and back.artwork_id == cover_id and config.load(back).artwork.mode == "uploaded"


def test_nothing_is_drawn_while_the_server_recovers(
    db: Session, blend: Blend, people: dict[str, User], dispatched: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(recovery_mode, "is_active", lambda db: True)
    _choose(db, blend, people["ana"], mode="generated")
    assert not any(m[0] == jobs.TASK and _is_cover(db, m) for m in dispatched)
    waiting = db.scalar(select(BlendJob).where(BlendJob.kind == "artwork"))
    assert (
        waiting is not None and waiting.status == "queued"
    )  # ``jobs.reconcile`` sends it once the server is in use


def test_the_old_owners_designs_stay_theirs(db: Session, blend: Blend, people: dict[str, User]) -> None:
    ana = people["ana"]
    design = artwork.save_design(db, ana, _manifest()["content"])
    _choose(db, blend, ana, design_id=design.id)
    lh.leaves(db, blend, ana)
    assert [d.id for d in artwork.designs(db, ana)] == [design.id]
    assert (
        artwork.design_of(db, blend) == cover.parse(_manifest()["content"])[2]
    )  # the Blend still has its copy
    assert library.owner_of(db, blend) is None
