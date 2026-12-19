"""The routes for statistics, influence, history, Blend Rewind and challenges: who may use them, what an archived Blend and a
viewer get, and that nothing a person hides reaches anybody's answer (§57.27, §57.40)."""

from __future__ import annotations

import shutil
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.models import (
    AudioFile,
    BlendChallenge,
    BlendInfluence,
    BlendJob,
    BlendRecap,
    BlendSnapshot,
    LibraryRoot,
    ListeningEvent,
    User,
    UserTrackStatistics,
)
from sonara.services.blend import evolution, influence, period
from tests import blend_experience_helpers as x
from tests import blend_helpers as h
from tests.audio import make_mp3
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration

BLENDS = "/api/v1/blends"


@pytest.fixture
def group(client: TestClient, app: Any, db: Session) -> dict[str, Any]:
    """Ana (owner), Ben, Cleo (anonymous), Dan and Eve; Kid listens with a restricted library, Vera as a viewer. Four tracks
    for 90 days, everyone played them last month."""
    complete_setup(client)
    people = {n: h.make_user(db, n) for n in ("ana", "ben", "cleo", "dan", "eve", "vera")}
    people["kid"] = x.restricted(db, "kid")
    blend = x.make_blend(
        db, people["ana"], *(people[n] for n in ("ben", "cleo", "dan", "eve", "kid")), age=100
    )
    h.join(db, blend, people["vera"], role="viewer", joined_at=x.days_ago(99))
    h.share(db, blend, people["cleo"], anonymous=True)
    members = {n: h.member(db, blend, u) for n, u in people.items()}
    tracks = [
        h.song(db, f"Song {n}", artist=f"Singer {n}", genres=["Rock"], explicit=n == 0) for n in range(4)
    ]
    owners = ("ana", "ben", "cleo", "dan")
    h.snapshot(db, blend, [h.entry(s, members=[members[o]]) for s, o in zip(tracks, owners, strict=True)],
               at=x.days_ago(90))  # fmt: skip
    month = period.month_key((x.days_ago(0).replace(day=1) - timedelta(days=1)).date())
    there = datetime.fromisoformat(f"{month}-12T12:00:00+00:00")
    for name in ("ana", "ben", "cleo", "dan", "eve"):
        for n, track in enumerate(tracks):
            x.play(db, people[name], track, there + timedelta(hours=n), n + 1, blend=blend)
    apis = {n: login(TestClient(app), n, h.PASSWORD) for n in people}
    return {"blend": blend, "url": f"{BLENDS}/{blend.id}", "people": people, "members": members, "tracks": tracks,
            "month": month, **apis}  # fmt: skip


def _ok(response: Any, status: int = 200) -> Any:
    assert response.status_code == status, response.text
    return response.json() if status != 204 else None


def _run(db: Session, job: dict[str, Any]) -> BlendJob:
    row = db.get(BlendJob, uuid.UUID(job["id"]))
    assert row is not None
    return x.finish(db, row)


def _recap(g: dict[str, Any], db: Session, viewer: str) -> dict[str, Any]:
    url = f"{g['url']}/recaps/month/{g['month']}"
    response = g[viewer].get(url)
    if response.status_code == 202:
        assert _run(db, response.json()["job"]).status == "completed"
        response = g[viewer].get(url)
    found: dict[str, Any] = _ok(response)["recap"]
    return found


def _everything(g: dict[str, Any], db: Session, viewer: str) -> str:
    """Every answer of this area one person gets, as one text."""
    api: ApiClient = g[viewer]
    out = [str(_recap(g, db, viewer))]
    for path in ("statistics", "influence", "history", "recaps", "challenges", f"history/at?day={x.days_ago(50).date()}"):  # fmt: skip
        out.append(api.get(f"{g['url']}/{path}").text)
    return "\n".join(out)


