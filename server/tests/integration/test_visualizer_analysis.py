"""Sonara Visualizer (Phase 44), the stored analysis with a database: asked for, made by the worker, told to everybody who
asked, kept, forgotten; what happens when a file is gone, broken, too long, out of reach, replaced; and a worker that dies."""

from __future__ import annotations

import base64
import os
import time
import uuid
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from sonara.core.redis import get_redis
from sonara.models import AudioFile, Track, User, VirtualTrack
from sonara.services.quality import decoding
from sonara.services.settings import VisualizerSettings
from sonara.services.storage import media
from sonara.services.vault import recovery_mode
from sonara.services.visualizer import envelope, sound, tick
from tests import visualizer_helpers as v
from tests import visualizer_sound as sounds
from tests.helpers import ApiClient, complete_setup
from tests.visualizer_files import part_of, recorded
from tests.visualizer_helpers import API

pytestmark = pytest.mark.integration
needs_ffmpeg = pytest.mark.skipif(not decoding.available(), reason="FFmpeg isn't installed")

Tasks = list[tuple[str, dict[str, Any]]]


class World:
    """An administrator, and Ana and Ben, who listen."""

    def __init__(self, app: Any, client: TestClient, db: Session, folder: Path) -> None:
        self.app, self.db, self.folder = app, db, folder
        self.admin = complete_setup(client)
        self.users = {n: v.make_user(db, n) for n in ("ana", "ben")}
        self.ana, self.ben = (v.as_user(app, n) for n in ("ana", "ben"))

    def record(self, title: str, samples: np.ndarray, **more: Any) -> Track:
        return recorded(self.db, self.folder, title, samples, **more)


@pytest.fixture(autouse=True)
def cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The folder of this test's analyses."""
    folder = tmp_path / "envelopes"
    monkeypatch.setattr(envelope, "cache_dir", lambda: folder)
    return folder


@pytest.fixture
def world(app: Any, client: TestClient, db: Session, music_dir: Path) -> World:
    return World(app, client, db, music_dir)


def ask(api: ApiClient, track: Track | uuid.UUID, **more: Any) -> Any:
    return api.get(
        f"{API}/analysis", params={"track_id": str(track.id if isinstance(track, Track) else track)}, **more
    )


def _fails(answer: Any, status: int, code: str, reason: str | None = None) -> dict[str, Any]:
    assert answer.status_code == status, answer.text
    error: dict[str, Any] = answer.json()["error"]
    assert error["code"] == code, error
    if reason is not None:
        assert error["details"]["reason"] == reason, error
    return error


def _bytes(text: str) -> np.ndarray:
    return np.frombuffer(base64.b64decode(text), np.uint8)


# --- from the first question to the answer -----------------------------------------------------------------------------------


