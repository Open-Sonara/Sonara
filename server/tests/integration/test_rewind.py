"""Phase 13: Sonara Rewind — periods, story cards, personality, the archive, playlists, quizzes and challenges."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.models import LibraryScan, ListeningEvent, RewindQuiz, RewindReport, User
from sonara.services.library import scanner
from sonara.services.rewind import report
from tests.audio import make_mp3
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration

YEAR = 2025
SONGS = [  # title, artist, album, year, genre
    ("Night Drive", "Neon Coast", "Afterglow", "1986", "Electronic"),
    ("City Lights", "Neon Coast", "Afterglow", "1986", "Electronic"),
    ("Pulse", "Neon Coast", "Afterglow", "1986", "Electronic"),
    ("Morning Tea", "Willow", "Leaves", "2019", "Folk"),
    ("River Song", "Willow", "Leaves", "2019", "Folk"),
    ("Thunder", "Iron Field", "Storm", "1999", "Rock"),
    ("Old Road", "Iron Field", "Storm", "1999", "Rock"),
    ("Star Theme", "Orchestra Nine", "Space Score", "2010", "Soundtrack"),
]


@pytest.fixture
def history(client: TestClient, music_dir: Path, db: Session) -> dict[str, Any]:
    for i, (title, artist, album, year, genre) in enumerate(SONGS):
        make_mp3(music_dir / f"{i:02d}.mp3", title=title, artist=artist, album=album, year=year, genre=genre,
                 track=f"{i % 3 + 1}/3", seconds=60)  # fmt: skip
    admin = complete_setup(client)
    assert admin.post("/api/v1/library/roots", json={"name": "M", "path": str(music_dir)}).status_code == 201
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id) == "completed"
    tracks = {t["title"]: t["id"] for t in admin.get("/api/v1/tracks", params={"limit": 50}).json()["items"]}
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
    # 2024: mostly folk and rock, for comparisons (Neon Coast rises in 2025).
    for day in range(30):
        at = datetime(YEAR - 1, 4, 1, 9, tzinfo=UTC) + timedelta(days=day)
        events.append(("River Song" if day % 2 else "Old Road", at))
    events.append(("Night Drive", datetime(YEAR - 1, 9, 1, 9, tzinfo=UTC)))
    for i, (title, at) in enumerate(events):
        db.add(ListeningEvent(user_id=user.id, track_id=uuid.UUID(tracks[title]), client_event_id=f"rw-{i}",
                              started_at=at, ended_at=at + timedelta(seconds=60), played_ms=60_000,
                              duration_ms=60_000, counted=True, completed=True))  # fmt: skip
    db.commit()
    return {"admin": admin, "tracks": tracks, "user_id": user.id}


def card(data: dict[str, Any], kind: str) -> dict[str, Any] | None:
    return next((c for c in data["cards"] if c["type"] == kind), None)


def test_periods_parse_in_the_users_time_zone(history: dict[str, Any], db: Session) -> None:
    user = db.get(User, history["user_id"])
    assert user is not None
    tz = report.user_zone(user, "Europe/Berlin")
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
    for bad in ("2025-13", "1999", "2025-W60", "2025-03-01..2025-02-01", "yesterday"):
        with pytest.raises(ValidationFailed):
            report.parse(db, user, bad, tz, now=now)
    prev = report.previous("quarter", report.parse(db, user, "2025-Q1", tz, now=now)[1])
    assert prev is not None and prev.first_day.isoformat() == "2024-10-01"


def test_annual_rewind_cards_and_personality(history: dict[str, Any], db: Session) -> None:
    admin: ApiClient = history["admin"]
    data = admin.get(f"/api/v1/rewind/{YEAR}").json()
    assert data["available"] and data["kind"] == "year" and data["finalized"] and data["stored"]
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
    repeat = card(data, "repeat_day")
    assert (
        repeat is not None and repeat["track"]["title"] == "Night Drive" and repeat["date"] == f"{YEAR}-05-20"
    )
    assert card(data, "rising_artist")["artist"]["name"] == "Neon Coast"  # type: ignore[index]
    shift = card(data, "genre_shift")
    assert shift is not None and shift["gained"]["genre"] == "Electronic"
    assert card(data, "top_hour")["hour"] == 23  # type: ignore[index]
    personality = data["personality"]
    assert personality is not None and personality["code"] in (
        "night_owl",
        "electronic_dreamer",
        "repeat_button",
    )
    assert personality["reasons"] and "not a personality test" in personality["note"]

    # Finished periods are kept as they were; regenerating is explicit.
    stored = db.scalar(select(RewindReport).where(RewindReport.period_key == str(YEAR)))
    assert stored is not None
    stored.data = {**stored.data, "marker": "kept"}
    db.commit()
    assert admin.get(f"/api/v1/rewind/{YEAR}").json().get("marker") == "kept"
    assert "marker" not in admin.post(f"/api/v1/rewind/{YEAR}/regenerate").json()
    archive = admin.get("/api/v1/rewind/archive").json()["items"]
    assert archive[0]["period_key"] == str(YEAR) and archive[0]["top_track"]["title"] == "Night Drive"
    years = admin.get("/api/v1/rewind/periods").json()["years"]
    assert [y["year"] for y in years] == [YEAR, YEAR - 1]

    # Not enough listening: no Rewind, nothing invented.
    empty = admin.get(f"/api/v1/rewind/{YEAR}-02").json()
    assert empty["available"] is False and empty["cards"] == [] and empty["stored"] is False


def test_rewind_playlists(history: dict[str, Any]) -> None:
    admin: ApiClient = history["admin"]
    items = {c["key"]: c for c in admin.get(f"/api/v1/rewind/{YEAR}/playlists").json()["items"]}
    assert "top_100" in items and items["top_100"]["track_ids"][0] == history["tracks"]["Night Drive"]
    r = admin.post(f"/api/v1/rewind/{YEAR}/playlists/top_100", json={})
    assert r.status_code == 201, r.text
    playlist = admin.get(f"/api/v1/playlists/{r.json()['playlist_id']}").json()
    assert (
        playlist["name"].startswith("Your Top 100 Songs")
        and playlist["entry_count"] == items["top_100"]["track_count"]
    )
    assert admin.post(f"/api/v1/rewind/{YEAR}/playlists/nope", json={}).status_code == 404


def test_quiz_answers_are_checked_on_the_server(history: dict[str, Any], db: Session) -> None:
    admin: ApiClient = history["admin"]
    r = admin.post("/api/v1/rewind/quizzes", json={"period": str(YEAR), "difficulty": "normal", "count": 6})
    assert r.status_code == 201, r.text
    q = r.json()
    assert len(q["questions"]) >= 3
    assert all("answer" not in question and "explanation" not in question for question in q["questions"])
    stored = db.get(RewindQuiz, uuid.UUID(q["id"]))
    assert stored is not None
    for question in stored.questions:  # every question has exactly one right, distinct answer
        labels = [c["label"] for c in question["choices"]]
        assert len(labels) == len(set(labels)) == 4 and 0 <= question["answer"] < 4
    first = stored.questions[0]
    right = admin.post(f"/api/v1/rewind/quizzes/{q['id']}/answers",
                       json={"question": 0, "choice": first["answer"], "elapsed_ms": 1000}).json()  # fmt: skip
    assert right["correct"] and right["points"] > 150 and right["streak"] == 1
    wrong_choice = (stored.questions[1]["answer"] + 1) % 4
    wrong = admin.post(
        f"/api/v1/rewind/quizzes/{q['id']}/answers", json={"question": 1, "choice": wrong_choice}
    ).json()
    assert (
        not wrong["correct"]
        and wrong["correct_choice"] == stored.questions[1]["answer"]
        and wrong["streak"] == 0
    )
    assert (
        admin.post(f"/api/v1/rewind/quizzes/{q['id']}/answers", json={"question": 0, "choice": 0}).status_code
        == 409
    )
    result = admin.post(f"/api/v1/rewind/quizzes/{q['id']}/finish", json={}).json()
    assert result["correct"] == 1 and result["new_high_score"] is True
    assert {a["code"] for a in result["achievements"]} == {"first_quiz"}
    assert admin.post(f"/api/v1/rewind/quizzes/{q['id']}/finish", json={}).status_code == 409
    scores = admin.get("/api/v1/rewind/achievements").json()
    assert scores["high_scores"]["normal"] == result["score"]


def test_challenges_and_opt_in_leaderboards(history: dict[str, Any], client: TestClient) -> None:
    admin: ApiClient = history["admin"]
    r = admin.post(
        "/api/v1/rewind/challenges", json={"name": "Office quiz", "difficulty": "easy", "count": 5}
    )
    assert r.status_code == 201, r.text
    code = r.json()["code"]
    assert admin.post("/api/v1/users", json={"username": "friend", "password": "friend-password", "display_name": "Pat",
                                             "roles": ["user"]}).status_code == 201  # fmt: skip
    friend = login(TestClient(client.app), "friend", "friend-password")
    assert friend.get(f"/api/v1/rewind/challenges/{code}/leaderboard").status_code == 404  # take it first
    taken = friend.post(f"/api/v1/rewind/challenges/{code}/quiz").json()
    friend.post(f"/api/v1/rewind/quizzes/{taken['id']}/answers", json={"question": 0, "choice": 0})
    done = friend.post(f"/api/v1/rewind/quizzes/{taken['id']}/finish", json={"leaderboard": True}).json()
    assert "challenger" in {a["code"] for a in done["achievements"]}
    mine = admin.post(f"/api/v1/rewind/challenges/{code}/quiz").json()
    admin.post(f"/api/v1/rewind/quizzes/{mine['id']}/finish", json={"leaderboard": False})
    board = admin.get(f"/api/v1/rewind/challenges/{code}/leaderboard").json()["items"]
    assert [row["name"] for row in board] == ["Pat"]  # only people who opted in, by display name
    assert friend.get(f"/api/v1/rewind/quizzes/{mine['id']}").status_code == 404  # quizzes are private


def test_finalizing_stores_reports_and_notifies(history: dict[str, Any], db: Session) -> None:
    from sonara.services.rewind.report import finalize_due

    made = finalize_due(db, now=datetime(YEAR + 1, 1, 3, 12, tzinfo=UTC))
    db.commit()
    assert made >= 1
    stored = {r.period_key for r in db.scalars(select(RewindReport))}
    assert str(YEAR) in stored and f"{YEAR}-12" not in stored  # one play in December: no report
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
