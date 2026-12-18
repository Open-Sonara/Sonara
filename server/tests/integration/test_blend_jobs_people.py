"""Sonara Blend (Phase 42): people who go while a job is between two steps. A job's session keeps what it loaded, and rows
that were deleted meanwhile can't be read anymore, so every job asks for the people again after each commit and once the
Blend is locked. Here somebody's account is deleted and a guest's access is taken back at each of these places."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.models import (
    Blend,
    BlendChallenge,
    BlendEntry,
    BlendGuest,
    BlendInfluence,
    BlendJob,
    BlendLedgerEntry,
    BlendMember,
    BlendRecap,
    BlendSnapshot,
    User,
)
from sonara.services import accounts
from sonara.services import privacy as account_privacy
from sonara.services.blend import (
    access,
    artwork,
    challenges,
    config,
    cover,
    guests,
    influence,
    jobs,
    members,
    period,
    privacy,
    recaps,
    reconstruct,
)
from sonara.services.blend.challenges import Wanted
from sonara.services.blend.taste.document import GuestInput
from tests import blend_experience_helpers as x
from tests import blend_helpers as h
from tests.blend_automation_helpers import FakeBlendModule, blender, choose, extension, install

__all__ = ["blender"]

pytestmark = pytest.mark.integration

SUMMER = datetime(2019, 7, 1, 12, tzinfo=UTC)


def _answer(body: dict[str, Any]) -> dict[str, Any]:
    """Cards about everyone, and questions about the people whose decade is the 1990s (nobody who goes)."""
    stay = [p["ref"] for p in body["participants"] if "1990" in p["decades"]]
    options = [{"member": ref} for ref in stay]
    return {
        "cards": [{"label": "Fact", "value": "one", "member": p["ref"]} for p in body["participants"]],
        "questions": [{"prompt": f"Who {n}?", "options": options, "correct": 0} for n in range(5)],
    }


@pytest.fixture
def five(db: Session, blender: FakeBlendModule) -> SimpleNamespace:
    """Ana (owner), Ben (who goes), Cleo, Dora (who leaves before the cleanup) and a guest (who goes). Everyone with an account played the same
    tracks in 2019 and, from the Blend, last month."""
    ana, ben, cleo, dora = (h.make_user(db, n) for n in ("ana", "ben", "cleo", "dora"))
    blend = x.make_blend(db, ana, ben, cleo, dora, age=100)
    rows = {u.username: h.member(db, blend, u) for u in (ana, ben, cleo, dora)}
    tracks = [h.song(db, f"Track {n}", artist=f"Artist {n}", genres=["Rock"]) for n in range(4)]
    by = [rows["ana"], rows["ben"], rows["cleo"], rows["ben"]]
    h.snapshot(
        db, blend, [h.entry(t, members=[m]) for t, m in zip(tracks, by, strict=True)], at=x.days_ago(90)
    )
    month = period.month_key((x.days_ago(0).replace(day=1) - timedelta(days=1)).date())
    there = datetime.fromisoformat(f"{month}-12T12:00:00+00:00")
    for user in (ana, ben, cleo):
        h.share(db, blend, user, modules=True)
        h.store_profile(db, user, h.make_profile(tracks={tracks[0]: 0.9}, artists={x.artist(db, "Artist 0"): 1},
                                                 decades={"1980" if user is ben else "1990": 1}))  # fmt: skip
        for n, track in enumerate(tracks):
            x.play(db, user, track, SUMMER + timedelta(days=n), 5)
            x.play(db, user, track, there + timedelta(hours=n), 2, blend=blend)
        h.rebuild_now(db, user)
    guest = h.guest(db, blend, "Gil", taste=GuestInput())
    install(
        db, extension("statistics", "cards"), extension("challenge", "quiz"), extension("artwork", "cover")
    )
    blender.answers.update(cards=_answer, quiz=_answer)
    choose(db, blend, "cards", "quiz")
    return SimpleNamespace(db=db, blend=blend, ana=ana, ben=ben, dora=dora, ids={n: m.id for n, m in rows.items()},
                           guest=guest.id, month=month, blender=blender)  # fmt: skip


def _clean_up(t: SimpleNamespace) -> BlendJob:
    row = x.gone(t.db, t.blend, t.dora)
    members.clean_up_later(t.db, t.blend, row)
    return t.db.scalars(select(BlendJob).where(BlendJob.kind == "member_cleanup")).one()


START: dict[str, Callable[[SimpleNamespace], BlendJob]] = {
    "influence": lambda t: influence.start(t.db, t.blend)[0],
    "recap": lambda t: recaps.start(t.db, t.blend, "month", t.month)[0],
    "reconstruct": lambda t: reconstruct.start(t.db, t.blend, "season:2019-summer", "shared", 50, user=t.ana)[
        0
    ],
    "challenge": lambda t: challenges.ask_modules(
        t.db, t.blend, t.ana, t.ids["ana"], Wanted("module", modules=True)
    ),
    "member_cleanup": _clean_up,
}
PLACES = {
    "influence": 6,
    "recap": 2,
    "reconstruct": 5,
    "challenge": 3,
    "member_cleanup": 1,
}  # commits and locks looked at


def _go(t: SimpleNamespace) -> None:
    """Ben's account is deleted, the guest is sent away."""
    ben = t.db.get(User, t.ben.id)
    accounts.delete_user(t.db, ben, actor=t.ana)
    t.db.commit()
    blend = t.db.scalar(select(Blend).where(Blend.id == t.blend.id).with_for_update())
    guests.revoke(t.db, blend, t.db.get(BlendMember, t.guest), actor=t.ana)
    t.db.commit()


