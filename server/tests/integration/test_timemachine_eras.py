"""Sonara Time Machine listening eras (Phase 41, BE): detection over synthetic histories (two years of rock then two
of synthwave make two eras; a year without listening ends one), titles and signals from measured features,
re-analysis keeping what the person changed, the ``era_detected`` event rules (not on a first analysis or after an
import), the ``eras`` job and follow-up after a rebuild, the routes (create, rename, accept, hide, re-date, split,
merge, delete; another person's era is 404), ``era:<id>`` periods, the periods extra, timeline markers, the
overview block, the share snapshot and the timing of an analysis over a multi-year history."""

from __future__ import annotations

import time
import uuid
from datetime import date
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import TimeMachineEra, User
from sonara.services.timemachine import eras, events, history, jobs, shares
from tests.helpers import ApiClient, complete_setup, login
from tests.timemachine_eras_helpers import add_plays, library, make_genre, monthly, months, seed_two_eras, tag
from tests.timemachine_helpers import (
    PASSWORD,
    make_album,
    make_artist,
    make_track,
    make_user,
    rebuild_now,
    run_jobs_inline,
    seed_events,
    set_prefs,
)

pytestmark = pytest.mark.integration

API = "/api/v1"
TM = f"{API}/timemachine"


@pytest.fixture
def emitted(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[Any]]:
    """Hook events and realtime messages the eras module sends."""
    found: dict[str, list[Any]] = {"hooks": [], "realtime": []}
    real_emit, real_publish = events.emit, events.publish

    def emit(db: Session, user_id: uuid.UUID, name: str, payload: dict[str, Any]) -> None:
        found["hooks"].append((user_id, name, payload))
        real_emit(db, user_id, name, payload)

    def publish(db: Session, user_id: uuid.UUID | None, event_type: str, payload: dict[str, Any]) -> None:
        found["realtime"].append((user_id, event_type, payload))
        real_publish(db, user_id, event_type, payload)

    monkeypatch.setattr(events, "emit", emit)
    monkeypatch.setattr(events, "publish", publish)
    return found


def spans(db: Session, user: User) -> list[tuple[str, date, date, str, str]]:
    return [(e.title, e.start_day, e.end_day, e.status, e.origin) for e in eras.list_eras(db, user)]


# --- detection --------------------------------------------------------------------------------------------------------


def test_two_years_of_rock_then_two_of_synthwave_make_two_eras(
    db: Session, emitted: dict[str, list[Any]]
) -> None:
    lib = library(db)
    user = make_user(db, "ana", tz="UTC")
    seed_two_eras(db, user, lib)
    rebuild_now(db, user)
    result = eras.run_analysis(db, user)
    db.commit()
    assert (result["windows_total"], result["qualifying"], result["new"], result["eras"]) == (16, 16, 2, 2)
    assert spans(db, user) == [
        ("Rock era", date(2022, 1, 1), date(2023, 12, 31), "proposed", "detected"),
        ("Synthwave era", date(2024, 1, 1), date(2025, 12, 16), "proposed", "detected"),
    ]
    rock, synth = eras.list_eras(db, user)
    sig = rock.signals
    assert sig["title_basis"]["signal"] == "genres" and sig["title_basis"]["label"] == "Rock"
    assert sig["plays"] == 24 * 12 and sig["windows"] == 8 and sig["change"] is None
    assert sig["top_artists"]["items"][0]["label"] == "Stone Road"
    assert (
        sig["release_decades"]["items"][0]["key"] == "1970s" and sig["release_decades"]["basis"] == "measured"
    )
    assert sig["moods"]["basis"] == "estimated" and sig["estimated"] == ["audio_features", "moods"]
    assert sig["discovery_rate"] == pytest.approx(6 / (24 * 12), abs=1e-4)
    assert any(s["text"] == "Top genre: Rock (100%)" for s in sig["summary"])
    assert synth.signals["change"]["score"] >= 0.35
    assert {s["signal"] for s in synth.signals["change"]["signals"]} >= {"genres", "top_artists"}
    assert synth.signals["release_decades"]["items"][0]["key"] == "2010s"
    analysis = eras.latest_analysis(db, user)
    assert analysis is not None and analysis.data_version == history.scope(db, user).data_version
    assert (
        len(analysis.result["windows"]) == 16
        and [s["era"] for s in analysis.result["segments"]] == ["new"] * 2
    )
    assert analysis.result["windows"][0]["top"]["genres"]["label"] == "Rock"
    assert rock.analysis_id == synth.analysis_id == analysis.id
    # a first analysis sends no hook event (no floods); the owner's realtime message always
    assert emitted["hooks"] == []
    assert [(u, p["era_ids"]) for u, t, p in emitted["realtime"] if t == "timemachine.era.detected"] == [
        (user.id, [rock.id, synth.id])]  # fmt: skip


