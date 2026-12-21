"""Sonara Visualizer (Phase 44), timelines as files: what one holds, which song it belongs to on another server, the markers
the server proposes, and timelines from the registry."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.models import VisualizerTimeline
from sonara.services import restrictions, templates
from sonara.services.quality import decoding
from sonara.services.visualizer import envelope, refs, timelines
from sonara.services.visualizer import templates as visualizer_templates
from tests import visualizer_helpers as v
from tests import visualizer_sound as sounds
from tests.helpers import ApiClient
from tests.integration.test_visualizer_timelines import (
    BUILTIN,
    ISRC,
    URL,
    Json,
    World,
    change,
    doc,
    fails,
    file_of,
    get,
    playing,
)
from tests.visualizer_files import recorded

pytestmark = pytest.mark.integration
needs_ffmpeg = pytest.mark.skipif(not decoding.available(), reason="FFmpeg isn't installed")

MBID = "b1a9c0e9-d987-4042-ae91-78d6a3267d69"


@pytest.fixture
def world(app: Any, client: TestClient, db: Session, music_dir: Path) -> World:
    return World(app, client, db, music_dir)


def bring(api: ApiClient, document: Json, **more: Any) -> Json:
    answer = api.post(f"{URL}/import", json={"document": document, **more})
    assert answer.status_code == 201, answer.text
    found: Json = answer.json()
    return found


def values(timeline: Json) -> list[Any]:
    return [k["value"] for k in timeline["document"]["tracks"][0]["keys"]]


# --- files ------------------------------------------------------------------------------------------------------------------


def test_a_file_and_back(world: World) -> None:
    world.file(world.song)
    made = world.add(world.ana, document=doc(), name="Nächte / \u201cx\u201d")
    answer = world.ana.get(f"{URL}/{made['id']}/export")
    assert answer.status_code == 200, answer.text
    file = answer.json()
    assert answer.headers["content-disposition"] == 'attachment; filename="nachte-x.sonara-timeline.json"'
    assert answer.headers["cache-control"] == "private, no-store"
    assert answer.headers["x-content-type-options"] == "nosniff"
    assert set(file) == {"format", "version", "meta", "recording", "markers", "tracks", "presets"}
    assert file["recording"] == {
        "title": "Night Drive",
        "artist": "The Band",
        "duration": 200.0,
        "sha256": "ab" * 32,
    }
    assert file["presets"] == {BUILTIN: {"name": made["presets"][0]["name"]}}
    ana = world.user("ana")
    for word in (str(ana.id), '"ana', str(made["id"]), str(world.song.id), "lyric", ".flac"):
        assert word not in answer.text.lower(), word
    back = bring(world.ben, file)
    assert back["match"]["state"] == "linked" and back["match"]["basis"] == "file" and back["notes"] == []
    got = back["timeline"]
    assert got["origin"] == "import" and got["name"] == made["name"]
    assert got["track"]["id"] == str(world.song.id) and got["document"] == made["document"]
    assert got["visibility"] == "private" and got["enabled"]


def test_the_song_of_a_file(world: World) -> None:
    """Best evidence first: the file, then an identifier, then the title. The length has to fit in every case but the first."""
    other = world.track("Night Drive", artist="Someone else")
    world.file(other, "cd" * 32)

    def found(**recording: Any) -> tuple[Any, ...]:
        done = bring(world.ana, file_of(**recording))
        track, match = done["timeline"]["track"], done["match"]
        assert done["timeline"]["needs_check"] is (match["state"] == "check")
        first = match["candidates"][0] if match["candidates"] else {"problem": None}
        return match["state"], match["basis"], track["id"] if track else None, first["problem"]

    song = str(world.song.id)
    assert found() == ("linked", "title", song, None)
    assert found(sha256="cd" * 32) == ("linked", "file", str(other.id), None)
    assert found(sha256="ef" * 32) == ("linked", "title", song, None)  # another file of it
    assert found(duration=203) == ("check", "title", song, "length")
    assert found(duration=None) == ("check", "title", song, "unknown")
    assert found(duration=240)[0] == "none"
    assert found(title="Another one entirely", isrc=ISRC)[0] == "none"
    world.song.isrc, world.song.musicbrainz_recording_id = ISRC, uuid.UUID(MBID)
    world.db.commit()
    assert found(artist="B4ND", isrc=ISRC) == ("linked", "isrc", song, None)
    assert found(title="Nachtfahrt", mbid=MBID) == ("linked", "musicbrainz", song, None)
    assert found(isrc=ISRC, duration=205) == ("check", "isrc", song, "length")


def test_a_file_that_says_nothing_about_its_song(world: World) -> None:
    done = bring(world.ana, doc())
    assert done["match"] == {"state": "none", "basis": None, "candidates": []}
    assert done["timeline"]["track_state"] == "none" and done["timeline"]["name"] == "Lights at night"
    assert playing(world.ana, world.song)[0]["timelines"] == []
    # the person says it
    linked = change(world.ana, done["timeline"], track_id=str(world.song.id), timing_checked=True)
    assert playing(world.ana, world.song)[0]["plays"] == linked["id"]


@pytest.mark.parametrize("title", [
    "Night Drive (Live)", "Night Drive (Remix)", "Night Drive - Acoustic", "Night Drive (Instrumental)",
    "Night Drive (Sped Up)", "Night Drive (Karaoke Version)",
])  # fmt: skip
@pytest.mark.parametrize("ids", [{}, {"isrc": ISRC}], ids=["title", "isrc"])
def test_never_another_version(world: World, title: str, ids: Json) -> None:
    """In both directions, also when somebody tagged both with the same ISRC."""
    world.song.isrc = ids.get("isrc")
    world.titled(world.song, title)
    done = bring(world.ana, file_of(**ids))
    assert done["match"]["state"] == "none" and done["timeline"]["track"] is None, done["match"]
    assert [c["problem"] for c in done["match"]["candidates"]] == ["version"]
    world.titled(world.song, "Night Drive")
    done = bring(world.ana, file_of(title=title, **ids))
    assert done["match"]["state"] == "none" and done["timeline"]["track"] is None, done["match"]


def test_a_cover_is_another_song(world: World) -> None:
    done = bring(world.ana, file_of(artist="The Tribute Orchestra"))
    assert done["match"]["state"] == "none" and done["timeline"]["track"] is None, done["match"]


def test_somebody_says_which_song(world: World) -> None:
    live = world.track("Night Drive (Live)", 260)
    done = bring(world.ana, file_of(), track_id=str(live.id))
    assert done["match"] == {"state": "check", "basis": None, "candidates": []}
    assert done["timeline"]["needs_check"] and done["timeline"]["off_ms"] == 60_000
    done = bring(world.ana, file_of(title="Says nothing", duration=199.8), track_id=str(world.song.id))
    assert done["match"]["state"] == "linked"
    assert done["timeline"]["recording"]["title"] == "Night Drive"
    body = {"document": file_of(), "track_id": str(uuid.uuid4())}
    assert world.ana.post(f"{URL}/import", json=body).status_code == 422


def test_presets_of_a_file(world: World) -> None:
    foreign = [refs.to_row(uuid.uuid4()) for _ in range(3)]
    keys = [{"time": n, "value": ref} for n, ref in enumerate([BUILTIN, *foreign])]
    given = file_of()
    given["tracks"] = [{"id": "t", "target": "preset", "enabled": True, "keys": keys}]
    given["presets"] = {
        foreign[0]: {"name": "Rain"},
        foreign[1]: {"name": "Gone"},
        foreign[2]: ["<b>"],
        "x": 1,
    }
    rain = v.make_preset(world.db, world.user("ana"), "Rain")
    v.make_preset(world.db, world.user("ben"), "Gone")  # Ben's own: nobody else hears of it
    done = bring(world.ana, given)
    assert values(done["timeline"]) == [BUILTIN, refs.to_row(rain.id)]
    codes = sorted(n["code"] for n in done["notes"])
    assert codes == ["missing_preset", "missing_preset", "preset_by_name"]
    # two of that name: nobody can say which
    v.make_preset(world.db, world.user("ana"), "Rain")
    assert values(bring(world.ana, given)["timeline"]) == [BUILTIN]


@pytest.mark.parametrize("recording", [
    None, [], {"title": ["x"]}, {"isrc": "'; DROP TABLE tracks; --"}, {"mbid": "x" * 36}, {"sha256": "zz" * 32},
    {"title": "%", "artist": "%"}, {"title": "x\u202ey" * 1000}, {"title": "Night Drive", "duration": 10**400},
])  # fmt: skip
def test_nonsense_about_the_recording(world: World, recording: Any) -> None:
    text = json.dumps({"document": doc(recording=recording)})
    answer = world.ana.post(f"{URL}/import", content=text, headers={"Content-Type": "application/json"})
    assert answer.status_code == 201, answer.text
    assert answer.json()["match"]["state"] in ("none", "check")


@pytest.mark.parametrize("name", list(v.HOSTILE))
def test_presets_are_no_timelines(world: World, name: str) -> None:
    if name in ("half a character", "an infinite number"):
        pytest.skip("no JSON")
    answer = world.ana.post(f"{URL}/import", json={"document": v.HOSTILE[name]})
    assert answer.status_code == 422, answer.text


# --- proposals --------------------------------------------------------------------------------------------------------------


@needs_ffmpeg
def test_markers_the_server_proposes(world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(envelope, "cache_dir", lambda: tmp_path / "envelopes")
    made = sounds.arranged()
    track = recorded(world.db, world.folder, "Arranged", made.samples)
    body = {"track_id": str(track.id)}
    waiting = world.ana.post(f"{URL}/proposals", json=body)
    assert waiting.status_code == 202 and waiting.headers["cache-control"] == "no-store"
    assert waiting.json() == {"state": "preparing", "reason": None, "retry_after_ms": 3000}
    assert envelope.run()["ready"] == 1
    answer = world.ana.post(f"{URL}/proposals", json=body)
    assert answer.status_code == 200, answer.text
    found = answer.json()
    assert found["basis"] == "estimated" and found["covers_ms"] == found["duration_ms"] == track.duration_ms
    markers = [i["marker"] for i in found["items"]]
    assert {m["basis"] for m in markers} == {"estimated"}
    assert not {m["kind"] for m in markers} & {
        "verse",
        "chorus",
        "bridge",
    }  # nobody can hear that from levels
    assert {"quiet", "energy", "drop"} <= {m["kind"] for m in markers}
    assert all(0 <= i["confidence"] <= 1 and 0 <= i["energy"] <= 1 for i in found["items"])
    # nothing was saved, and what comes back can be saved as it is
    assert world.ana.get(URL).json()["items"] == []
    kept = world.add(world.ana, track, document=doc(markers=markers))
    assert kept["document"]["markers"] == markers


def test_proposals_when_there_is_nothing_to_hear(world: World) -> None:
    body = {"track_id": str(world.song.id)}
    fails(world.ana.post(f"{URL}/proposals", json=body), 409, "conflict", "no_audio")
    assert world.ana.post(f"{URL}/proposals", json={"track_id": str(uuid.uuid4())}).status_code == 404
    world.song.explicit = True
    world.hide_explicit("ben")
    assert world.ben.post(f"{URL}/proposals", json=body).status_code == 404


# --- from the registry ------------------------------------------------------------------------------------------------------


def _package(content: Json, version: str = "1.0.0", **more: Any) -> Json:
    return {"id": "io.github.someone.night-drive", "kind": "visualizer_timeline", "name": "Night Drive, live lights",
            "version": version, "minimum_sonara_version": "1.0.0", "content": content, **more}  # fmt: skip


def _install(world: World, content: Json, version: str = "1.0.0") -> tuple[Json, VisualizerTimeline]:
    done = templates.apply(world.db, world.user("ana"), templates.validate(_package(content, version)))
    world.db.commit()
    row = world.db.get_one(VisualizerTimeline, uuid.UUID(done["timeline_id"]))
    world.db.refresh(row)
    return done, row


def test_from_the_registry(world: World) -> None:
    done, row = _install(world, file_of())
    assert done == {"kind": "visualizer_timeline", "timeline_id": str(row.id), "name": "Night Drive, live lights",
                    "track_id": str(world.song.id), "needs_check": False}  # fmt: skip
    seen = get(world.ana, row.id)
    assert seen["origin"] == "template"
    assert seen["package"] == {"id": "io.github.someone.night-drive", "version": "1.0.0", "update": None,
                               "part_of_collection": False}  # fmt: skip
    assert playing(world.ana, world.song)[0]["plays"] == str(row.id)
    # a newer version takes its place; the name it has here and the switch stay
    renamed = change(world.ana, seen, name="Mine", enabled=False)
    assert renamed["package"] is not None
    again, row = _install(world, file_of() | {"markers": []}, "1.1.0")
    assert again["timeline_id"] == done["timeline_id"] and row.ref_version == "1.1.0" and row.version == 3
    assert again["name"] == row.name == "Mine"
    assert row.document["markers"] == [] and not row.enabled
    # changing what is in it makes it the person's own
    answer = world.ana.patch(f"{URL}/{row.id}", json={"version": 3, "document": doc()}).json()
    assert [n["code"] for n in answer["notes"]] == ["detached"]
    assert answer["timeline"]["package"] is None and answer["timeline"]["origin"] == "copy"
    fresh, other = _install(world, file_of(), "1.2.0")
    assert fresh["timeline_id"] != done["timeline_id"]
    ana = world.user("ana")
    assert timelines.installed(world.db, ana) == [other]
    assert timelines.installed(world.db, ana, ["io.github.someone.else"]) == []
    assert timelines.remove_package(world.db, ana, "io.github.someone.night-drive") == 1
    world.db.commit()
    assert [t["id"] for t in world.ana.get(URL).json()["items"]] == [done["timeline_id"]]


def test_the_song_of_an_installed_one(world: World) -> None:
    done, row = _install(world, file_of(title="Not here"))
    assert done["track_id"] is None and row.track_id is None and not row.needs_check
    close = world.track("Night Drive (Live)", 200.2)
    change(world.ana, get(world.ana, row.id), track_id=str(close.id), timing_checked=True)
    # an update keeps the song the person chose
    done, row = _install(world, file_of(title="Not here"), "1.1.0")
    assert done["track_id"] == str(close.id) and not done["needs_check"]
    assert row.recording["title"] == "Night Drive (Live)"


@pytest.mark.parametrize(("content", "where"), [
    (doc(), "template.content.recording"),
    ({"format": "x"}, "template.content.format"),
    (file_of() | {"markers": [{"id": "a", "time": -5}]}, "template.content.markers.0.time"),
    (file_of() | {"tracks": [{"id": "t", "target": "preset", "keys": [
        {"time": 0, "value": f"preset:{uuid.UUID(int=5)}"}]}]}, "template.content.tracks"),
])  # fmt: skip
def test_packages_that_arent_taken(world: World, content: Json, where: str) -> None:
    with pytest.raises(ValidationFailed) as caught:
        templates.validate(_package(content))
    assert where in (caught.value.details or {})["fields"]


def test_what_somebody_wants_to_know_before(world: World) -> None:
    said = timelines.facts(file_of())
    assert said == {"flashing": "none", "motion": "still", "requirements": {}, "markers": 1, "tracks": 1,
                    "recording": {"title": "Night Drive", "artist": "The Band", "duration": 200.0}}  # fmt: skip
    assert "visualizer_timeline" in visualizer_templates.kinds()


def test_a_package_names_no_song_you_cannot_see(world: World) -> None:
    world.song.explicit = True
    world.hide_explicit("ana")
    with restrictions.scoped(world.db, world.user("ana")):
        done, row = _install(world, file_of())
    assert done["track_id"] is None and row.track_id is None