def _stored(db: Session) -> str:
    """Everything jobs have stored about the people."""
    db.expire_all()
    out: list[Any] = [r.data for r in db.scalars(select(BlendRecap))]
    out += [(r.kind, r.subject_key, r.data) for r in db.scalars(select(BlendLedgerEntry))]
    out += [(c.questions, c.subject_ids) for c in db.scalars(select(BlendChallenge))]
    out += [(i.listener_id, i.introducer_ids) for i in db.scalars(select(BlendInfluence))]
    made = select(BlendEntry).join(BlendSnapshot, BlendSnapshot.id == BlendEntry.snapshot_id)
    out += [e.sources for e in db.scalars(made.where(BlendSnapshot.kind == "reconstructed"))]
    return json.dumps(out, default=str)


def _between(
    monkeypatch: pytest.MonkeyPatch,
    t: SimpleNamespace,
    place: int,
    go: Callable[[SimpleNamespace], None] = _go,
) -> list[int]:
    """Ben and the guest go (or ``go`` happens) at the ``place``-th commit or lock of the job. Returns how many it passed
    (one number)."""
    seen = [0]

    def passed(ctx: jobs.JobContext) -> None:
        seen[0] += 1
        if seen[0] == place:
            assert not x.writing(ctx.db)  # nothing is locked here
            go(t)

    checkpoint, lock = jobs.JobContext.checkpoint, jobs.JobContext.lock_blend

    def after(ctx: jobs.JobContext, **kwargs: Any) -> None:
        checkpoint(ctx, **kwargs)
        passed(ctx)

    def before(ctx: jobs.JobContext) -> Blend:
        passed(ctx)
        return lock(ctx)

    monkeypatch.setattr(jobs.JobContext, "checkpoint", after)
    monkeypatch.setattr(jobs.JobContext, "lock_blend", before)
    return seen


@pytest.mark.parametrize(
    ("kind", "place"), [(k, n) for k, most in PLACES.items() for n in range(1, most + 1)]
)
def test_people_who_go_between_two_steps(
    five: SimpleNamespace, db: Session, monkeypatch: pytest.MonkeyPatch, kind: str, place: int
) -> None:
    t = five
    ben, guest = str(t.ids["ben"]), str(t.guest)
    job = START[kind](t)
    seen = _between(monkeypatch, t, place)
    done = x.finish(db, job)
    assert seen[0] >= place
    assert done.status == "completed", done.error
    assert db.get(User, t.ben.id) is None and db.scalars(select(BlendGuest)).all() == []
    stored = _stored(db)
    assert ben not in stored and guest not in stored
    if kind != "member_cleanup":
        assert str(t.ids["ana"]) in stored  # the others' is there


@pytest.mark.parametrize("place", [1, 2, 3])
def test_a_cover_drawn_while_people_go_shows_who_is_there(
    five: SimpleNamespace, db: Session, monkeypatch: pytest.MonkeyPatch, place: int
) -> None:
    """The cover with everyone's initials (and a module that may draw it, here one that fails): it is drawn again for
    who's there when Ben and the guest go between two of its steps."""
    t = five
    choose(db, t.blend, "cards", "quiz", "cover")
    t.blender.answers["cover"] = 500
    stay = db.scalars(select(User).where(User.username.in_(("ana", "cleo", "dora")))).all()
    there = sorted(cover.initials(u.display_name) for u in stay)
    blend, granted = access.get_blend(db, t.ana, t.blend.id, "configure", lock=True)
    artwork.choose(db, blend, actor=t.ana, granted=granted, mode="generated", layout="initials")
    job = artwork.refresh(db, blend, force=True)
    assert job is not None
    seen = _between(monkeypatch, t, place)
    done = x.finish(db, job)
    assert seen[0] >= place
    assert done.status == "completed", done.error
    assert db.get(User, t.ben.id) is None and db.scalars(select(BlendGuest)).all() == []
    db.refresh(blend)
    plan = artwork.drawing(db, blend)
    assert plan is not None and sorted(tile.letters for tile in plan.drawing.tiles) == there
    assert blend.artwork_id is not None and config.load(blend).artwork.inputs_hash == plan.digest