def test_everybody_gets_their_own_view(group: dict[str, Any], db: Session) -> None:
    g = group
    job, _ = influence.start(db, g["blend"])
    assert x.finish(db, job).status == "completed"
    assert db.scalars(select(BlendInfluence)).first() is not None
    hers = _everything(g, db, "ana")
    assert "Ben" in hers and "Song 0" in hers
    for viewer in ("ana", "ben", "dan", "vera"):
        seen = _everything(g, db, viewer)
        assert "Cleo" not in seen and str(g["members"]["cleo"].id) not in seen, viewer
        assert str(g["people"]["cleo"].id) not in seen
    kids = _everything(g, db, "kid")
    assert "Song 0" not in kids and "Singer 0" not in kids and "Song 1" in kids
    cleo = _ok(g["cleo"].get(f"{g['url']}/statistics"))
    assert [r["plays"] for r in cleo["people"] if r["person"]["you"]] == [10]


def test_statistics(group: dict[str, Any]) -> None:
    g = group
    out = _ok(g["ana"].get(f"{g['url']}/statistics", params={"limit": 2}))
    assert out["totals"]["plays"] == 50 and len(out["most_played"]["items"]) == 2
    assert out["counted"] == {"participants": 6, "of": 6}
    assert _ok(g["ana"].get(f"{g['url']}/statistics", params={"period": g["month"]}))["totals"]["plays"] == 50
    assert g["ana"].get(f"{g['url']}/statistics", params={"period": "2001"}).status_code == 404
    assert g["ana"].get(f"{g['url']}/statistics", params={"period": "x"}).status_code == 422


def test_influence_pages(group: dict[str, Any], db: Session) -> None:
    g = group
    job, _ = influence.start(db, g["blend"])
    x.finish(db, job)
    both = _ok(g["ana"].get(f"{g['url']}/influence", params={"limit": 3}))
    assert len(both["confirmed"]["items"]) == 3 and both["inferred"]["items"] == []
    # only Cleo isn't named, so "through a participant" would be them: everybody but the viewer is one sum
    assert [r["person"]["name"] for r in both["contributions"]["people"]] == ["You"]
    assert both["contributions"]["others"]["participants"] == 2
    seen = [r["id"] for r in both["confirmed"]["items"]]
    cursor = both["confirmed"]["next_cursor"]
    while cursor:
        page = _ok(g["ana"].get(f"{g['url']}/influence", params={"certainty": "confirmed", "cursor": cursor, "limit": 3}))  # fmt: skip
        seen += [r["id"] for r in page["items"]]
        cursor = page["next_cursor"]
    assert len(seen) == len(set(seen)) == 9
    assert len(db.scalars(select(BlendInfluence)).all()) == 12  # Cleo's three are only for Cleo
    bad = g["ana"].get(f"{g['url']}/influence", params={"certainty": "confirmed", "cursor": "nope"})
    assert bad.status_code == 400
    assert g["ana"].get(f"{g['url']}/influence", params={"certainty": "guessed"}).status_code == 422


def test_history_and_a_day(group: dict[str, Any]) -> None:
    g = group
    out = _ok(g["vera"].get(f"{g['url']}/history"))
    assert out["note"] == evolution.NOTE and {f["id"] for f in out["reconstruct"]["focuses"]} == {
        "shared", "enjoyed", "together", "forgotten"
    }  # fmt: skip
    day = _ok(g["ana"].get(f"{g['url']}/history/at", params={"day": x.days_ago(50).date().isoformat()}))
    assert day["basis"] == "snapshot" and len(day["items"]) == 4
    assert g["ana"].get(f"{g['url']}/history/at").status_code == 422
    assert g["ana"].get(f"{g['url']}/history/at", params={"day": "2001-01-01"}).status_code == 404


def test_a_recap_is_made_once_and_then_read(group: dict[str, Any], db: Session) -> None:
    g = group
    url = f"{g['url']}/recaps/month/{g['month']}"
    first = _ok(g["ana"].get(url), 202)
    assert first["recap"] is None and first["job"]["kind"] == "recap" and first["job"]["yours"]
    second = _ok(g["ben"].get(url), 202)
    assert second["job"]["id"] == first["job"]["id"] and not second["job"]["yours"]
    _run(db, first["job"])
    out = _ok(g["ben"].get(url))
    assert out["job"] is None and out["recap"]["finalized"] and out["recap"]["totals"]["plays"] == 50
    listed = _ok(g["ben"].get(f"{g['url']}/recaps"))["items"]
    assert next(r for r in listed if r["period_key"] == g["month"])["plays"] == 50
    for path in ("month/2001-01", "year/2001", "month/all", "lifetime/2027"):
        assert g["ana"].get(f"{g['url']}/recaps/{path}").status_code == 404, path
    assert g["ana"].get(f"{g['url']}/recaps/week/2027-01").status_code == 422


