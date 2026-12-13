"""Sonara Time Machine (Phase 41), personal area: life chapters (approximate dates, the ``chapter:`` period, the
periods extra, timeline markers, events), memories (references of every kind as they read now, from their snapshot
when the target is gone, without a name when restrictions hide it; filters; the overview block; reminders), images
(re-encoded, private, deduplicated, released with their last reference, refused to demo guests) and exclusions.
Another person's ids answer 404 everywhere. Sessions and listening eras belong to other areas: their lookups are
faked here.
"""

from __future__ import annotations

import io
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.errors import NotFound
from sonara.core.timeutil import utcnow
from sonara.models import (
    ListeningEvent,
    TimeMachineComparison,
    TimeMachineEra,
    TimeMachineImage,
    TimeMachineMemory,
    TimeMachineRef,
    Track,
    User,
)
from sonara.services.playlists import create_playlist
from sonara.services.timemachine import eras, events, images, keys, sessions
from tests.helpers import ApiClient, complete_setup, login
from tests.timemachine_helpers import (
    PASSWORD,
    WEST,
    Play,
    make_artist,
    make_external,
    make_track,
    make_user,
    seed_events,
)

pytestmark = pytest.mark.integration

API = "/api/v1"
TM = f"{API}/timemachine"


def west(y: int, m: int, d: int, h: int = 12) -> datetime:
    return datetime(y, m, d, h, tzinfo=ZoneInfo(WEST))


def fake_session(
    db: Session, sc: Any, session_id: uuid.UUID, *, gap_min: int | None = None
) -> dict[str, Any]:
    """BM's ``sessions.get`` stand-in: the contract's keys for a session that starts at the event."""
    event = db.get(ListeningEvent, session_id)
    if event is None or event.user_id != sc.user_id:
        raise NotFound("Session not found.")
    start = event.started_at
    return {"id": session_id, "day": start.astimezone(ZoneInfo(sc.tz)).date(), "start": start,
            "end": start + timedelta(minutes=40), "approximate": False, "plays": 3, "listened_ms": 540_000,
            "unknown_durations": 0, "sources": ["native"], "reconstructed": True, "gap": gap_min}  # fmt: skip


def fake_era(db: Session, user: User, era_id: uuid.UUID) -> TimeMachineEra:
    row = db.get(TimeMachineEra, era_id)
    if row is None or row.user_id != user.id:
        raise NotFound("Listening era not found.")
    return row


@pytest.fixture
def people(client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setattr(sessions, "get", fake_session)
    monkeypatch.setattr(eras, "get_era", fake_era)
    admin = complete_setup(client)
    owner = db.scalar(select(User).where(User.username == "admin"))
    assert owner is not None
    assert admin.put(f"{API}/me/preferences", json={"timezone": WEST}).status_code == 200
    make_user(db, "other", tz=WEST)
    other = login(TestClient(client.app, base_url="http://testserver"), "other", PASSWORD)
    return {"admin": admin, "owner": owner, "other": other, "client": client}


def spy(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[tuple[str, dict[str, Any]]]]:
    seen: dict[str, list[tuple[str, dict[str, Any]]]] = {"emitted": [], "published": []}
    emit, publish = events.emit, events.publish

    def emitted(db: Session, user_id: uuid.UUID, name: str, payload: dict[str, Any]) -> None:
        seen["emitted"].append((name, payload))
        emit(db, user_id, name, payload)

    def published(db: Session, user_id: uuid.UUID | None, kind: str, payload: dict[str, Any]) -> None:
        seen["published"].append((kind, payload))
        publish(db, user_id, kind, payload)

    monkeypatch.setattr(events, "emit", emitted)
    monkeypatch.setattr(events, "publish", published)
    return seen


def image_bytes(size: tuple[int, int] = (64, 48), fmt: str = "PNG", color: str = "red", **save: Any) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, fmt, **save)
    return buffer.getvalue()


def upload(api: ApiClient, data: bytes, name: str = "photo.png") -> Any:
    return api.post(f"{TM}/images", files={"file": (name, data, "application/octet-stream")})


# --- life chapters --------------------------------------------------------------------------------------------------