def test_a_year_without_listening_ends_an_era(db: Session) -> None:
    lib = library(db)
    user = make_user(db, "ben", tz="UTC")
    seed_events(db, user, monthly(lib["rock"], months((2022, 1), (2022, 12)), 12)
                + monthly(lib["rock"], months((2024, 1), (2024, 12)), 12))  # fmt: skip
    rebuild_now(db, user)
    result = eras.run_analysis(db, user)
    assert [(t, a, b) for t, a, b, _, _ in spans(db, user)] == [
        ("Rock era (2022)", date(2022, 1, 1), date(2022, 12, 31)),  # its last window ends with the year
        ("Rock era (2024)", date(2024, 1, 1), date(2024, 12, 12)),
    ]
    gap = [w for w in eras.latest_analysis(db, user).result["windows"] if w["start"].startswith("2023")]  # type: ignore[union-attr]
    assert (
        len(gap) == 4 and not any(w["qualifies"] for w in gap) and {w["reason"] for w in gap} == {"few_plays"}
    )
    assert result["qualifying"] == 8


def test_windows_with_few_plays_or_a_partial_history_dont_make_eras(db: Session) -> None:
    lib = library(db)
    user = make_user(db, "cleo", tz="UTC")
    seed_events(db, user, monthly(lib["rock"], months((2022, 1), (2022, 12)), 5))  # 15 plays a quarter
    rebuild_now(db, user)
    result = eras.run_analysis(db, user)
    assert result["eras"] == 0 and result["qualifying"] == 0 and spans(db, user) == []
    nobody = make_user(db, "dan", tz="UTC")
    empty = eras.run_analysis(db, nobody)
    assert (empty["windows_total"], empty["eras"], empty["first_day"]) == (0, 0, None)


def test_reanalysis_keeps_what_the_person_changed(db: Session, emitted: dict[str, list[Any]]) -> None:
    lib = library(db)
    user = make_user(db, "eve", tz="UTC")
    seed_two_eras(db, user, lib)
    rebuild_now(db, user)
    eras.run_analysis(db, user)
    rock, synth = eras.list_eras(db, user)
    eras.update(db, user, rock.id, {"title": "My rock years", "status": "accepted"})
    db.commit()
    again = eras.run_analysis(db, user)
    db.commit()
    assert (again["new"], again["updated"], again["kept"], again["removed"]) == (0, 1, 1, 0)
    assert [(e.id, e.title, e.status, e.user_edited) for e in eras.list_eras(db, user)] == [
        (rock.id, "My rock years", "accepted", True), (synth.id, "Synthwave era", "proposed", False)]  # fmt: skip
    assert emitted["hooks"] == []  # nothing new
    # a deleted proposal comes back as a new era and the analysis sends one event with its id
    eras.delete(db, user, synth.id)
    db.commit()
    third = eras.run_analysis(db, user)
    db.commit()
    back = eras.list_eras(db, user)[1]
    assert third["new"] == 1 and back.id != synth.id and back.title == "Synthwave era"
    assert [(n, p) for _, n, p in emitted["hooks"]] == [
        ("timemachine.era_detected", {"analysis_id": eras.latest_analysis(db, user).id,  # type: ignore[union-attr]
                                      "era_ids": [back.id], "count": 1})]  # fmt: skip
    # a hidden era is never proposed again; after an import, new eras arrive quietly
    eras.update(db, user, back.id, {"status": "hidden"})
    eras.update(db, user, rock.id, {"start_day": date(2022, 1, 1), "end_day": date(2022, 12, 31)})
    db.commit()
    assert eras.get_era(db, user, rock.id).signals["plays"] == 12 * 12
    fourth = eras.run_analysis(db, user, origin="import")
    db.commit()
    assert fourth["new"] == 0 and fourth["kept"] == 2 and len(emitted["hooks"]) == 1
    assert [e.status for e in eras.list_eras(db, user, statuses=("hidden",))] == ["hidden"]


