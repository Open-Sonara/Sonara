"""Sonara Rewind — periods, story cards, personality, the archive, playlists, quizzes and challenges
(Phase 13, completed in Phase 27: leak-free quiz payloads, unambiguous choices, frozen playlists, server timing)."""

from __future__ import annotations

import importlib.util
import itertools
import json
import random
import re
import shutil
import subprocess
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Artist,
    Artwork,
    LibraryScan,
    ListeningEvent,
    RewindChallenge,
    RewindQuiz,
    RewindReport,
    Track,
    User,
)
from sonara.services.library import scanner, transcode
from sonara.services.library.text import fold
from sonara.services.rewind import quiz as quizzes
from sonara.services.rewind import report
from tests.audio import make_mp3, png_bytes
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration

YEAR = 2025
DELUXE = "Afterglow (Deluxe Edition)"
COVERS = {"Afterglow": (200, 40, 40), DELUXE: (200, 40, 40), "Leaves": (40, 160, 60), "Storm": (90, 90, 90),
          "Space Score": (30, 30, 160)}  # fmt: skip
SONGS = [  # title, artist, album, year, genre
    ("Night Drive", "Neon Coast", "Afterglow", "1986", "Electronic"),
    ("City Lights", "Neon Coast", "Afterglow", "1986", "Electronic"),
    ("Pulse", "Neon Coast", "Afterglow", "1986", "Electronic"),
    ("Morning Tea", "Willow", "Leaves", "2019", "Folk"),
    ("River Song", "Willow", "Leaves", "2019", "Folk"),
    ("Thunder", "Iron Field", "Storm", "1999", "Rock"),
    ("Old Road", "Iron Field", "Storm", "1999", "Rock"),
    ("Star Theme", "Orchestra Nine", "Space Score", "2010", "Soundtrack"),
    # The same song again on a deluxe edition with the very same cover: never a second right answer.
    ("Night Drive", "Neon Coast", DELUXE, "1986", "Electronic"),
]
DELUXE_DRIVE = "Night Drive@deluxe"


@pytest.fixture
def history(client: TestClient, music_dir: Path, db: Session) -> dict[str, Any]:
    for i, (title, artist, album, year, genre) in enumerate(SONGS):
        make_mp3(music_dir / f"{i:02d}.mp3", title=title, artist=artist, album=album, year=year, genre=genre,
                 track=f"{i % 3 + 1}/3", seconds=60, picture=png_bytes(COVERS[album], size=64))  # fmt: skip
    admin = complete_setup(client)
    assert admin.post("/api/v1/library/roots", json={"name": "M", "path": str(music_dir)}).status_code == 201
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id) == "completed"
    db.expire_all()
    tracks: dict[str, str] = {}
    for track in db.scalars(select(Track)):
        album = db.get(Album, track.album_id) if track.album_id else None
        tracks[DELUXE_DRIVE if album and album.title == DELUXE else track.title] = str(track.id)
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None
    events: list[tuple[str, datetime]] = []
    # 2025: lots of late-night electronic listening, a binge day, and a few others.
    for day in range(40):
        at = datetime(YEAR, 3, 1, 23, 30, tzinfo=UTC) + timedelta(days=day)
        events.append(("Night Drive", at))
        events.append(("City Lights" if day % 2 else "Pulse", at + timedelta(minutes=5)))
    for i in range(6):
        events.append(("Night Drive", datetime(YEAR, 5, 20, 1, i * 4, tzinfo=UTC)))  # binge day
    events.append(("Morning Tea", datetime(YEAR, 1, 2, 8, tzinfo=UTC)))  # first play of the year
    events.append(("Thunder", datetime(YEAR, 12, 30, 21, tzinfo=UTC)))  # last play of the year
    for day in range(3):
        events.append(("Star Theme", datetime(YEAR, 7, 10 + day, 12, tzinfo=UTC)))
    for day in range(2):
        events.append((DELUXE_DRIVE, datetime(YEAR, 6, 1 + day, 12, tzinfo=UTC)))
    # 2024: mostly folk and rock, for comparisons (Neon Coast rises in 2025).
    for day in range(30):
        at = datetime(YEAR - 1, 4, 1, 9, tzinfo=UTC) + timedelta(days=day)
        events.append(("River Song" if day % 2 else "Old Road", at))
    events.append(("Night Drive", datetime(YEAR - 1, 9, 1, 9, tzinfo=UTC)))
    for i, (title, at) in enumerate(events):
        add_play(db, user.id, tracks[title], at, f"rw-{i}")
    db.commit()
    return {"admin": admin, "tracks": tracks, "user_id": user.id}


def add_play(db: Session, user_id: uuid.UUID, track_id: str, at: datetime, client_id: str) -> None:
    db.add(ListeningEvent(user_id=user_id, track_id=uuid.UUID(track_id), client_event_id=client_id, started_at=at,
                          ended_at=at + timedelta(seconds=60), played_ms=60_000, duration_ms=60_000, counted=True,
                          completed=True))  # fmt: skip