@needs_ffmpeg
def test_the_first_one_waits_and_the_next_one_gets_it(
    world: World, dispatched: Tasks, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = sounds.four_on_the_floor(124, 20)
    track = world.record("Loop", made.samples)
    dispatched.clear()
    first = ask(world.ana, track)
    assert first.status_code == 202 and first.headers["cache-control"] == "no-store"
    assert first.json() == {"state": "preparing", "reason": None, "retry_after_ms": 3000}
    assert ask(world.ben, track).status_code == 202  # joins in: one job
    assert [t for t in dispatched if t[0] == envelope.TASK] == [
        (envelope.TASK, {})
    ] * 2  # the 2nd wakes, once a minute
    assert ask(world.ben, track).status_code == 202
    assert len([t for t in dispatched if t[0] == envelope.TASK]) == 2
    assert get_redis().llen("visualizer:envelope:queue") == 1

    with v.recorded_events(monkeypatch) as seen:
        assert envelope.run() == {"ready": 1, "failed": 0, "waiting": 0, "skipped": 0}
    told = {
        str(users[0]): payload
        for users, kind, payload in seen.realtime
        if kind == "visualizer.analysis.ready"
    }
    assert told == {
        str(world.users[n].id): {"track_id": str(track.id), "state": "ready"} for n in ("ana", "ben")
    }
    # nothing waits and nothing is marked; the wake-up of a minute ago may be gone already on a slow machine
    assert set(get_redis().keys("visualizer:envelope:*")) <= {"visualizer:envelope:wake:all"}

    answer = ask(world.ben, track)
    assert answer.status_code == 200, answer.text
    found = answer.json()
    assert (found["format"], found["version"], found["algorithm"]) == (
        "sonara.visualizer.analysis",
        1,
        sound.ALGORITHM,
    )
    assert (found["basis"], found["beat_basis"], found["fps"]) == ("stored", "estimated", 20)
    assert found["track_id"] == str(track.id)
    assert found["duration_ms"] == found["covers_ms"] == 20_000
    assert found["frames"] == 401 and len(found["band_edges_hz"]) == 17
    assert _bytes(found["bands"]).size == 401 * 16
    for name in ("levels", "peaks", "balance", "width", "loudness", "flux", "centroid"):
        assert _bytes(found[name]).size == 401, name
    assert _bytes(found["onset_levels"]).size == len(found["onsets"]) > 20
    assert found["bpm"] == pytest.approx(124, rel=0.01) and found["bpm_confidence"] > 0.35
    assert len(found["beats"]) == pytest.approx(len(made.beats), abs=2)
    assert found["sections"][0]["start"] == 0 and found["sections"][-1]["end"] == 20

    # it is what the file sounds like: the same numbers as from the samples themselves
    collector = sound.Collector(2)
    collector.feed(made.samples)
    direct = collector.finish()
    assert np.abs(_bytes(found["levels"]).astype(int) - direct.levels).max() <= 1

    assert answer.headers["cache-control"] == "private, no-cache"
    again = ask(world.ana, track, headers={"If-None-Match": answer.headers["etag"]})
    assert again.status_code == 304 and not again.content
    assert again.headers["etag"] == answer.headers["etag"]
    assert ask(world.ana, track, headers={"If-None-Match": '"another"'}).status_code == 200


@needs_ffmpeg
def test_who_may_read_it(world: World, client: TestClient) -> None:
    track = world.record("Loop", sounds.noise(seconds=3))
    with TestClient(world.app, base_url="http://testserver") as nobody:
        assert ask(nobody, track).status_code == 401  # type: ignore[arg-type]
        key = v.api_key(world.ana, "visualizer:read")
        assert (
            nobody.get(f"{API}/analysis", params={"track_id": str(track.id)}, headers=key).status_code == 202
        )
        other = v.api_key(world.ana, "library:read")
        assert (
            nobody.get(f"{API}/analysis", params={"track_id": str(track.id)}, headers=other).status_code
            == 403
        )
    _fails(ask(world.ana, uuid.uuid4()), 404, "not_found")
    assert world.ana.get(f"{API}/analysis", params={"track_id": "../../etc/passwd"}).status_code == 422
    assert world.ana.get(f"{API}/analysis").status_code == 422
    track.explicit = True
    ben = world.db.get(User, world.users["ben"].id)
    assert ben is not None
    ben.restrictions = {"hide_explicit": True, "library_root_ids": []}
    world.db.commit()
    _fails(ask(world.ben, track), 404, "not_found")
    assert ask(world.ana, track).status_code == 202


@needs_ffmpeg
def test_too_many_questions(world: World) -> None:
    track = world.record("Loop", sounds.noise(seconds=1))
    answers = [ask(world.ana, track).status_code for _ in range(121)]
    assert answers[:120] == [202] * 120 and answers[120] == 429


# --- what can't be analysed ----------------------------------------------------------------------------------------------------


def test_a_song_without_a_file(world: World) -> None:
    _fails(ask(world.ana, v.song(world.db, "Only a title")), 409, "conflict", "no_audio")


@needs_ffmpeg
def test_a_file_that_isnt_there(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    track = world.record("Gone", sounds.noise(seconds=3))
    (world.folder / f"{track.id}.wav").unlink()
    assert ask(world.ana, track).status_code == 202
    assert envelope.run()["waiting"] == 1  # a drive that's off, maybe: only a scan says that it's gone
    assert ask(world.ana, track).json()["reason"] == "unavailable"
    get_redis().flushall()
    audio = world.db.get(AudioFile, track.primary_audio_file_id)
    assert audio is not None
    audio.status = "missing"
    world.db.commit()
    assert ask(world.ana, track).status_code == 202
    with v.recorded_events(monkeypatch) as seen:
        assert envelope.run()["failed"] == 1
    assert seen.realtime[-1][2] == {"track_id": str(track.id), "state": "failed"}
    _fails(ask(world.ana, track), 409, "conflict", "missing")
    (name,) = get_redis().keys("visualizer:envelope:failed:*")
    assert 0 < get_redis().ttl(name) <= envelope.WAIT_S  # it may come back


@needs_ffmpeg
def test_a_file_that_cant_be_read(world: World) -> None:
    track = world.record("Broken", sounds.noise(seconds=1))
    (world.folder / f"{track.id}.wav").write_bytes(b"this is no sound" * 400)
    assert ask(world.ana, track).status_code == 202
    assert envelope.run()["failed"] == 1
    _fails(ask(world.ana, track), 409, "conflict", "undecodable")
    left = get_redis().ttl(next(iter(get_redis().keys("visualizer:envelope:failed:*"))))
    assert 0 < left <= envelope.FAILED_S


@needs_ffmpeg
@pytest.mark.parametrize("reason", ["budget", "unavailable", "archived"])
def test_a_file_out_of_reach_is_no_error(world: World, monkeypatch: pytest.MonkeyPatch, reason: str) -> None:
    track = world.record("Far away", sounds.noise(seconds=1))

    def refuse(*args: Any, **more: Any) -> Any:
        raise media.MediaUnavailable(reason)

    monkeypatch.setattr(media, "pass_for", refuse)
    assert ask(world.ana, track).status_code == 202
    with v.recorded_events(monkeypatch) as seen:
        assert envelope.run()["waiting"] == 1
    assert seen.realtime == []
    found = ask(world.ana, track)
    assert found.status_code == 202
    assert (found.json()["state"], found.json()["reason"]) == ("waiting", reason)
    assert 60_000 <= found.json()["retry_after_ms"] <= 900_000
    assert get_redis().llen("visualizer:envelope:queue") == 0


# --- switches ---------------------------------------------------------------------------------------------------------------------


@needs_ffmpeg
def test_switched_off(world: World, cache: Path, dispatched: Tasks) -> None:
    track = world.record("Loop", sounds.noise(seconds=2))
    ask(world.ana, track)
    envelope.run()
    etag = ask(world.ana, track).headers["etag"]
    assert len(list(cache.iterdir())) == 1
    assert world.ana.get(f"{API}/capabilities").json()["stored_analysis"] is True

    dispatched.clear()
    body = VisualizerSettings(stored_analysis=False).model_dump(mode="json")
    changed = world.admin.put("/api/v1/settings/visualizer", json=body)
    assert changed.status_code == 200, changed.text
    assert (envelope.TASK, {}) in dispatched  # its folder is emptied
    envelope.run()
    assert list(cache.iterdir()) == []
    assert world.ana.get(f"{API}/capabilities").json()["stored_analysis"] is False
    _fails(ask(world.ana, track), 409, "conflict", "stored_analysis_off")
    _fails(ask(world.ana, track, headers={"If-None-Match": etag}), 409, "conflict", "stored_analysis_off")

    v.set_settings(world.db, stored_analysis=True, enabled=False)
    _fails(ask(world.ana, track), 409, "visualizer_disabled", "server")
    v.set_settings(world.db, enabled=True)
    v.set_preferences(world.db, world.users["ana"], enabled=False)
    _fails(ask(world.ana, track), 409, "visualizer_disabled", "person")
    assert ask(world.ben, track).status_code == 202


@needs_ffmpeg
def test_switched_off_while_songs_wait(world: World, cache: Path) -> None:
    track = world.record("Loop", sounds.noise(seconds=2))
    ask(world.ana, track)
    v.set_settings(world.db, stored_analysis=False)
    assert envelope.run()["skipped"] == 1
    assert not cache.exists() or list(cache.iterdir()) == []


def test_without_ffmpeg(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    track = world.record("Loop", sounds.noise(seconds=1))
    monkeypatch.setattr(decoding, "ffmpeg_binary", lambda: None)
    _fails(ask(world.ana, track), 503, "ffmpeg_missing")
    assert world.ana.get(f"{API}/capabilities").json()["stored_analysis"] is False


@needs_ffmpeg
def test_in_recovery_mode_nothing_new_is_made(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    ready = world.record("Ready", sounds.noise(seconds=1))
    ask(world.ana, ready)
    envelope.run()
    other = world.record("Not yet", sounds.noise(seconds=1))
    ask(world.ana, other)
    monkeypatch.setattr(recovery_mode, "is_active", lambda db: True)
    assert envelope.run()["skipped"] == 1
    assert ask(world.ana, ready).status_code == 200
    _fails(ask(world.ana, other), 503, "service_unavailable", "recovery")


# --- which sound ------------------------------------------------------------------------------------------------------------------


@needs_ffmpeg
def test_a_part_of_a_compilation_is_its_own_song(world: World, cache: Path) -> None:
    parts = [sounds.sine(200, -20, 5), sounds.sine(3000, -20, 5), sounds.sine(200, -20, 5)]
    mix = world.record("Mix", np.concatenate(parts))
    second = part_of(world.db, mix, "Second", 5000, 10_000)
    ask(world.ana, second)
    assert envelope.run()["ready"] == 1
    found = ask(world.ana, second).json()
    assert found["track_id"] == str(second.id)
    assert found["duration_ms"] == found["covers_ms"] == 5000 and found["frames"] == 101
    bands = _bytes(found["bands"]).reshape(-1, 16)
    edges = sound.band_edges()
    assert edges[int(bands[50].argmax())] <= 3000 < edges[int(bands[50].argmax()) + 1]
    assert ask(world.ana, mix).status_code == 202  # the whole is another analysis
    # other borders: made again
    row = world.db.get(VirtualTrack, second.id)
    assert row is not None
    row.end_ms = 9000
    world.db.commit()
    assert ask(world.ana, second).status_code == 202


@needs_ffmpeg
def test_a_song_longer_than_the_limit_says_what_is_covered(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(envelope, "MAX_MINUTES", 0.1)  # 6 seconds
    track = world.record("Long", sounds.noise(seconds=10))
    ask(world.ana, track)
    envelope.run()
    found = ask(world.ana, track).json()
    assert found["duration_ms"] == 10_000
    assert found["covers_ms"] == pytest.approx(6000, abs=30)
    assert found["frames"] == found["covers_ms"] * 20 // 1000 + 1
    assert found["sections"][-1]["end"] == pytest.approx(6, abs=0.03)


@needs_ffmpeg
def test_a_replaced_file_gets_a_new_analysis(world: World) -> None:
    track = world.record("Song", sounds.noise(seconds=2))
    ask(world.ana, track)
    envelope.run()
    etag = ask(world.ana, track).headers["etag"]
    audio = world.db.get(AudioFile, track.primary_audio_file_id)
    assert audio is not None
    audio.relative_path = "moved/elsewhere.wav"  # only its place: nothing to do again
    world.db.commit()
    assert ask(world.ana, track, headers={"If-None-Match": etag}).status_code == 304
    audio.media_version = "0123456789abcdef"
    world.db.commit()
    assert ask(world.ana, track, headers={"If-None-Match": etag}).status_code == 202


@needs_ffmpeg
def test_a_file_replaced_while_it_waits_isnt_analysed_under_the_old_name(world: World, cache: Path) -> None:
    track = world.record("Song", sounds.noise(seconds=1))
    ask(world.ana, track)
    audio = world.db.get(AudioFile, track.primary_audio_file_id)
    assert audio is not None
    audio.media_version = "0123456789abcdef"
    world.db.commit()
    assert envelope.run()["skipped"] == 1
    assert ask(world.ana, track).status_code == 202


# --- a worker that dies --------------------------------------------------------------------------------------------------------------


@needs_ffmpeg
def test_a_worker_that_died_doesnt_leave_it_preparing(world: World, dispatched: Tasks) -> None:
    track = world.record("Song", sounds.noise(seconds=1))
    ask(world.ana, track)
    client = get_redis()
    # it took the song from the list, renewed its marks for the last time and is gone
    client.delete("visualizer:envelope:queue")
    (job,) = client.keys("visualizer:envelope:job:*")
    client.set(job, "running", ex=envelope.ALIVE_S)
    assert ask(world.ana, track).status_code == 202
    assert client.llen("visualizer:envelope:queue") == 0
    client.delete(job)  # 90 seconds later
    dispatched.clear()
    assert ask(world.ana, track).status_code == 202
    assert client.llen("visualizer:envelope:queue") == 1 and (envelope.TASK, {}) in dispatched
    assert envelope.run()["ready"] == 1


@needs_ffmpeg
def test_one_runner_per_machine(world: World) -> None:
    track = world.record("Song", sounds.noise(seconds=1))
    ask(world.ana, track)
    client = get_redis()
    client.set(f"visualizer:envelope:runner:{envelope._host()}", "somebody", ex=60)
    assert sum(envelope.run().values()) == 0
    assert client.llen("visualizer:envelope:queue") == 1
    client.delete(f"visualizer:envelope:runner:{envelope._host()}")
    assert envelope.run()["ready"] == 1


@needs_ffmpeg
def test_a_song_that_brings_workers_down_is_left_alone(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    track = world.record("Song", sounds.noise(seconds=1))

    def die(*args: Any, **more: Any) -> Any:
        raise MemoryError

    monkeypatch.setattr(envelope, "analyse", die)
    for _ in range(envelope.TRIES):
        assert ask(world.ana, track).status_code == 202
        assert envelope.run()["failed"] == 1
    assert ask(world.ana, track).status_code == 202
    assert envelope.run()["failed"] == 1
    _fails(ask(world.ana, track), 409, "conflict", "undecodable")


@needs_ffmpeg
def test_the_newest_comes_first_and_the_list_ends_somewhere(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(envelope, "MAX_QUEUE", 2)
    tracks = [world.record(f"Song {n}", sounds.noise(seconds=1)) for n in range(3)]
    for track in tracks:
        ask(world.ana, track)
    order: list[uuid.UUID] = []
    real = envelope._one
    monkeypatch.setattr(envelope, "_one", lambda i, *rest: (order.append(i), real(i, *rest))[1])
    envelope.run()
    assert order == [tracks[2].id, tracks[1].id]
    assert ask(world.ana, tracks[0]).status_code == 202  # fell off the end: asking again puts it back
    assert get_redis().llen("visualizer:envelope:queue") == 1


# --- the folder ---------------------------------------------------------------------------------------------------------------------


def _pretend(cache: Path, name: str, size: int, age_s: float) -> Path:
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / name
    path.write_bytes(b"\0" * size)
    os.utime(path, (time.time() - age_s,) * 2)
    return path


def test_what_was_read_longest_ago_goes_first(cache: Path) -> None:
    names = [f"{n:032x}.0123456789abcdef.a{sound.ALGORITHM}.sva" for n in range(4)]
    kept = [
        _pretend(cache, name, 400_000, age) for name, age in zip(names, (400, 100, 300, 200), strict=True)
    ]
    assert envelope.prune(1) == 2  # 1.6 MB, 1 MB allowed
    assert [p.exists() for p in kept] == [False, True, False, True]
    assert envelope.prune(1) == 0
    assert envelope.prune(0) == 2


def test_leftovers_go(cache: Path) -> None:
    old = _pretend(cache, f"{1:032x}.0123456789abcdef.a0.sva", 10, 0)
    piece = _pretend(cache, f".{1:032x}.x.sva.1234.tmp", 10, 7200)
    fresh = _pretend(cache, f".{2:032x}.x.sva.1234.tmp", 10, 5)
    assert envelope.prune(256) == 2
    assert not old.exists() and not piece.exists() and fresh.exists()


@needs_ffmpeg
def test_the_hourly_step_keeps_the_folder_small_and_wakes_the_runner(
    world: World, cache: Path, dispatched: Tasks
) -> None:
    track = world.record("Song", sounds.noise(seconds=1))
    ask(world.ana, track)
    dispatched.clear()
    _pretend(cache, f"{1:032x}.0123456789abcdef.a0.sva", 10, 0)
    done = tick.run(only="envelopes.prune")
    assert done == {"envelopes.prune": 1}
    assert dispatched == [(envelope.TASK, {})]


@needs_ffmpeg
def test_a_broken_cache_file_is_made_again(world: World, cache: Path) -> None:
    track = world.record("Song", sounds.noise(seconds=1))
    ask(world.ana, track)
    envelope.run()
    (path,) = cache.iterdir()
    whole = path.read_bytes()
    for broken in (whole[:-20], b"", whole[:13] + b"\0" * 50, b"something else"):
        path.write_bytes(broken)
        assert ask(world.ana, track).status_code == 202
        assert not path.exists()
        assert envelope.run()["ready"] == 1
    assert ask(world.ana, track).status_code == 200


# --- reading it at a position (lights) --------------------------------------------------------------------------------------------------


@needs_ffmpeg
def test_reading_at_a_position(world: World, db: Session) -> None:
    song = sounds.arranged()
    track = world.record("Song", song.samples)
    assert envelope.peek(db, track) is None
    assert get_redis().keys("visualizer:envelope:*") == []  # looking starts nothing
    ask(world.ana, track)
    envelope.run()
    stored = envelope.peek(db, track)
    assert stored is not None
    reader = stored.reader()
    drop = next(at for at, kind in zip(song.starts, song.kinds, strict=True) if kind == "drop")
    before, after = reader.at(drop - 5), reader.at(drop + 5)
    assert before is not None and after is not None
    assert before.section is not None and after.section is not None
    assert (before.section["kind"], after.section["kind"]) == ("rise", "drop")
    assert after.section_index == before.section_index + 1
    assert after.rms > before.rms and after.loudness is not None and -40 < after.loudness < 0
    assert len(after.bands) == 16 and all(0 <= b <= 1 for b in after.bands)
    assert after.bpm == pytest.approx(128, rel=0.01)
    beat = next(b for b in stored.head["beats"] if b > drop + 4)
    on, half = reader.at(beat + 0.001), reader.at(beat + 0.234)
    assert on is not None and half is not None
    assert on.beat_phase < 0.05 and half.beat_phase == pytest.approx(0.5, abs=0.05)
    assert on.beat_index == half.beat_index
    assert reader.at(-0.1) is None and reader.at(song.seconds + 1) is None
    assert reader.at(0) is not None and reader.at(reader.covers_s) is not None