def test_the_eras_job_waits_for_the_first_count_and_follows_rebuilds(
    db: Session, dispatched: list[tuple[str, dict[str, Any]]]
) -> None:
    lib = library(db)
    user = make_user(db, "finn", tz="UTC")
    seed_two_eras(db, user, lib)
    job = eras.analyze(db, user, actor_id=user.id)  # the first scope queues the first rollup build too
    db.commit()
    assert eras.analyze(db, user).id == job.id  # one at a time
    run_jobs_inline(dispatched)
    db.expire_all()
    assert job.status == "completed" and job.result["eras"] == 2
    assert len(eras.list_eras(db, user)) == 2
    # new plays: the rebuild queues a new analysis (automation on, the history changed since)
    add_plays(db, user, monthly(lib["synth"], [(2026, 1), (2026, 2)], 16))
    rebuild_now(db, user)
    follow = jobs.active(db, eras.job_key(user.id))
    assert follow is not None and follow.origin == "system" and follow.params["reason"] == "history_changed"
    run_jobs_inline(dispatched)
    db.expire_all()
    assert eras.list_eras(db, user)[1].end_day == date(2026, 2, 16)
    # automation off: no follow-up
    set_prefs(db, user, automated=False)
    add_plays(db, user, monthly(lib["synth"], [(2026, 3)], 16))
    rebuild_now(db, user)
    assert jobs.active(db, eras.job_key(user.id)) is None


# --- routes -----------------------------------------------------------------------------------------------------------


@pytest.fixture
def people(client: TestClient, db: Session) -> dict[str, Any]:
    admin = complete_setup(client)
    owner = db.scalar(select(User).where(User.username == "admin"))
    assert owner is not None
    assert admin.put(f"{API}/me/preferences", json={"timezone": "UTC"}).status_code == 200
    lib = library(db)
    seed_two_eras(db, owner, lib)
    rebuild_now(db, owner)
    make_user(db, "other", tz="UTC")
    other = login(TestClient(client.app, base_url="http://testserver"), "other", PASSWORD)
    return {"admin": admin, "owner": owner, "other": other, "lib": lib}