def test_a_reconstruction(group: dict[str, Any], db: Session) -> None:
    g = group
    for name in ("ana", "ben"):
        h.rebuild_now(db, g["people"][name])
    url = f"{g['url']}/history/reconstruct"
    body = {"period": f"month:{g['month']}", "focus": "together"}
    accepted = _ok(g["ana"].post(url, json=body), 202)
    assert _run(db, accepted["job"]).status == "completed"
    made = db.scalars(select(BlendSnapshot).where(BlendSnapshot.kind == "reconstructed")).one()
    assert made.counts["tracks"] == 4
    refused = g["vera"].post(url, json=body)  # viewers listen along: they don't take part
    assert refused.status_code == 403
    said = refused.json()["error"]
    assert said["details"] == {"need": "take_part", "role": "viewer"}
    assert said["message"] == "Viewers listen along. Ask the owner to make you a participant."
    may = {name: _ok(g[name].get(g["url"]))["access"]["take_part"] for name in ("ana", "vera")}
    assert may == {"ana": True, "vera": False}
    for wrong in ({"period": "chapter:x"}, {"period": "year:2090"}, {"period": "created", "limit": 1}, {}, {**body, "x": 1}):  # fmt: skip
        assert g["ana"].post(url, json=wrong).status_code == 422, wrong


def test_a_quiz_from_start_to_end(group: dict[str, Any], db: Session) -> None:
    g = group
    url = f"{g['url']}/challenges"
    for name, n, value in (
        ("ben", 1, "like"),
        ("ben", 2, "dislike"),
        ("dan", 3, "love"),
        ("dan", 1, "dislike"),
    ):
        x.vote(db, g["members"][name], g["tracks"][n], value)
    assert g["vera"].post(url, json={"kind": "predict_like"}).status_code == 403
    assert g["ana"].post(url, json={"kind": "who_added"}).status_code == 422
    made = _ok(g["ana"].post(url, json={"kind": "predict_like", "count": 4}), 201)
    assert (
        made["questions"] == 4 and made["mine"] is None and made["can_manage"] and made["created_by"]["you"]
    )
    one = f"{url}/{made['id']}"
    assert g["eve"].get(f"{one}/questions/0").status_code == 409
    started = _ok(g["eve"].post(f"{one}/start"))
    assert _ok(g["eve"].post(f"{one}/start"))["mine"] == started["mine"]  # twice is once
    n = started["mine"]["next_question"]
    while n is not None:
        question = _ok(g["eve"].get(f"{one}/questions/{n}"))
        assert question["result"] is None and len(question["choices"]) == 2
        result = _ok(g["eve"].post(f"{one}/answers", json={"question": n, "choice": 0}))
        assert result["explanation"]
        n = result["next_question"]
    assert result["finished"]
    assert g["eve"].post(f"{one}/answers", json={"question": 0, "choice": 0}).status_code == 409
    seen = _ok(g["ben"].get(one))
    assert [r["person"]["name"] for r in seen["results"]] == ["Eve"] and seen["results"][0]["answered"] == 4
    assert not seen["can_manage"]
    assert g["ben"].delete(one).status_code == 403 and g["ben"].post(f"{one}/close").status_code == 403
    assert _ok(g["ana"].post(f"{one}/close"))["status"] == "closed"
    assert g["dan"].post(f"{one}/start").status_code == 409
    listed = _ok(g["dan"].get(url, params={"status": "closed"}))
    assert [c["id"] for c in listed["items"]] == [made["id"]] and len(listed["kinds"]) == 9
    assert _ok(g["dan"].get(url, params={"status": "open"}))["items"] == []
    _ok(g["ana"].delete(one), 204)
    assert g["ana"].get(one).status_code == 404