@pytest.fixture
def fake_ffmpeg(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[list[str]]]:
    """Pretend FFmpeg is installed and ran: write a small file where the command says the output goes. The clips
    it makes are removed afterwards (the transcoding cache is shared by the whole test session)."""
    calls: list[list[str]] = []

    def run(args: list[str], **_: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append(args)
        Path(args[-1]).write_bytes(b"OggS" + b"\x00" * 2048)
        return subprocess.CompletedProcess(args, 0, b"", b"")

    monkeypatch.setattr(transcode, "ffmpeg_binary", lambda: "ffmpeg")
    monkeypatch.setattr(transcode.subprocess, "run", run)
    yield calls
    shutil.rmtree(transcode.cache_dir() / "quiz-clips", ignore_errors=True)


def card(data: dict[str, Any], kind: str) -> dict[str, Any] | None:
    return next((c for c in data["cards"] if c["type"] == kind), None)


def the_user(db: Session, history: dict[str, Any]) -> User:
    user = db.get(User, history["user_id"])
    assert user is not None
    return user


def library_ids(db: Session) -> set[str]:
    """Every id a question could give its answer away with: tracks, albums, artists and artwork."""
    ids: set[str] = set()
    for model in (Track, Album, Artist, Artwork):
        ids |= {str(i) for i in db.scalars(select(model.id))}
    return ids


def assert_no_leak(payload: Any, ids: set[str]) -> None:
    dumped = json.dumps(payload, default=str)
    leaked = [i for i in ids if i in dumped or i.replace("-", "") in dumped]
    assert not leaked, f"answer-identifying ids in {dumped}"


def assert_public_question(payload: dict[str, Any], ids: set[str]) -> None:
    assert set(payload) == {"index", "type", "prompt", "media", "choices"}, payload
    assert "answer" not in payload and "explanation" not in payload
    assert all(set(c) == {"label"} for c in payload["choices"]), payload["choices"]
    assert set(payload["media"]) <= {"clip", "cover"}
    if "clip" in payload["media"]:
        assert set(payload["media"]["clip"]) == {"url", "duration_s"}
    if "cover" in payload["media"]:
        assert set(payload["media"]["cover"]) == {"url"}
    assert_no_leak(payload, ids)


# --- periods and the report ----------------------------------------------------------------------------------------


def test_periods_parse_in_the_users_time_zone(history: dict[str, Any], db: Session) -> None:
    user = the_user(db, history)
    tz = report.user_zone(db, user, "Europe/Berlin")
    now = datetime(2026, 11, 29, 12, tzinfo=UTC)
    kind, p = report.parse(db, user, "2025-Q2", tz, now=now)
    assert kind == "quarter" and (p.first_day.isoformat(), p.last_day.isoformat()) == (
        "2025-04-01",
        "2025-06-30",
    )
    assert p.start == datetime(2025, 3, 31, 22, tzinfo=UTC)  # local midnight in Berlin
    kind, p = report.parse(db, user, "2025-W01", tz, now=now)
    assert kind == "week" and p.first_day.isoformat() == "2024-12-30"
    kind, p = report.parse(db, user, "2025-02-10..2025-02-20", tz, now=now)
    assert kind == "custom" and p.days == 11
    for bad in ("2025-13", "1969", "2025-W60", "2025-03-01..2025-02-01", "yesterday"):
        with pytest.raises(ValidationFailed):
            report.parse(db, user, bad, tz, now=now)
    prev = report.previous("quarter", report.parse(db, user, "2025-Q1", tz, now=now)[1])
    assert prev is not None and prev.first_day.isoformat() == "2024-10-01"


def test_periods_list_older_weeks(history: dict[str, Any]) -> None:
    admin: ApiClient = history["admin"]
    data = admin.get("/api/v1/rewind/periods").json()
    weeks = {w["key"]: w for w in data["weeks"]}
    assert weeks["2025-W21"] == {
        "key": "2025-W21",
        "year": 2025,
        "week": 21,
        "first_day": "2025-05-19",
        "plays": 6,
    }
    assert "2024-W14" in weeks  # April 2024
    keys = [w["key"] for w in data["weeks"]]
    assert keys == sorted(keys, reverse=True)  # newest first
    old_week = admin.get("/api/v1/rewind/2025-W21").json()
    assert old_week["kind"] == "week" and old_week["available"] and old_week["finalized"]


def test_annual_rewind_cards_and_personality(history: dict[str, Any], db: Session) -> None:
    admin: ApiClient = history["admin"]
    data = admin.get(f"/api/v1/rewind/{YEAR}").json()
    assert data["available"] and data["kind"] == "year" and data["finalized"] and data["stored"]
    assert data["version"] == report.REPORT_VERSION and data["personality_hidden"] is False
    minutes = card(data, "listening_time")
    assert (
        minutes is not None
        and minutes["minutes"] == data["totals"]["plays"]
        and minutes["previous_minutes"] == 31
    )
    top = card(data, "top_track")
    assert top is not None and top["track"]["title"] == "Night Drive" and top["plays"] == 46
    assert card(data, "top_artist")["artist"]["name"] == "Neon Coast"  # type: ignore[index]
    assert card(data, "top_album")["album"]["title"] == "Afterglow"  # type: ignore[index]
    assert card(data, "top_genre")["genre"] == "Electronic"  # type: ignore[index]
    assert card(data, "top_decade")["decade"] == "1980s"  # type: ignore[index]
    assert card(data, "longest_streak")["days"] >= 40  # type: ignore[index]
    assert card(data, "first_track")["track"]["title"] == "Morning Tea"  # type: ignore[index]
    assert card(data, "last_track")["track"]["title"] == "Thunder"  # type: ignore[index]
    assert card(data, "busiest_day")["date"] == f"{YEAR}-05-20"  # type: ignore[index]
    repeat = card(data, "repeat_day")
    assert (
        repeat is not None and repeat["track"]["title"] == "Night Drive" and repeat["date"] == f"{YEAR}-05-20"
    )
    assert card(data, "rising_artist")["artist"]["name"] == "Neon Coast"  # type: ignore[index]
    shift = card(data, "genre_shift")
    assert shift is not None and shift["gained"]["genre"] == "Electronic"
    assert card(data, "top_hour")["hour"] == 23  # type: ignore[index]
    # Night Drive is 46 of 93 plays, but no song reached 10 plays in a day: only the pattern that counted is named.
    personality = data["personality"]
    assert personality is not None and personality["code"] == "repeat_button"
    assert personality["reasons"] == ["Your top track made up 49% of your plays (10% or more counts)."]
    assert personality["runner_up"]["code"] == "night_owl" and "not a personality test" in personality["note"]

    # Finished periods are kept as they were; regenerating is explicit.
    stored = db.scalar(select(RewindReport).where(RewindReport.period_key == str(YEAR)))
    assert stored is not None
    stored.data = {**stored.data, "marker": "kept"}
    db.commit()
    assert admin.get(f"/api/v1/rewind/{YEAR}").json().get("marker") == "kept"
    assert "marker" not in admin.post(f"/api/v1/rewind/{YEAR}/regenerate").json()
    archive = admin.get("/api/v1/rewind/archive").json()["items"]
    assert archive[0]["period_key"] == str(YEAR) and archive[0]["top_track"]["title"] == "Night Drive"
    assert archive[0]["personality"] == "The Repeat Button"
    years = admin.get("/api/v1/rewind/periods").json()["years"]
    assert [y["year"] for y in years] == [YEAR, YEAR - 1]

    # Not enough listening: no Rewind, nothing invented.
    empty = admin.get(f"/api/v1/rewind/{YEAR}-02").json()
    assert empty["available"] is False and empty["cards"] == [] and empty["stored"] is False


def test_busiest_day_for_lifetime_and_long_ranges(history: dict[str, Any]) -> None:
    """Periods longer than two years used to lose the "most active day" card (no daily buckets past 731 days)."""
    admin: ApiClient = history["admin"]
    for key in ("all", "2023-01-01..2025-12-31"):
        data = admin.get(f"/api/v1/rewind/{key}").json()
        assert data["period"]["days"] > 731, key
        busiest = card(data, "busiest_day")
        assert busiest == {"type": "busiest_day", "date": f"{YEAR}-05-20", "minutes": 6, "plays": 6}, key


def test_the_personality_can_be_hidden(history: dict[str, Any]) -> None:
    admin: ApiClient = history["admin"]
    prefs = admin.get("/api/v1/me/preferences").json()
    hidden = {**prefs, "preferences": {**prefs["preferences"], "rewind": {"show_personality": False}}}
    assert admin.put("/api/v1/me/preferences", json=hidden).status_code == 200
    data = admin.get(f"/api/v1/rewind/{YEAR}").json()
    assert data["personality"] is None and data["personality_hidden"] is True and data["cards"]
    assert admin.get("/api/v1/rewind/archive").json()["items"][0]["personality"] is None
    assert admin.get("/api/v1/rewind/all").json()["personality"] is None  # live periods too
    shown = {**prefs, "preferences": {**prefs["preferences"], "rewind": {"show_personality": True}}}
    assert admin.put("/api/v1/me/preferences", json=shown).status_code == 200
    data = admin.get(f"/api/v1/rewind/{YEAR}").json()
    assert (
        data["personality"]["code"] == "repeat_button" and data["personality_hidden"] is False
    )  # still stored


def _metrics(**over: Any) -> dict[str, Any]:
    base = {"plays": 100, "night_share": 0.0, "genre_count": 3, "genre_diversity": 0.4, "nostalgia_share": 0.0,
            "nostalgia_cutoff": 2005, "top_track_share": 0.02, "max_day_repeats": 2, "soundtrack_share": 0.0,
            "electronic_share": 0.0, "completed_albums": 0, "decades_10pct": 1}  # fmt: skip
    return {**base, **over}


def test_personality_explanations_match_their_thresholds() -> None:
    owl = report.personality(_metrics(night_share=0.4))
    assert owl is not None and owl["code"] == "night_owl"
    assert owl["summary"] == "More than a third of your plays happen late at night."  # 40% isn't "most"
    assert owl["reasons"] == [
        "40% of your plays were between 10 pm and 4 am (35% or more makes a Night Owl)."
    ]
    assert report.personality(_metrics(night_share=0.6))["summary"].startswith("Most of your listening")  # type: ignore[index]
    assert report.personality(_metrics(night_share=0.34)) is None
    # a share of the plays whose time of day is known says so, and needs enough of them
    known = report.personality(_metrics(night_share=0.6, timed_plays=40))
    assert known is not None and known["summary"] == (
        "Most of your plays whose time of day is known were late at night."
    )
    assert "of your plays whose time of day is known were between" in known["reasons"][0]
    assert report.personality(_metrics(night_share=0.9, timed_plays=19)) is None

    by_day = report.personality(_metrics(max_day_repeats=12))
    assert by_day is not None and by_day["code"] == "repeat_button"
    assert by_day["reasons"] == ["You played one song 12 times in a single day (10 or more counts)."]
    both = report.personality(_metrics(max_day_repeats=12, top_track_share=0.15))
    assert both is not None and len(both["reasons"]) == 2

    explorer = report.personality(_metrics(genre_count=14, genre_diversity=0.8))
    assert explorer is not None and explorer["code"] == "genre_explorer" and len(explorer["reasons"]) == 2
    assert (
        report.personality(_metrics(genre_count=14, genre_diversity=0.5)) is None
    )  # many genres, but uneven
    nostalgic = report.personality(_metrics(nostalgia_share=0.5))
    assert nostalgic is not None and "released in 2005 or earlier" in nostalgic["reasons"][0]
    assert report.personality(_metrics(night_share=0.9, plays=19)) is None  # too little listening


# --- playlists -----------------------------------------------------------------------------------------------------


def test_rewind_playlists_are_frozen_with_the_report(history: dict[str, Any], db: Session) -> None:
    admin: ApiClient = history["admin"]
    tracks = history["tracks"]
    listing = admin.get(f"/api/v1/rewind/{YEAR}/playlists").json()
    assert listing["frozen"] is True
    items = {c["key"]: c for c in listing["items"]}
    top = items["top_100"]["track_ids"]
    assert top[0] == tracks["Night Drive"] and tracks["City Lights"] in top
    stored = db.scalar(select(RewindReport).where(RewindReport.period_key == str(YEAR)))
    assert stored is not None and stored.collections is not None and set(stored.collections) == {
        "top_100", "favorite_artists", "discovered_genre", "forgotten_favorites", "year_in_music", "late_night",
        "discoveries", "most_repeated"}  # fmt: skip

    # New listening in the finished year doesn't change its playlists...
    user_id = history["user_id"]
    for i in range(60):
        add_play(
            db,
            user_id,
            tracks["Old Road"],
            datetime(YEAR, 8, 1, 12, tzinfo=UTC) + timedelta(hours=i),
            f"late-{i}",
        )
    db.commit()
    assert admin.get(f"/api/v1/rewind/{YEAR}/playlists").json()["items"][0]["track_ids"] == top
    # ...tracks that can't be played any more are left out...
    city = db.get(Track, uuid.UUID(tracks["City Lights"]))
    assert city is not None
    city.available = False
    db.commit()
    now_top = {c["key"]: c for c in admin.get(f"/api/v1/rewind/{YEAR}/playlists").json()["items"]}["top_100"]
    assert now_top["track_ids"] == [t for t in top if t != tracks["City Lights"]]
    saved = admin.post(f"/api/v1/rewind/{YEAR}/playlists/top_100", json={})
    assert saved.status_code == 201, saved.text
    playlist = admin.get(f"/api/v1/playlists/{saved.json()['playlist_id']}").json()
    assert (
        playlist["name"].startswith("Your Top 100 Songs")
        and playlist["entry_count"] == now_top["track_count"]
    )
    assert admin.post(f"/api/v1/rewind/{YEAR}/playlists/nope", json={}).status_code == 404
    # ...and only regenerating rebuilds them.
    admin.post(f"/api/v1/rewind/{YEAR}/regenerate")
    regenerated = {c["key"]: c for c in admin.get(f"/api/v1/rewind/{YEAR}/playlists").json()["items"]}
    assert regenerated["top_100"]["track_ids"][0] == tracks["Old Road"]

    # Reports stored before playlists were frozen capture them the first time they are asked for.
    db.expire_all()
    stored = db.scalar(select(RewindReport).where(RewindReport.period_key == str(YEAR)))
    assert stored is not None
    stored.collections = None
    db.commit()
    assert admin.get(f"/api/v1/rewind/{YEAR}/playlists").json()["frozen"] is True
    db.expire_all()
    assert db.scalar(select(RewindReport.collections).where(RewindReport.period_key == str(YEAR))) is not None
    # Periods that aren't stored are built from the history as it is now.
    assert admin.get("/api/v1/rewind/all/playlists").json()["frozen"] is False


# --- quizzes -------------------------------------------------------------------------------------------------------


def _quiz_with_every_type(db: Session, user: User) -> RewindQuiz:
    _, p = report.parse(db, user, str(YEAR), report.user_zone(db, user))
    questions = []
    for kind in quizzes.PERSONAL_TYPES:
        found = quizzes.generate(db, user, p, "normal", 1, (kind,), seed=11, clips=True)
        assert found, f"no {kind} question"
        questions.append(found[0])
    quiz = RewindQuiz(user_id=user.id, period_key=str(YEAR), difficulty="normal", questions=questions,
                      time_bonus=True, served_at={})  # fmt: skip
    db.add(quiz)
    db.commit()
    return quiz


def test_question_payloads_reveal_nothing_about_the_answer(
    history: dict[str, Any], db: Session, client: TestClient, fake_ffmpeg: list[list[str]]
) -> None:
    admin: ApiClient = history["admin"]
    user = the_user(db, history)
    ids = library_ids(db)
    quiz = _quiz_with_every_type(db, user)
    base = f"/api/v1/rewind/quizzes/{quiz.id}"
    summary = admin.get(base).json()
    assert summary["question_count"] == len(quizzes.PERSONAL_TYPES) and "questions" not in summary
    assert_no_leak(summary, ids)
    assert admin.get(f"{base}/questions/1").status_code == 409  # never ahead of the next question
    assert admin.get(f"{base}/questions/1/clip").status_code == 404  # nor its media
    friend_id = admin.post("/api/v1/users", json={"username": "pat", "password": "pat-password-123",
                                                  "display_name": "Pat", "roles": ["user"]})  # fmt: skip
    assert friend_id.status_code == 201
    friend = login(TestClient(client.app), "pat", "pat-password-123")
    seen_types = set()
    for index, stored in enumerate(quiz.questions):
        payload = admin.get(f"{base}/questions/{index}").json()
        assert_public_question(payload, ids)
        assert payload["type"] == stored["type"] and payload["index"] == index
        seen_types.add(payload["type"])
        clip = payload["media"].get("clip")
        if stored["media"].get("clip"):
            assert clip == {"url": f"{base}/questions/{index}/clip", "duration_s": 10}
            r = admin.get(clip["url"], params={"formats": "opus,mp3"})
            assert r.status_code == 200 and r.headers["content-type"] == "audio/ogg", r.text
            assert "filename" not in r.headers.get("content-disposition", "")
            assert_no_leak(dict(r.headers), ids)
            cmd = fake_ffmpeg[-1]
            # Only the question's seconds, every tag and picture stripped.
            assert cmd[cmd.index("-ss") + 1] == f"{stored['media']['clip']['start_s']:.2f}"
            assert cmd[cmd.index("-t") + 1] == "10.00" and cmd[cmd.index("-map_metadata") + 1] == "-1"
            assert cmd.index("-ss") < cmd.index("-i") and "libopus" in cmd
            assert friend.get(clip["url"]).status_code == 404  # someone else's quiz
        else:
            assert clip is None
        if stored["media"].get("artwork_id"):
            cover = payload["media"]["cover"]
            r = admin.get(cover["url"])
            assert r.status_code == 200 and r.headers["content-type"].startswith("image/")
            assert friend.get(cover["url"]).status_code == 404
        result = admin.post(f"{base}/answers", json={"question": index, "choice": stored["answer"]}).json()
        assert result["correct"] and result["correct_choice"] == stored["answer"]
        assert_no_leak(result, ids)
    assert seen_types == set(quizzes.PERSONAL_TYPES)
    assert_no_leak(admin.get(base).json(), ids)
    assert friend.get(base).status_code == 404 and friend.get(f"{base}/questions/0").status_code == 404


def test_challenge_payloads_reveal_nothing(
    history: dict[str, Any], db: Session, fake_ffmpeg: list[list[str]]
) -> None:
    del fake_ffmpeg
    admin: ApiClient = history["admin"]
    ids = library_ids(db)
    created = admin.post(
        "/api/v1/rewind/challenges", json={"name": "Leaks", "difficulty": "expert", "count": 10}
    )
    assert created.status_code == 201, created.text
    assert_no_leak(created.json(), ids)
    taken = admin.post(f"/api/v1/rewind/challenges/{created.json()['code']}/quiz").json()
    assert_no_leak(taken, ids)
    for index in range(taken["question_count"]):
        payload = admin.get(f"/api/v1/rewind/quizzes/{taken['id']}/questions/{index}").json()
        assert_public_question(payload, ids)
        assert (
            admin.post(
                f"/api/v1/rewind/quizzes/{taken['id']}/answers", json={"question": index, "choice": 0}
            ).status_code
            == 200
        )


def _labels_ok(question: dict[str, Any]) -> None:
    folded = [fold(c["label"]) for c in question["choices"]]
    assert len(folded) == len(set(folded)) == 4, question
    assert 0 <= question["answer"] < 4


def test_every_question_has_exactly_one_right_answer(history: dict[str, Any], db: Session) -> None:
    user = the_user(db, history)
    _, p = report.parse(db, user, str(YEAR), report.user_zone(db, user))
    albums = {a.title: a for a in db.scalars(select(Album))}
    prompts: dict[str, set[str]] = {"timeline": set(), "reverse_rewind": set()}
    for seed in range(30):
        for difficulty in quizzes.DIFFICULTIES_ORDER:
            for kind in quizzes.PERSONAL_TYPES:
                found = quizzes.generate(db, user, p, difficulty, 1, (kind,), seed=seed, clips=True)
                for q in found:
                    _labels_ok(q)
                    labels = [c["label"] for c in q["choices"]]
                    if kind == "album_cover":
                        # never two albums with the same (content-addressed) cover or the same core title
                        covers = [albums[label].artwork_id for label in labels if label in albums]
                        assert len(covers) == len(set(covers)), labels
                        assert not {"Afterglow", DELUXE} <= set(labels), labels
                    if kind == "most_played":
                        assert labels.count("Night Drive — Neon Coast") <= 1
                        if labels[q["answer"]] == "Night Drive — Neon Coast":
                            assert "48 times" in q["explanation"]  # both copies of the song counted together
                    if kind == "listening_time":
                        ranges = [_hours(label) for label in labels]
                        assert all(b < c for (_, b), (c, _) in itertools.pairwise(ranges)), labels
                    if kind in prompts:
                        prompts[kind].add(
                            q["prompt"].split(" Which")[0] if kind == "reverse_rewind" else q["prompt"]
                        )
                    if kind == "reverse_rewind":
                        _check_reverse(db, user, p, q)
    assert prompts["timeline"] == {"Which of these artists did you discover first?",
                                   "Which of these songs did you discover first?"}  # fmt: skip
    stats_seen = {re.sub(r"\d+|January|February|March|April|May|June|July|August|September|October|November|December",
                         "#", s) for s in prompts["reverse_rewind"]}  # fmt: skip
    assert {"You played this song # times.", "You played this artist # times.",
            "You listened to this song for # minutes.", "You played this artist on # different days."} <= stats_seen  # fmt: skip
    assert any("peak month" in s for s in stats_seen)


def _hours(label: str) -> tuple[int, int]:
    numbers = [int(n) for n in re.findall(r"\d+", label)]
    return (numbers[0], numbers[-1])


def _check_reverse(db: Session, user: User, p: Any, q: dict[str, Any]) -> None:
    """Exactly one choice has the statistic the prompt states."""
    pool = quizzes._Pool(db, user, p, "normal", random.Random(0), clips=False)
    items = {i.label: i for i in (pool.songs() if "this song" in q["prompt"] else pool.artists()).values()}
    prompt = q["prompt"]
    fits = []
    for c in q["choices"]:
        item = items[c["label"]]
        if m := re.search(r"played this \w+ (\d+) times", prompt):
            fits.append(item.plays == int(m[1]))
        elif m := re.search(r"for (\d+) minutes", prompt):
            fits.append(item.minutes == int(m[1]))
        elif m := re.search(r"on (\d+) different days", prompt):
            fits.append(len(item.days) == int(m[1]))
        else:
            m = re.search(r"was (\w+) (\d{4})", prompt)
            assert m is not None, prompt
            month = f"{m[2]}-{quizzes._MONTHS.index(m[1]) + 1:02d}"
            fits.append(month in item.peak_months())
    assert fits.count(True) == 1 and fits.index(True) == q["answer"], (prompt, q["choices"])


def test_listening_time_ranges_never_share_a_boundary() -> None:
    rng = random.Random(3)
    for rounded in range(1, 400):
        for difficulty in quizzes.DIFFICULTIES_ORDER:
            ranges, answer = quizzes.listening_ranges(rounded, difficulty, rng)
            assert ranges[0][0] >= 1 and ranges[answer][0] <= rounded <= ranges[answer][1]
            assert all(a <= b for a, b in ranges)
            assert all(ranges[i][1] + 1 == ranges[i + 1][0] for i in range(3))  # adjacent, no overlap


def test_expert_distractors_are_the_most_similar(history: dict[str, Any], db: Session) -> None:
    from sonara.services.discovery import library_index

    library_index.clear_cache()
    user = the_user(db, history)
    tracks = history["tracks"]
    target = uuid.UUID(tracks["Night Drive"])
    pool = quizzes._Pool(db, user, None, "expert", random.Random(5), clips=False)
    closest = {str(t) for t in pool.distractor_ids({target}, target=target)[:3]}
    assert closest == {
        tracks["City Lights"],
        tracks["Pulse"],
        tracks[DELUXE_DRIVE],
    }  # same artist, genre and era
    question = quizzes.q_guess_artist(pool)
    assert question is not None and question["type"] == "guess_artist"


def test_quiz_answers_are_checked_and_timed_on_the_server(history: dict[str, Any], db: Session) -> None:
    admin: ApiClient = history["admin"]
    user = the_user(db, history)
    quiz = _quiz_with_every_type(db, user)
    base = f"/api/v1/rewind/quizzes/{quiz.id}"
    questions = quiz.questions
    assert admin.post(f"{base}/answers", json={"question": 1, "choice": 0}).status_code == 409  # in order
    admin.get(f"{base}/questions/0")
    db.expire_all()
    stored = db.get(RewindQuiz, quiz.id)
    assert stored is not None and "0" in stored.served_at
    # Served a minute ago (the 10-second clip is free, the other 50 seconds are not): no time bonus, whatever
    # the client claims.
    stored.served_at = {"0": (utcnow() - timedelta(seconds=60)).isoformat()}
    db.commit()
    admin.get(f"{base}/questions/0")  # serving it again doesn't restart the clock
    first = admin.post(
        f"{base}/answers", json={"question": 0, "choice": questions[0]["answer"], "elapsed_ms": 0}
    ).json()
    assert first["correct"] and first["points"] == 150 and first["elapsed_ms"] >= 59_000
    admin.get(f"{base}/questions/1")
    second = admin.post(f"{base}/answers", json={"question": 1, "choice": questions[1]["answer"]}).json()
    assert (
        second["correct"] and second["streak"] == 2 and 235 <= second["points"] <= 240
    )  # 150 * (1.1 + ~0.5)
    wrong_choice = (questions[2]["answer"] + 1) % 4
    wrong = admin.post(f"{base}/answers", json={"question": 2, "choice": wrong_choice}).json()
    assert not wrong["correct"] and wrong["correct_choice"] == questions[2]["answer"] and wrong["streak"] == 0
    assert wrong["elapsed_ms"] is None  # never served: no time measured, no bonus
    assert admin.post(f"{base}/answers", json={"question": 0, "choice": 0}).status_code == 409
    result = admin.post(f"{base}/finish", json={}).json()
    assert result["correct"] == 2 and result["new_high_score"] is True and result["practice"] is False
    assert {a["code"] for a in result["achievements"]} == {"first_quiz"}
    assert admin.post(f"{base}/finish", json={}).status_code == 409
    scores = admin.get("/api/v1/rewind/achievements").json()
    assert scores["high_scores"]["normal"] == result["score"]

    # A quiz made through the API works the same way.
    r = admin.post("/api/v1/rewind/quizzes", json={"period": str(YEAR), "difficulty": "normal", "count": 6})
    assert r.status_code == 201, r.text
    made = r.json()
    assert made["question_count"] >= 3 and made["next_question"] == 0 and made["practice"] is False


def test_time_bonus_formula() -> None:
    assert quizzes.time_bonus(0) == 0.5
    assert quizzes.time_bonus(5_000) == 0.25
    assert quizzes.time_bonus(10_000) == 0.0 and quizzes.time_bonus(60_000) == 0.0
    assert quizzes.time_bonus(12_000, clip_s=10) == pytest.approx(0.4)  # the clip's own length is free


# --- challenges ----------------------------------------------------------------------------------------------------


def _answer_all(api: ApiClient, quiz: dict[str, Any], answers: list[int], *, right: int) -> None:
    for index in range(quiz["question_count"]):
        api.get(f"/api/v1/rewind/quizzes/{quiz['id']}/questions/{index}")
        choice = answers[index] if index < right else (answers[index] + 1) % 4
        r = api.post(
            f"/api/v1/rewind/quizzes/{quiz['id']}/answers", json={"question": index, "choice": choice}
        )
        assert r.status_code == 200, r.text


def test_challenges_rank_only_the_first_attempt(
    history: dict[str, Any], client: TestClient, db: Session
) -> None:
    admin: ApiClient = history["admin"]
    r = admin.post(
        "/api/v1/rewind/challenges", json={"name": "Office quiz", "difficulty": "easy", "count": 5}
    )
    assert r.status_code == 201, r.text
    code = r.json()["code"]
    assert r.json()["attempt"] is None
    challenge = db.scalar(select(RewindChallenge).where(RewindChallenge.code == code))
    assert challenge is not None
    answers = [q["answer"] for q in challenge.questions]
    assert admin.post("/api/v1/users", json={"username": "friend", "password": "friend-password", "display_name": "Pat",
                                             "roles": ["user"]}).status_code == 201  # fmt: skip
    friend = login(TestClient(client.app), "friend", "friend-password")
    assert friend.get(f"/api/v1/rewind/challenges/{code}/leaderboard").status_code == 404  # take it first

    first = friend.post(f"/api/v1/rewind/challenges/{code}/quiz").json()
    assert first["practice"] is False
    assert (
        friend.post(f"/api/v1/rewind/challenges/{code}/quiz").json()["id"] == first["id"]
    )  # resumed, not new
    _answer_all(friend, first, answers, right=1)
    done = friend.post(f"/api/v1/rewind/quizzes/{first['id']}/finish", json={"leaderboard": True}).json()
    assert "challenger" in {a["code"] for a in done["achievements"]} and done["on_leaderboard"] is True
    ranked_score = done["score"]

    # A retake after seeing the answers: allowed, labelled practice, and it never reaches the leaderboard.
    retake = friend.post(f"/api/v1/rewind/challenges/{code}/quiz").json()
    assert retake["id"] != first["id"] and retake["practice"] is True
    _answer_all(friend, retake, answers, right=len(answers))
    practice = friend.post(f"/api/v1/rewind/quizzes/{retake['id']}/finish", json={"leaderboard": True}).json()
    assert practice["practice"] is True and practice["on_leaderboard"] is False
    assert practice["achievements"] == [] and practice["new_high_score"] is False
    assert practice["score"] > ranked_score
    assert friend.get("/api/v1/rewind/achievements").json()["high_scores"]["easy"] == ranked_score

    mine = admin.post(f"/api/v1/rewind/challenges/{code}/quiz").json()
    admin.post(f"/api/v1/rewind/quizzes/{mine['id']}/finish", json={"leaderboard": False})
    board = admin.get(f"/api/v1/rewind/challenges/{code}/leaderboard").json()["items"]
    # Only people who opted in, by display name, with score and right answers from the same (first) attempt.
    assert board == [
        {"rank": 1, "name": "Pat", "score": ranked_score, "correct": 1, "questions": len(answers)}
    ]
    attempt = friend.get(f"/api/v1/rewind/challenges/{code}").json()["attempt"]
    assert attempt["quiz_id"] == first["id"] and attempt["finished"] and attempt["practice_attempts"] == 1
    assert friend.get(f"/api/v1/rewind/quizzes/{mine['id']}").status_code == 404  # quizzes are private


def test_migration_keeps_only_first_attempts_ranked(history: dict[str, Any], db: Session) -> None:
    """Attempts made before practice existed: every attempt after a person's first becomes practice."""
    spec = importlib.util.spec_from_file_location(
        "m0041", Path(__file__).parents[2] / "migrations" / "versions" / "20261207_0041_rewind_integrity.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    user = the_user(db, history)
    challenge = RewindChallenge(
        code="old", name="Old", difficulty="easy", questions=[], created_by_id=user.id
    )
    db.add(challenge)
    db.flush()
    made = []
    for i in range(3):
        q = RewindQuiz(user_id=user.id, difficulty="easy", questions=[], challenge_id=challenge.id, score=10 * i,
                       finished_at=utcnow(), on_leaderboard=True, served_at={},
                       created_at=utcnow() - timedelta(minutes=10 - i))  # fmt: skip
        db.add(q)
        made.append(q)
    db.flush()
    db.execute(text(module.BACKFILL_SQL))
    db.commit()
    db.expire_all()
    rows = [(db.get(RewindQuiz, q.id).practice, db.get(RewindQuiz, q.id).on_leaderboard) for q in made]  # type: ignore[union-attr]
    assert rows == [(False, True), (True, False), (True, False)]


# --- archive and settings ------------------------------------------------------------------------------------------


def test_finalizing_stores_reports_and_notifies(history: dict[str, Any], db: Session) -> None:
    from sonara.services.rewind.report import finalize_due

    made = finalize_due(db, now=datetime(YEAR + 1, 1, 3, 12, tzinfo=UTC))
    db.commit()
    assert made >= 1
    stored = {r.period_key: r for r in db.scalars(select(RewindReport))}
    assert str(YEAR) in stored and f"{YEAR}-12" not in stored  # one play in December: no report
    assert stored[str(YEAR)].collections is not None  # the playlists are frozen with it
    notes = history["admin"].get("/api/v1/notifications").json()["items"]
    assert any(n["title"] == f"Your Rewind {YEAR} is ready" for n in notes)
    assert finalize_due(db, now=datetime(YEAR + 1, 1, 3, 12, tzinfo=UTC)) == 0  # already stored


def test_time_zone_preference(history: dict[str, Any]) -> None:
    admin: ApiClient = history["admin"]
    prefs = admin.get("/api/v1/me/preferences").json()
    assert prefs["timezone"] is None
    assert admin.put("/api/v1/me/preferences", json={**prefs, "timezone": "Mars/Olympus"}).status_code == 422
    assert (
        admin.put("/api/v1/me/preferences", json={**prefs, "timezone": "Asia/Tokyo"}).json()["timezone"]
        == "Asia/Tokyo"
    )
    without = {k: v for k, v in prefs.items() if k != "timezone"}
    assert (
        admin.put("/api/v1/me/preferences", json=without).json()["timezone"] == "Asia/Tokyo"
    )  # kept when not sent
    assert admin.get(f"/api/v1/rewind/{YEAR}-05").json()["period"]["tz"] == "Asia/Tokyo"
    assert admin.put("/api/v1/me/preferences", json={**prefs, "timezone": None}).json()["timezone"] is None