def test_life_chapters_have_approximate_dates_and_are_periods(
    people: dict[str, Any], db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin: ApiClient = people["admin"]
    other: ApiClient = people["other"]
    seen = spy(monkeypatch)
    r = admin.post(f"{TM}/chapters", json={"title": "University years", "start": "2015-09", "end": "2019",
                                           "tags": ["Study", " study ", "Lisbon"], "description": "Lectures",
                                           "notes": "Private notes"})  # fmt: skip
    assert r.status_code == 201, r.text
    uni = r.json()
    assert (uni["start"], uni["end"], uni["start_day"], uni["end_day"]) == ("2015-09", "2019", "2015-09-01",
                                                                            "2019-12-31")  # fmt: skip
    assert (uni["start_precision"], uni["end_precision"], uni["ongoing"]) == ("month", "year", False)
    assert uni["label"] == "September 2015 to 2019" and uni["tags"] == ["study", "lisbon"]
    assert uni["period"] == f"chapter:{uni['id']}" and uni["refs"] == [] and uni["image"] is None
    assert seen["emitted"] == [("timemachine.chapter_created",
                                {"chapter_id": uuid.UUID(uni["id"]), "start_day": date(2015, 9, 1),
                                 "end_day": date(2019, 12, 31)})]  # fmt: skip
    assert ("timemachine.memory.updated", {"chapter_id": uuid.UUID(uni["id"]), "action": "created"}) in seen[
        "published"]  # fmt: skip
    lisbon = admin.post(f"{TM}/chapters", json={"title": "Lisbon", "start": "2020-03-14"}).json()
    assert lisbon["ongoing"] is True and lisbon["label"] == "Since 14 March 2020" and lisbon["end"] is None
    for bad in ({"title": "x", "start": "2015-13"}, {"title": "x", "start": "2016", "end": "2015"},
                {"title": "", "start": "2015"}, {"title": "x"}, {"title": "x", "start": "1850"}):  # fmt: skip
        assert admin.post(f"{TM}/chapters", json=bad).status_code == 422, bad

    listed = admin.get(f"{TM}/chapters").json()["items"]
    assert [c["title"] for c in listed] == ["Lisbon", "University years"]  # newest start first
    assert listed[1]["refs_count"] == 0 and "refs" not in listed[1]
    assert [c["title"] for c in admin.get(f"{TM}/chapters", params={"tag": "STUDY"}).json()["items"]] == [
        "University years"]  # fmt: skip
    assert [c["title"] for c in admin.get(f"{TM}/chapters", params={"first": "2020-01-01"}).json()["items"]] == [
        "Lisbon"]  # fmt: skip
    assert [c["title"] for c in admin.get(f"{TM}/chapters", params={"last": "2016-01-01"}).json()["items"]] == [
        "University years"]  # fmt: skip

    # a period: resolved for its owner only, listed with the periods, drawn on the timeline
    resolved = admin.get(f"{TM}/periods/resolve", params={"period": uni["period"]})
    assert resolved.status_code == 200, resolved.text
    item = resolved.json()["items"][0]
    assert (item["start_day"], item["end_day"], item["label"]) == (
        "2015-09-01",
        "2019-12-31",
        "University years",
    )
    assert other.get(f"{TM}/periods/resolve", params={"period": uni["period"]}).status_code == 404
    extra = admin.get(f"{TM}/periods").json()["extra"]["chapters"]
    assert [e["spec"] for e in extra] == [lisbon["period"], uni["period"]]
    assert other.get(f"{TM}/periods").json()["extra"]["chapters"] == []
    timeline = admin.get(
        f"{TM}/timeline", params={"zoom": "year", "start": "2019-01-01", "end": "2019-12-31"}
    )
    marks = [m for m in timeline.json()["markers"] if m["kind"] == "chapter"]
    assert marks == [{"kind": "chapter", "day": "2015-09-01", "end_day": "2019-12-31", "label": "University years",
                      "id": uni["id"], "count": None}]  # fmt: skip

    # changes: the fields given; an end of null makes it ongoing
    changed = admin.patch(
        f"{TM}/chapters/{uni['id']}", json={"title": "Uni", "end": None, "notes": ""}
    ).json()
    assert (changed["title"], changed["ongoing"], changed["notes"], changed["start"]) == (
        "Uni",
        True,
        None,
        "2015-09",
    )
    assert admin.patch(f"{TM}/chapters/{uni['id']}", json={"end": "2014"}).status_code == 422
    assert admin.patch(f"{TM}/chapters/{uni['id']}", json={"title": None}).status_code == 422

    # another person's chapter is not found, whatever they try
    for method in ("get", "patch", "delete"):
        kwargs = {"json": {"title": "Mine"}} if method == "patch" else {}
        assert getattr(other, method)(f"{TM}/chapters/{uni['id']}", **kwargs).status_code == 404
    assert other.get(f"{TM}/chapters").json()["items"] == []
    ref = other.post(f"{TM}/memories", json={"title": "x", "refs": [{"kind": "chapter", "id": uni["id"]}]})
    assert ref.status_code == 422 and "refs.0" in ref.json()["error"]["details"]["fields"]

    assert admin.delete(f"{TM}/chapters/{uni['id']}").status_code == 204
    assert admin.get(f"{TM}/chapters/{uni['id']}").status_code == 404
    assert ("timemachine.memory.updated", {"chapter_id": uuid.UUID(uni["id"]), "action": "deleted"}) in seen[
        "published"]  # fmt: skip
    # only creating a chapter is a hook event (ids and days)
    assert [name for name, _ in seen["emitted"]] == ["timemachine.chapter_created"] * 2


# --- memories and their references ----------------------------------------------------------------------------------


def test_memories_refer_to_everything_and_read_gone_targets_from_their_snapshot(
    people: dict[str, Any], db: Session
) -> None:
    admin: ApiClient = people["admin"]
    other: ApiClient = people["other"]
    owner: User = people["owner"]
    song = make_track(db, "Song A", artist="Alpha", album="First")
    doomed = make_track(db, "Doomed", artist="Beta", album="Second")
    ext = make_external(db, "Elsewhere", ["Gamma"], album="Away")
    [first, day_only] = seed_events(
        db, owner, [Play(west(2025, 1, 3, 20), song), Play(date(2025, 1, 4), song)]
    )
    playlist = create_playlist(db, owner, name="Road trip")
    era = TimeMachineEra(user_id=owner.id, start_day=date(2016, 1, 1), end_day=date(2016, 6, 30), title="Indie phase",
                         origin="user", status="accepted")  # fmt: skip
    db.add(era)
    db.commit()
    chapter = admin.post(f"{TM}/chapters", json={"title": "Lisbon", "start": "2020"}).json()
    snap = keys.snapshot_key("Lost Song", "Nobody")
    wanted = [
        {"kind": "track", "id": str(song.id)},
        {"kind": "track", "id": str(doomed.id)},
        {"kind": "album", "id": str(song.album_id)},
        {"kind": "artist", "id": str(make_artist(db, "Alpha").id)},
        {"kind": "playlist", "id": str(playlist.id)},
        {"kind": "session", "id": str(first)},
        {"kind": "era", "id": str(era.id)},
        {"kind": "chapter", "id": chapter["id"]},
        {"kind": "range", "start": "2017-06", "end": "2017-08-15"},
        {"kind": "recording", "key": f"x:{ext.id}"},
        {"kind": "recording", "key": snap, "title": "Lost Song", "artist": "Nobody"},
        {"kind": "track", "id": str(song.id)},  # the same target twice is kept once
    ]
    r = admin.post(f"{TM}/memories", json={"title": "First concert", "note": "Front row", "date": "2017-06-12",
                                           "tags": ["Live"], "refs": wanted})  # fmt: skip
    assert r.status_code == 201, r.text
    memory = r.json()
    assert memory["written_by"] == "you" and memory["date"]["label"] == "12 June 2017"
    assert memory["date"]["text"] == "2017-06-12" and memory["date"]["precision"] == "day"
    refs = memory["refs"]
    assert [x["kind"] for x in refs] == ["track", "track", "album", "artist", "playlist", "session", "era", "chapter",
                                         "range", "recording", "recording"]  # fmt: skip
    assert {x["status"] for x in refs} == {"available", "unavailable"}
    assert (
        refs[0]["label"] == "Song A"
        and refs[0]["subtitle"] == "Alpha"
        and refs[0]["item"]["playable"] is True
    )
    assert (refs[2]["label"], refs[2]["subtitle"], refs[3]["label"], refs[4]["label"]) == ("First", "Alpha", "Alpha",
                                                                                           "Road trip")  # fmt: skip
    assert refs[5]["label"] == "Listening session on 3 January 2025" and refs[5]["data"]["plays"] == 3
    assert refs[5]["data"]["reconstructed"] is True and refs[5]["data"]["gap_min"] == 30
    assert refs[6]["label"] == "Indie phase" and refs[6]["data"]["period"] == f"era:{era.id}"
    assert refs[7]["data"]["period"] == f"chapter:{chapter['id']}"
    assert refs[8]["label"] == "1 June 2017 to 15 August 2017"
    assert (
        refs[9]["status"] == "unavailable"
        and refs[9]["label"] == "Elsewhere"
        and refs[9]["subtitle"] == "Gamma"
    )
    assert refs[10]["label"] == "Lost Song"
    # references the person can't make
    for bad in ({"kind": "session", "id": str(day_only)},  # day-precision plays have no sessions
                {"kind": "session", "id": str(first), "gap_min": 1},
                {"kind": "recording", "key": keys.snapshot_key("Other", "One"), "title": "Lost Song"},
                {"kind": "recording", "key": "q:nope"}, {"kind": "track", "id": str(uuid.uuid4())},
                {"kind": "range", "start": "2017-09", "end": "2017-01"}, {"kind": "track"}):  # fmt: skip
        resp = admin.post(f"{TM}/memories", json={"title": "x", "refs": [bad]})
        fields = resp.json()["error"]["details"]["fields"]
        assert resp.status_code == 422 and any(f.startswith("refs.0") for f in fields), bad
    assert admin.post(f"{TM}/memories", json={"tags": ["x"]}).status_code == 422  # nothing to remember
    assert (
        other.post(f"{TM}/memories", json={"refs": [{"kind": "session", "id": str(first)}]}).status_code
        == 422
    )
    assert (
        other.post(f"{TM}/memories", json={"refs": [{"kind": "era", "id": str(era.id)}]}).status_code == 422
    )
    assert other.post(f"{TM}/memories", json={"refs": [{"kind": "playlist", "id": str(playlist.id)}]}
                      ).status_code == 422  # fmt: skip

    # the targets go: each reference reads from its snapshot and says so
    db.execute(delete(Track).where(Track.id == doomed.id))
    db.delete(db.get(TimeMachineEra, era.id))
    db.execute(delete(ListeningEvent).where(ListeningEvent.id == first))
    db.commit()
    assert admin.delete(f"{TM}/chapters/{chapter['id']}").status_code == 204
    assert admin.delete(f"{API}/playlists/{playlist.id}").status_code in (200, 204)
    later = admin.get(f"{TM}/memories/{memory['id']}").json()["refs"]
    by_kind = {x["kind"]: x for x in later if x["status"] == "gone"}
    assert set(by_kind) == {"track", "session", "era", "chapter", "playlist"}
    assert by_kind["playlist"]["label"] == "Road trip"
    assert by_kind["track"]["label"] == "Doomed" and by_kind["track"]["from_snapshot"] is True
    assert by_kind["track"]["status_label"] == "No longer in your library"
    assert by_kind["session"]["status_label"] == "No longer in your history"
    assert by_kind["session"]["label"] == "Listening session on 3 January 2025"
    assert by_kind["era"]["label"] == "Indie phase" and by_kind["chapter"]["label"] == "Lisbon"
    assert by_kind["chapter"]["status_label"] == "This life chapter was deleted"
    assert by_kind["chapter"]["data"]["period"] is None
    assert later[0]["status"] == "available"
    # never anyone else's
    for method in ("get", "patch", "delete"):
        kwargs = {"json": {"title": "Mine"}} if method == "patch" else {}
        assert getattr(other, method)(f"{TM}/memories/{memory['id']}", **kwargs).status_code == 404
    assert other.get(f"{TM}/memories").json()["items"] == []


def test_restrictions_hide_references_without_their_names(
    people: dict[str, Any], db: Session, client: TestClient
) -> None:
    make_user(db, "kid", tz=WEST, hide_explicit=True)
    kid_user = db.scalar(select(User).where(User.username == "kid"))
    assert kid_user is not None
    kid = login(TestClient(client.app, base_url="http://testserver"), "kid", PASSWORD)
    clean = make_track(db, "Clean", artist="Alpha", album="Mixed")
    rude = make_track(db, "Rude", artist="Rough", album="Loud", explicit=True)
    assert (
        kid.post(f"{TM}/memories", json={"refs": [{"kind": "track", "id": str(rude.id)}]}).status_code == 422
    )
    assert kid.post(f"{TM}/exclusions", json={"kind": "album", "id": str(rude.album_id)}).status_code == 422
    memory = kid.post(f"{TM}/memories", json={"title": "Mine", "refs": [
        {"kind": "track", "id": str(clean.id)}, {"kind": "album", "id": str(clean.album_id)}]}).json()  # fmt: skip
    # the clean track becomes explicit later: the reference stays, nameless
    db.get(Track, clean.id).explicit = True  # type: ignore[union-attr]
    db.commit()
    refs = kid.get(f"{TM}/memories/{memory['id']}").json()["refs"]
    assert [(x["status"], x["label"], x["target_id"], x["key"]) for x in refs] == [
        ("hidden", None, None, None), ("hidden", None, None, None)]  # fmt: skip
    assert refs[0]["status_label"] == "Something you can't access now"
    assert "Clean" not in str(refs) and "Mixed" not in str(refs)


def test_memory_dates_filters_pages_overview_and_reminders(
    people: dict[str, Any], db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin: ApiClient = people["admin"]
    seen = spy(monkeypatch)
    today = datetime.now(ZoneInfo(WEST)).date()  # the person's day
    # nothing yet: no overview block (never a placeholder)
    assert "memories" not in [b["name"] for b in admin.get(f"{TM}/overview").json()["blocks"]]
    made = {}
    for title, extra in (
        ("Year", {"date": "2016"}), ("Month", {"date": "2018-02", "tags": ["Winter"]}),
        ("Span", {"date_from": "2019-07-30", "date_to": "2019-08"}),
        ("Undated", {"note": "Some time", "remind_on": (today + timedelta(days=3)).isoformat()}),
        ("Anniversary", {"date": today.replace(year=today.year - 5).isoformat()}),
    ):  # fmt: skip
        r = admin.post(f"{TM}/memories", json={"title": title, **extra})
        assert r.status_code == 201, r.text
        made[title] = r.json()
    assert made["Span"]["date"] == {"start": "2019-07-30", "end": "2019-08-31", "precision": "range",
                                    "text": "2019-07-30..2019-08-31",
                                    "label": "30 July 2019 to 31 August 2019"}  # fmt: skip
    assert made["Month"]["date"]["label"] == "February 2018" and made["Year"]["date"]["label"] == "2016"
    assert admin.post(f"{TM}/memories", json={"title": "x", "remind_on": "2001-01-01"}).status_code == 422
    assert admin.post(f"{TM}/memories", json={"title": "x", "date_from": "2019", "date_to": "2018"}
                      ).status_code == 422  # fmt: skip

    def titles(**params: Any) -> list[str]:
        r = admin.get(f"{TM}/memories", params=params)
        assert r.status_code == 200, r.text
        return [m["title"] for m in r.json()["items"]]

    # by date (undated ones by the day they were written), newest first
    assert titles() == ["Undated", "Anniversary", "Span", "Month", "Year"]
    assert titles(order="created")[0] == "Anniversary"
    assert titles(tag="winter") == ["Month"] and titles(q="some TIME") == ["Undated"]
    assert titles(first="2019-08-15", last="2019-08-20") == ["Span"]
    assert titles(reminders=True) == ["Undated"]
    page = admin.get(f"{TM}/memories", params={"limit": 2}).json()
    rest = admin.get(f"{TM}/memories", params={"limit": 2, "cursor": page["next_cursor"]}).json()
    last = admin.get(f"{TM}/memories", params={"limit": 2, "cursor": rest["next_cursor"]}).json()
    assert [m["title"] for m in page["items"] + rest["items"] + last["items"]] == titles()
    # newest written first: the cursor carries a UTC time ending in Z and reads back to the same row
    page = admin.get(f"{TM}/memories", params={"order": "created", "limit": 3}).json()
    assert page["items"][0]["created_at"].endswith("Z") and page["next_cursor"]
    rest = admin.get(
        f"{TM}/memories", params={"order": "created", "limit": 3, "cursor": page["next_cursor"]}
    ).json()
    assert [m["title"] for m in page["items"] + rest["items"]] == titles(order="created")
    assert rest["next_cursor"] is None
    assert admin.get(f"{TM}/memories", params={"cursor": "nonsense"}).status_code == 400

    overview = {b["name"]: b for b in admin.get(f"{TM}/overview").json()["blocks"]}["memories"]["data"]
    assert overview["memories"] == 5 and overview["chapters"] == 0
    assert overview["next_reminder"]["title"] == "Undated"
    assert [m["title"] for m in overview["on_this_day"]] == ["Anniversary"]
    assert overview["on_this_day"][0]["years_ago"] == 5
    timeline = admin.get(
        f"{TM}/timeline", params={"zoom": "year", "start": "2019-01-01", "end": "2019-12-31"}
    )
    assert [(m["kind"], m["label"], m["day"], m["end_day"]) for m in timeline.json()["markers"]
            if m["kind"] == "memory"] == [("memory", "Span", "2019-07-30", "2019-08-31")]  # fmt: skip

    # changes; a past reminder that doesn't change may stay
    memory_id = made["Undated"]["id"]
    db.get(TimeMachineMemory, uuid.UUID(memory_id)).remind_on = date(2001, 1, 1)  # type: ignore[union-attr]
    db.commit()
    changed = admin.patch(f"{TM}/memories/{memory_id}", json={"title": "Dated", "date": "2010-05",
                                                              "remind_on": "2001-01-01"})  # fmt: skip
    assert changed.status_code == 200, changed.text
    assert changed.json()["date"]["label"] == "May 2010" and changed.json()["remind_on"] == "2001-01-01"
    cleared = admin.patch(f"{TM}/memories/{memory_id}", json={"date": None, "remind_on": None}).json()
    assert cleared["date"] is None and cleared["remind_on"] is None
    assert admin.patch(f"{TM}/memories/{memory_id}", json={"title": None, "note": None}).status_code == 422
    assert admin.delete(f"{TM}/memories/{memory_id}").status_code == 204
    actions = [p["action"] for kind, p in seen["published"] if kind == "timemachine.memory.updated"]
    assert actions.count("created") == 5 and actions[-1] == "deleted"
    assert seen["emitted"] == []  # memories are no hook events


# --- images ---------------------------------------------------------------------------------------------------------


def test_images_are_reencoded_private_and_go_with_their_last_reference(
    people: dict[str, Any], db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin: ApiClient = people["admin"]
    other: ApiClient = people["other"]
    owner: User = people["owner"]
    exif = Image.Exif()
    exif[0x0112] = 6  # stored sideways: shown rotated by 90°
    exif[0x010F] = "Camera maker"
    photo = image_bytes((3000, 1000), "JPEG", exif=exif.tobytes())
    r = upload(admin, photo, "photo.jpg")
    assert r.status_code == 201, r.text
    image = r.json()
    assert (image["mime"], image["width"], image["height"]) == (
        "image/webp",
        683,
        2048,
    )  # upright, at most 2048 px
    assert image["url"] == f"/api/v1/timemachine/images/{image['id']}"
    assert upload(admin, photo).json()["id"] == image["id"]  # the same upload is kept once
    row = db.get(TimeMachineImage, uuid.UUID(image["id"]))
    assert row is not None and row.user_id == owner.id
    path, row_id = images.file_path(row), row.id
    assert path.is_relative_to(get_settings().data_dir / "timemachine" / "images" / str(owner.id))
    served = admin.get(image["url"])
    assert served.status_code == 200 and served.headers["content-type"] == "image/webp"
    assert served.headers["cache-control"] == "private, max-age=86400"
    assert served.headers["x-content-type-options"] == "nosniff"
    stored = Image.open(io.BytesIO(served.content))
    assert stored.format == "WEBP" and stored.size == (683, 2048) and not stored.info.get("exif")
    assert other.get(image["url"]).status_code == 404 and other.delete(image["url"]).status_code == 404
    assert other.post(f"{TM}/memories", json={"title": "x", "image_id": image["id"]}).status_code == 404

    # what isn't a usable image
    assert upload(admin, b"not an image").status_code == 422
    assert upload(admin, image_bytes((8, 8))).status_code == 422  # too small
    monkeypatch.setattr(images, "MAX_BYTES", 1000)
    big = upload(admin, image_bytes((400, 400), "BMP"))
    assert big.status_code == 422 and "MB" in str(big.json()["error"]["details"]["fields"]["file"])
    monkeypatch.undo()

    # shared by a memory and a chapter: it goes when the last one lets go
    memory = admin.post(f"{TM}/memories", json={"title": "With photo", "image_id": image["id"]}).json()
    assert memory["image"]["id"] == image["id"]
    chapter = admin.post(f"{TM}/chapters", json={"title": "With photo", "start": "2019",
                                                 "image_id": image["id"]}).json()  # fmt: skip
    assert admin.patch(f"{TM}/memories/{memory['id']}", json={"image_id": None}).json()["image"] is None
    assert db.get(TimeMachineImage, row_id) is not None and path.is_file()
    assert admin.delete(f"{TM}/chapters/{chapter['id']}").status_code == 204
    db.expire_all()
    assert db.get(TimeMachineImage, row_id) is None and not path.exists()
    assert admin.get(image["url"]).status_code == 404

    # deleting an image takes it off what showed it
    again = upload(admin, image_bytes(color="blue")).json()
    shown = admin.post(f"{TM}/memories", json={"title": "Blue", "image_id": again["id"]}).json()
    assert admin.delete(again["url"]).status_code == 204
    assert admin.get(f"{TM}/memories/{shown['id']}").json()["image"] is None

    # uploads never attached go a day later (on the next upload)
    stale = upload(admin, image_bytes(color="green")).json()
    stale_row = db.get(TimeMachineImage, uuid.UUID(stale["id"]))
    assert stale_row is not None
    stale_path, stale_id = images.file_path(stale_row), stale_row.id
    stale_row.created_at = utcnow() - timedelta(days=2)
    db.commit()
    upload(admin, image_bytes(color="yellow"))
    db.expire_all()
    assert db.get(TimeMachineImage, stale_id) is None and not stale_path.exists()


def test_demo_guests_cant_upload_or_share(app: Any, db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "demo_mode", True)
    with TestClient(app, base_url="https://testserver", client=("203.0.113.20", 4000)) as c:
        complete_setup(c)
    guest_client = TestClient(app, base_url="https://testserver", client=("203.0.113.21", 4000))
    guest = ApiClient(guest_client)
    assert guest.post(f"{API}/auth/demo").status_code == 201
    refused = upload(guest, image_bytes())
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "demo_restricted"
    memory = guest.post(f"{TM}/memories", json={"title": "Kept for the visit"})
    assert memory.status_code == 201, memory.text  # personal content works
    preview = guest.post(
        f"{TM}/shares/preview", json={"subject_kind": "memory", "subject_id": memory.json()["id"]}
    )
    assert preview.status_code == 403 and preview.json()["error"]["code"] == "demo_restricted"
    assert guest.get(f"{TM}/shared-with-me").json()["items"] == []


# --- exclusions -----------------------------------------------------------------------------------------------------


def test_exclusions_keep_things_out_and_stay_readable(people: dict[str, Any], db: Session) -> None:
    admin: ApiClient = people["admin"]
    other: ApiClient = people["other"]
    owner: User = people["owner"]
    song = make_track(db, "Song A", artist="Alpha", album="First")
    doomed = make_track(db, "Doomed", artist="Beta")
    ext = make_external(db, "Elsewhere", ["Gamma"])
    db.add(
        TimeMachineComparison(
            user_id=owner.id, cache_key="k", result={}, expires_at=utcnow() + timedelta(days=1)
        )
    )
    db.commit()
    r = admin.post(f"{TM}/exclusions", json={"kind": "track", "id": str(song.id), "reason": "hidden"})
    assert r.status_code == 201, r.text
    first = r.json()
    assert (first["label"], first["status"], first["reason"]) == ("Song A — Alpha", "available", "hidden")
    again = admin.post(f"{TM}/exclusions", json={"kind": "track", "id": str(song.id)})
    assert (
        again.status_code == 200
        and again.json()["id"] == first["id"]
        and again.json()["reason"] == "excluded"
    )
    db.expire_all()
    assert db.scalar(select(TimeMachineComparison).where(TimeMachineComparison.user_id == owner.id)) is None
    made = [admin.post(f"{TM}/exclusions", json=body) for body in (
        {"kind": "track", "id": str(doomed.id)}, {"kind": "artist", "id": str(make_artist(db, "Alpha").id)},
        {"kind": "album", "id": str(song.album_id)}, {"kind": "recording", "key": f"x:{ext.id}"},
        {"kind": "recording", "key": keys.snapshot_key("Lost", "Nobody"), "title": "Lost", "artist": "Nobody"},
        {"kind": "range", "start": "2018-12-24", "end": "2019-01"},
    )]  # fmt: skip
    assert [m.status_code for m in made] == [201] * 6, [m.text for m in made]
    assert made[5].json()["label"] == "24 December 2018 to January 2019"  # as precisely as it was named
    assert made[4].json()["label"] == "Lost — Nobody"
    for bad in ({"kind": "track", "id": str(uuid.uuid4())}, {"kind": "recording", "key": "t:nope"},
                {"kind": "recording", "key": keys.snapshot_key("A", "B"), "title": "C"},
                {"kind": "range", "start": "2019", "end": "2018"}, {"kind": "playlist", "id": str(uuid.uuid4())}):  # fmt: skip
        assert admin.post(f"{TM}/exclusions", json=bad).status_code == 422, bad
    # the exclusion set Time Machine reads
    from sonara.services.timemachine import exclusions

    found = exclusions.list_for(db, owner)
    assert song.id in found.track_ids and found.count == 7
    # a deleted target still reads by its saved name
    db.execute(delete(Track).where(Track.id == doomed.id))
    db.commit()
    items = admin.get(f"{TM}/exclusions").json()["items"]
    gone = [x for x in items if x["status"] == "gone"]
    assert [(x["kind"], x["label"]) for x in gone] == [("track", "Doomed — Beta")]
    assert [x["kind"] for x in admin.get(f"{TM}/exclusions", params={"kind": "range"}).json()["items"]] == [
        "range"
    ]
    assert len(admin.get(f"{TM}/exclusions", params={"reason": "excluded"}).json()["items"]) == 7
    # never anyone else's
    assert other.get(f"{TM}/exclusions").json()["items"] == []
    assert other.delete(f"{TM}/exclusions/{first['id']}").status_code == 404
    assert admin.delete(f"{TM}/exclusions/{first['id']}").status_code == 204
    assert admin.delete(f"{TM}/exclusions/{first['id']}").status_code == 404
    assert exclusions.list_for(db, owner).count == 6


def test_references_of_deleted_owners_go_with_them(people: dict[str, Any], db: Session) -> None:
    admin: ApiClient = people["admin"]
    owner: User = people["owner"]
    song = make_track(db, "Song A")
    memory = admin.post(
        f"{TM}/memories", json={"title": "x", "refs": [{"kind": "track", "id": str(song.id)}]}
    ).json()
    chapter = admin.post(f"{TM}/chapters", json={"title": "y", "start": "2019", "refs": [
        {"kind": "range", "start": "2019-01", "end": "2019-02"}]}).json()  # fmt: skip
    assert chapter["refs_count"] == 1 and len(chapter["refs"]) == 1
    assert admin.post(f"{TM}/chapters", json={"title": "z", "start": "2019", "refs": [
        {"kind": "chapter", "id": chapter["id"]}]}).status_code == 201  # fmt: skip
    self_ref = admin.patch(
        f"{TM}/chapters/{chapter['id']}", json={"refs": [{"kind": "chapter", "id": chapter["id"]}]}
    )
    assert self_ref.status_code == 422
    assert admin.patch(f"{TM}/memories/{memory['id']}", json={"refs": []}).status_code == 200
    assert db.scalar(select(TimeMachineRef).where(TimeMachineRef.owner_id == uuid.UUID(memory["id"]))) is None
    assert admin.delete(f"{TM}/chapters/{chapter['id']}").status_code == 204
    left = list(db.scalars(select(TimeMachineRef).where(TimeMachineRef.user_id == owner.id)))
    assert [r.ref_kind for r in left] == ["chapter"]  # the other chapter's reference to it stays


def test_api_keys_read_personal_lists_but_never_images_or_shares(
    people: dict[str, Any], tmp_path: Path
) -> None:
    admin: ApiClient = people["admin"]
    client: TestClient = people["client"]
    token = admin.post(f"{API}/me/api-keys", json={"name": "tm", "scopes": ["statistics:read"]}).json()[
        "token"
    ]
    image = upload(admin, image_bytes()).json()
    fresh = TestClient(client.app, base_url="http://testserver")
    headers = {"Authorization": f"Bearer {token}"}
    assert fresh.get(f"{TM}/memories", headers=headers).status_code == 200
    for path in (image["url"], f"{TM}/shares", f"{TM}/shared-with-me"):
        assert fresh.get(path, headers=headers).status_code == 403, path
    assert fresh.post(f"{TM}/memories", json={"title": "x"}, headers=headers).status_code == 403