def test_era_routes(
    people: dict[str, Any], db: Session, dispatched: list[tuple[str, dict[str, Any]]]
) -> None:
    admin: ApiClient = people["admin"]
    other: ApiClient = people["other"]
    assert admin.get(f"{TM}/eras/analysis").status_code == 404
    started = admin.post(f"{TM}/eras/analyze")
    assert started.status_code == 202, started.text
    job_id = started.json()["job"]["id"]
    assert started.json()["job"]["kind"] == "eras"
    run_jobs_inline(dispatched)
    assert admin.get(f"{TM}/jobs/{job_id}").json()["status"] == "completed"
    listed = admin.get(f"{TM}/eras").json()
    assert [e["title"] for e in listed["items"]] == ["Rock era", "Synthwave era"]
    assert listed["counts"] == {"proposed": 2, "accepted": 0, "hidden": 0} and listed["window"] == "quarter"
    assert listed["analysis"]["stale"] is False and listed["job"] is None
    full = admin.get(f"{TM}/eras/analysis").json()
    assert len(full["windows"]) == 16 and full["eras"] == 2
    rock_id, synth_id = (e["id"] for e in listed["items"])

    one = admin.get(f"{TM}/eras/{rock_id}").json()
    assert one["period"]["spec"] == f"era:{rock_id}" and one["period"]["label"] == "Rock era"
    assert one["statistics"]["totals"]["plays"] == 24 * 12
    assert {r["track"]["title"] for r in one["statistics"]["top"]["recordings"]} == {
        f"Rock {i}" for i in range(6)
    }

    # another person sees nothing and can change nothing
    assert other.get(f"{TM}/eras").json()["items"] == []
    for method, path, body in (("get", f"/eras/{rock_id}", None), ("patch", f"/eras/{rock_id}", {"title": "x"}),
                               ("delete", f"/eras/{rock_id}", None),
                               ("post", f"/eras/{rock_id}/split", {"day": "2023-01-01"}),
                               ("post", "/eras/merge", {"ids": [rock_id, synth_id]})):  # fmt: skip
        r = getattr(other, method)(f"{TM}{path}", **({"json": body} if body is not None else {}))
        assert r.status_code == 404, (method, path, r.text)
    assert other.get(f"{TM}/periods/resolve", params={"period": f"era:{rock_id}"}).status_code == 404

    # accept and rename; statuses people set are accepted and hidden only
    r = admin.patch(f"{TM}/eras/{rock_id}", json={"title": "My rock years", "status": "accepted",
                                                  "description": "Road trips"})  # fmt: skip
    assert r.status_code == 200, r.text
    assert (r.json()["title"], r.json()["status"], r.json()["user_edited"]) == (
        "My rock years",
        "accepted",
        True,
    )
    assert admin.patch(f"{TM}/eras/{rock_id}", json={"status": "proposed"}).status_code == 422
    assert admin.patch(f"{TM}/eras/{rock_id}", json={"start_day": "2024-01-01"}).status_code == 422
    assert admin.patch(f"{TM}/eras/{rock_id}", json={"end_day": "2999-01-01"}).status_code == 422
    assert admin.patch(f"{TM}/eras/{rock_id}", json={"description": None}).json()["description"] is None
    assert admin.patch(f"{TM}/eras/{rock_id}", json={"owner": "x"}).status_code == 422

    # a manual era is accepted at once, with signals measured over its days
    made = admin.post(
        f"{TM}/eras", json={"title": "Summer 2024", "start_day": "2024-06-01", "end_day": "2024-08-31"}
    )
    assert made.status_code == 201, made.text
    made_body = made.json()
    assert (made_body["origin"], made_body["status"], made_body["signals"]["plays"]) == (
        "user",
        "accepted",
        42,
    )
    assert admin.post(f"{TM}/eras", json={"title": "Too early", "start_day": "1960-01-01",
                                          "end_day": "1961-01-01"}).status_code == 422  # fmt: skip
    assert admin.post(f"{TM}/eras", json={"title": " ", "start_day": "2024-06-01",
                                          "end_day": "2024-08-31"}).status_code == 422  # fmt: skip

    # split, then merge back
    parts = admin.post(
        f"{TM}/eras/{synth_id}/split", json={"day": "2025-01-01", "title_after": "Synthwave, later"}
    )
    assert parts.status_code == 200, parts.text
    before, after = parts.json()["items"]
    assert before["id"] == synth_id and (before["end_day"], after["start_day"]) == (
        "2024-12-31",
        "2025-01-01",
    )
    assert (before["title"], after["title"], after["status"]) == (
        "Synthwave era",
        "Synthwave, later",
        "accepted",
    )
    assert admin.post(f"{TM}/eras/{synth_id}/split", json={"day": "2024-01-01"}).status_code == 422
    merged = admin.post(f"{TM}/eras/merge", json={"ids": [after["id"], synth_id], "title": "Synthwave years"})
    assert merged.status_code == 200, merged.text
    assert (merged.json()["id"], merged.json()["start_day"], merged.json()["end_day"]) == (
        synth_id, "2024-01-01", "2025-12-16")  # fmt: skip
    assert admin.get(f"{TM}/eras/{after['id']}").status_code == 404
    assert admin.post(f"{TM}/eras/merge", json={"ids": [synth_id]}).status_code == 422

    # elsewhere: periods, the periods extra, statistics, the timeline and the overview
    resolved = admin.get(f"{TM}/periods/resolve", params={"period": f"era:{rock_id}"}).json()["items"][0]
    assert (resolved["label"], resolved["start_day"], resolved["end_day"]) == ("My rock years", "2022-01-01",
                                                                                "2023-12-31")  # fmt: skip
    extra = admin.get(f"{TM}/periods").json()["extra"]["eras"]
    assert [(e["spec"], e["label"]) for e in extra] == [
        (f"era:{rock_id}", "My rock years"), (f"era:{synth_id}", "Synthwave years"),
        (f"era:{made_body['id']}", "Summer 2024")]  # fmt: skip
    stats = admin.get(f"{TM}/periods/statistics", params={"period": f"era:{made_body['id']}"})
    assert stats.status_code == 200 and stats.json()["totals"]["plays"] == 42
    timeline = admin.get(
        f"{TM}/timeline", params={"zoom": "year", "start": "2024-01-01", "end": "2024-12-31"}
    )
    marks = [m for m in timeline.json()["markers"] if m["kind"] == "era"]
    assert {(m["label"], m["day"], m["end_day"]) for m in marks} == {
        ("Synthwave years", "2024-01-01", "2025-12-16"), ("Summer 2024", "2024-06-01", "2024-08-31")}  # fmt: skip
    blocks = {b["name"]: b["data"] for b in admin.get(f"{TM}/overview").json()["blocks"]}
    highlights = blocks["era_highlights"]
    assert highlights["count"] == 3 and highlights["proposed"] == 0 and highlights["current"] is None
    assert highlights["latest"]["title"] == "Synthwave years" and highlights["analysis"]["eras"] == 2

    # hidden eras leave the lists; deleting answers 204
    assert admin.patch(f"{TM}/eras/{made_body['id']}", json={"status": "hidden"}).status_code == 200
    assert [e["title"] for e in admin.get(f"{TM}/eras").json()["items"]] == [
        "My rock years",
        "Synthwave years",
    ]
    hidden = admin.get(f"{TM}/eras", params={"status": "hidden"}).json()["items"]
    assert [e["title"] for e in hidden] == ["Summer 2024"]
    assert admin.delete(f"{TM}/eras/{made_body['id']}").status_code == 204
    assert admin.get(f"{TM}/eras/{made_body['id']}").status_code == 404