def test_a_challenge_belongs_to_its_blend(group: dict[str, Any], db: Session) -> None:
    g = group
    made = _ok(g["ana"].post(f"{g['url']}/challenges", json={"kind": "like_together", "target": 3}), 201)
    assert made["goal"]["target"] == 3 and made["tracks"] == {"items": [], "hidden": 0}
    other = x.make_blend(db, g["people"]["ana"], g["people"]["ben"])
    assert g["ana"].get(f"{BLENDS}/{other.id}/challenges/{made['id']}").status_code == 404
    assert g["ana"].delete(f"{BLENDS}/{other.id}/challenges/{made['id']}").status_code == 404
    assert g["ana"].get(f"{g['url']}/challenges/{made['id']}/questions/0").status_code == 404
    for wrong in (
        {"kind": "bingo"},
        {"kind": "who_added", "count": 99},
        {"kind": "like_together", "target": 0},
        {},
    ):
        assert g["ana"].post(f"{g['url']}/challenges", json=wrong).status_code == 422, wrong


def test_an_archived_blend_is_only_read(group: dict[str, Any], db: Session) -> None:
    g = group
    made = _ok(g["ana"].post(f"{g['url']}/challenges", json={"kind": "like_together"}), 201)
    g["blend"].status = "archived"
    db.commit()
    for path in ("statistics", "influence", "history", "recaps", "challenges", f"challenges/{made['id']}"):
        _ok(g["ben"].get(f"{g['url']}/{path}"))
    assert _recap(g, db, "ben")["totals"]["plays"] == 50  # it can still be made
    for path, body in (("challenges", {"kind": "like_together"}), ("history/reconstruct", {"period": "created"}),
                       (f"challenges/{made['id']}/start", None)):  # fmt: skip
        response = g["ben"].post(f"{g['url']}/{path}", json=body)
        assert response.status_code == 409 and response.json()["error"]["code"] == "blend_archived", path
    assert not _ok(g["ben"].get(g["url"]))["access"]["take_part"]  # only while it's open
    for path, body in (("challenges", {"kind": "like_together"}), ("history/reconstruct", {"period": "created"})):  # fmt: skip
        response = g["vera"].post(f"{g['url']}/{path}", json=body)
        assert response.status_code == 403, path  # what the role doesn't allow comes first


def test_leaving_takes_everything_along(group: dict[str, Any], db: Session) -> None:
    """Ben leaves: not their name, id or numbers are in anything the others get, or in what is stored about the Blend."""
    g = group
    job, _ = influence.start(db, g["blend"])
    x.finish(db, job)
    for n, name in ((1, "ben"), (2, "ben"), (3, "dan"), (1, "eve")):
        x.vote(db, g["members"][name], g["tracks"][n])
    _ok(g["ana"].post(f"{g['url']}/challenges", json={"kind": "predict_like"}), 201)
    assert "Ben" in _everything(g, db, "ana")
    ben = str(g["members"]["ben"].id)
    x.gone(db, g["blend"], g["people"]["ben"])
    db.expire_all()
    seen = _everything(g, db, "ana")
    assert "Ben" not in seen and ben not in seen
    assert _ok(g["ana"].get(f"{g['url']}/statistics"))["totals"]["plays"] == 40
    assert g["ben"].get(f"{g['url']}/statistics").status_code == 404
    stored = [r.data for r in db.scalars(select(BlendRecap))]
    stored += [c.questions for c in db.scalars(select(BlendChallenge))]
    stored += [[r.listener_id, *r.introducer_ids] for r in db.scalars(select(BlendInfluence))]
    assert stored and ben not in str(stored)


def test_deleting_ones_listening_history(group: dict[str, Any], db: Session) -> None:
    """Deleted on the privacy page (and again when Vault repeats it after a restore): Blends forget what they counted."""
    from sonara.services import privacy

    g = group
    assert _recap(g, db, "ana")["totals"]["plays"] == 50
    job, _ = influence.start(db, g["blend"])
    x.finish(db, job)
    privacy.delete_history(db, g["people"]["ben"])
    db.commit()
    db.expire_all()
    ben = g["members"]["ben"].id
    assert str(ben) not in str([r.data["members"] for r in db.scalars(select(BlendRecap))])
    assert not db.scalars(select(BlendInfluence).where(BlendInfluence.listener_id == ben)).all()
    assert _ok(g["ana"].get(f"{g['url']}/statistics"))["totals"]["plays"] == 40
    assert _recap(g, db, "ana")["totals"]["plays"] == 40