# --- history deleted while a job runs ---------------------------------------------------------------------------------------


def _told_decades(body: dict[str, Any]) -> dict[str, Any]:
    """Cards and questions that say what the module was told: Ben's stored profile (deleted with his history) is the only
    one with the 1980s."""
    said = {p["ref"]: "eighties" if "1980" in p["decades"] else "other" for p in body["participants"]}
    return {
        "cards": [{"label": "Decade", "value": said[ref], "member": ref} for ref in said],
        "questions": [
            {"prompt": f"Whose decade {n}? {' '.join(sorted(said.values()))}", "options": [{"member": r} for r in said],
             "correct": 0}
            for n in range(5)
        ],
    }  # fmt: skip


def _delete_history(t: SimpleNamespace) -> None:
    """Ben deletes all of his listening history (``DELETE /me/history``)."""
    account_privacy.delete_history(t.db, t.db.get_one(User, t.ben.id))
    t.db.commit()


def _run_until_done(db: Session, job: BlendJob) -> BlendJob:
    """Run the job, and again while it was queued again to start over."""
    for _ in range(4):
        done = x.finish(db, job)
        if done.status != "queued":
            return done
    raise AssertionError("the job kept starting over")


@pytest.mark.parametrize(
    ("kind", "place"),
    [(k, n) for k, most in PLACES.items() if k in privacy.FROM_HISTORY for n in range(1, most + 1)],
)
def test_history_deleted_between_two_steps(
    five: SimpleNamespace, db: Session, blender: FakeBlendModule, monkeypatch: pytest.MonkeyPatch, kind: str,
    place: int,
) -> None:  # fmt: skip
    """Ben deletes his listening history while a job that read it is between two steps: nothing it keeps rests on it.
    What the job stored before is deleted with the history; a job that would store after it starts over from what is
    left."""
    t = five
    ben = str(t.ids["ben"])
    blender.answers.update(cards=_told_decades, quiz=_told_decades)
    job = START[kind](t)
    seen = _between(monkeypatch, t, place, go=_delete_history)
    done = _run_until_done(db, job)
    assert seen[0] >= place
    assert done.status == "completed", done.error
    assert done.result.get("challenge_id") or kind != "challenge"
    stored = _stored(db)
    assert "eighties" not in stored  # what modules were told about Ben's profile
    assert str(t.ids["ana"]) in stored  # the others' is there
    for recap in db.scalars(select(BlendRecap)):
        assert ben not in recap.data["members"]
    made = select(BlendEntry).join(BlendSnapshot, BlendSnapshot.id == BlendEntry.snapshot_id)
    for entry in db.scalars(made.where(BlendSnapshot.kind == "reconstructed")):
        assert ben not in entry.sources["members"]
    plays = BlendInfluence.kind.in_(("first_play", "later_play", "artist_growth", "genre_growth"))
    assert (
        db.scalars(select(BlendInfluence).where(BlendInfluence.listener_id == t.ids["ben"], plays)).all()
        == []
    )


def test_a_job_asked_to_start_over_is_the_same_job(five: SimpleNamespace, db: Session) -> None:
    """Starting over isn't cancelling: the job keeps its id (a page that follows it sees its result), and cancelling it
    meanwhile still cancels it."""
    t = five
    job = START["recap"](t)
    db.commit()
    assert jobs.start_over(db, [t.blend.id], ["recap"]) == 1  # queued: it just starts from the beginning
    db.commit()
    done = _run_until_done(db, job)
    assert (done.id, done.status) == (job.id, "completed")
    again = START["reconstruct"](t)
    db.commit()
    db.execute(update(BlendJob).where(BlendJob.id == again.id).values(status="running", worker_id="gone"))
    jobs.start_over(db, [t.blend.id], ["reconstruct"])
    jobs.cancel(db, db.get_one(BlendJob, again.id))
    db.commit()
    db.expire_all()
    row = db.get_one(BlendJob, again.id)
    assert row.cancel_requested and jobs.AGAIN not in row.params  # cancelled, not started over