def test_an_era_share_snapshot_is_redacted(db: Session) -> None:
    lib = library(db)
    user = make_user(db, "gail", tz="UTC")
    seed_two_eras(db, user, lib)
    rebuild_now(db, user)
    eras.run_analysis(db, user)
    rock = eras.list_eras(db, user)[0]
    eras.update(db, user, rock.id, {"description": "Private note"})
    db.commit()
    build = shares.subject("era")
    assert build is not None
    redacted = build(db, user, rock.id, dict.fromkeys(shares.REDACTIONS, True))
    assert (redacted["kind"], redacted["title"], redacted["start"], redacted["end"], redacted["precision"]) == (
        "era", "Rock era", "2022-01", "2023-12", "month")  # fmt: skip
    assert redacted["description"] is None and redacted["listened_ms"] is None and redacted["plays"] == 288
    assert redacted["top_artists"][0]["label"] == "Stone Road" and len(redacted["recordings"]) == 6
    assert {r["track_id"] for r in redacted["recordings"]} == {str(t.id) for t in lib["rock"]}
    shown = build(db, user, rock.id, dict.fromkeys(shares.REDACTIONS, False))
    assert (shown["start"], shown["description"]) == ("2022-01-01", "Private note") and shown[
        "listened_ms"
    ] > 0
    stranger = make_user(db, "hal", tz="UTC")
    from sonara.core.errors import NotFound

    with pytest.raises(NotFound):
        build(db, stranger, rock.id, {})


# --- timing -----------------------------------------------------------------------------------------------------------


def test_era_analysis_of_ten_years_takes_seconds(db: Session) -> None:
    """Ten years of listening (about 24,000 plays over 120 recordings, eras changing every two years) analysed from the
    rollups in quarters: well under the job's budget (the bound is loose for slow CI machines)."""
    styles = []
    for n in range(5):
        artist = make_artist(db, f"Artist {n}")
        album = make_album(db, f"Album {n}", artist)
        album.release_year = 1970 + 10 * n
        tracks = [make_track(db, f"Song {n}-{i}", artist=artist, album=album) for i in range(24)]
        tag(db, tracks, make_genre(db, f"Style {n}"))
        styles.append(tracks)
    user = make_user(db, "ivy", tz="UTC")
    plays = []
    for year in range(2015, 2025):
        plays += monthly(styles[(year - 2015) // 2], months((year, 1), (year, 12)), 28) * 7
    seed_events(db, user, plays)
    rebuild_now(db, user)
    started = time.perf_counter()
    result = eras.run_analysis(db, user)
    elapsed = time.perf_counter() - started
    assert result["windows_total"] == 40 and result["eras"] == 5
    assert [e.title for e in eras.list_eras(db, user)] == [f"Style {n} era" for n in range(5)]
    assert elapsed < 20, f"era analysis took {elapsed:.1f} s"


def test_the_era_period_of_a_deleted_era_is_not_found(people: dict[str, Any], db: Session) -> None:
    admin: ApiClient = people["admin"]
    made = admin.post(
        f"{TM}/eras", json={"title": "Short", "start_day": "2024-02-01", "end_day": "2024-02-29"}
    )
    era_id = made.json()["id"]
    assert admin.post(f"{TM}/compare", json={"periods": [f"era:{era_id}", "year:2022"],
                                             "dimensions": ["genres"]}).status_code == 200  # fmt: skip
    assert admin.delete(f"{TM}/eras/{era_id}").status_code == 204
    assert admin.get(f"{TM}/periods/resolve", params={"period": f"era:{era_id}"}).status_code == 404
    assert db.get(TimeMachineEra, uuid.UUID(era_id)) is None