def test_a_restore_repeats_the_deletion_for_blends(group: dict[str, Any], db: Session) -> None:
    """Vault applies recorded deletions again after a restore brought old rows back."""
    from sonara.core.timeutil import utcnow
    from sonara.services.vault import deletions

    g = group
    _recap(g, db, "ana")
    job, _ = influence.start(db, g["blend"])
    x.finish(db, job)
    deletions._apply_history(db, {"user_id": str(g["people"]["ben"].id)}, utcnow(), replaced=True)
    db.commit()
    db.expire_all()
    ben = g["members"]["ben"].id
    assert str(ben) not in str([r.data["members"] for r in db.scalars(select(BlendRecap))])
    assert not db.scalars(select(BlendInfluence).where(BlendInfluence.listener_id == ben)).all()


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg is not installed")
def test_the_clip_of_a_question(group: dict[str, Any], db: Session, music_dir: Path) -> None:
    g = group
    songs = [h.song(db, f"Heard {n}", artist=f"Band {n}", file=True, duration_ms=60_000) for n in range(4)]
    root = db.scalar(select(LibraryRoot))
    assert root is not None
    root.path = str(music_dir)
    for n, track in enumerate(songs):
        audio = db.get(AudioFile, track.primary_audio_file_id)
        assert audio is not None
        make_mp3(music_dir / f"{track.id}.mp3", title=f"Heard {n}", artist=f"Band {n}", seconds=60)
        audio.relative_path, audio.codec, audio.container = f"{track.id}.mp3", "mp3", "mp3"
    h.snapshot(db, g["blend"], [h.entry(s) for s in songs], current=True)
    db.commit()
    g["tracks"][0].available = False
    made = _ok(g["ana"].post(f"{g['url']}/challenges", json={"kind": "guess_song", "count": 10}), 201)
    one = f"{g['url']}/challenges/{made['id']}"
    n = _ok(g["ben"].post(f"{one}/start"))["mine"]["next_question"]
    assert g["ben"].get(f"{one}/questions/{n}/clip").status_code == 404  # not asked yet
    answers = {q["track"]: i for i, q in enumerate(db.scalars(select(BlendChallenge.questions)).one())}
    heard = (
        select(func.count()).select_from(ListeningEvent),
        select(func.coalesce(func.sum(UserTrackStatistics.play_count), 0)),
    )
    before = [db.scalar(q) for q in heard]
    while n is not None:
        question = _ok(g["ben"].get(f"{one}/questions/{n}"))
        if n == answers.get(str(songs[0].id)):
            clip = g["ben"].get(question["media"]["clip"]["url"], params={"formats": "opus,mp3"})
            assert clip.status_code == 200, clip.text[:500]
            assert clip.headers["content-type"].startswith("audio/")
            assert (
                len(clip.content) > 1000 and b"Heard" not in clip.content and "Heard" not in str(clip.headers)
            )
            assert g["dan"].get(question["media"]["clip"]["url"]).status_code == 409  # they haven't started
        n = _ok(g["ben"].post(f"{one}/answers", json={"question": n, "choice": 0}))["next_question"]
    db.expire_all()
    assert [db.scalar(q) for q in heard] == before  # a clip is no play: no listening event, no play count


def test_demo_guests_start_nothing(
    group: dict[str, Any], app: Any, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara.core.config import get_settings

    g = group
    monkeypatch.setattr(get_settings(), "demo_mode", True)
    guest = ApiClient(TestClient(app))
    assert guest.post("/api/v1/auth/demo", json={}).status_code in (200, 201)
    visitor = db.scalars(select(User).where(User.kind == "demo")).first()
    assert visitor is not None
    h.join(db, g["blend"], visitor)
    _ok(guest.get(f"{g['url']}/statistics"))
    for path, body in (
        ("history/reconstruct", {"period": "created"}),
        ("challenges", {"kind": "like_together"}),
    ):
        assert guest.post(f"{g['url']}/{path}", json=body).status_code == 403, path
