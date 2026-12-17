"""The ``generate`` job (decisions §7.1, §7.5, §7.7; spec 57.17, 57.39): a whole playlist or none, what changed meanwhile,
waiting for taste profiles, failures people can do something about, what is kept, and the changes that make a new
playlist by themselves."""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.db.session import session_scope
from sonara.models import (
    Blend,
    BlendDiscovery,
    BlendEntry,
    BlendGuest,
    BlendJob,
    BlendMember,
    BlendSnapshot,
    ListeningEvent,
    Track,
    User,
)
from sonara.services.blend import (
    config,
    consent,
    extensions,
    generate,
    generate_plan,
    jobs,
    members,
    previews,
    refresh_triggers,
    registry,
    service,
    tick,
)
from tests import blend_helpers as h
from tests.blend_automation_helpers import FakeBlendModule, blender, choose, extension, install
from tests.blend_generation_helpers import Desk, add, desk, fan, keys, scene, vote
from tests.blend_generation_helpers import generate as run

pytestmark = pytest.mark.integration
__all__ = ["blender"]

Dispatched = list[tuple[str, dict[str, Any]]]
RULES = {"length": {"unit": "tracks", "value": 12}, "artist_max": 4}


@pytest.fixture
def table(monkeypatch: pytest.MonkeyPatch) -> Desk:
    """Only for the tests of waiting for profiles: everything else is the real code."""
    return desk(monkeypatch)


@pytest.fixture
def duo(db: Session) -> dict[str, Any]:
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    rock, rap = scene(db, "rock", artists=5, each=5), scene(db, "rap", artists=5, each=5)
    h.store_profile(db, ana, fan(rock))
    h.store_profile(db, ben, fan(rap))
    blend = h.make_blend(db, ana, ben, settings={"rules": RULES})
    return {"ana": ana, "ben": ben, "rock": rock, "rap": rap, "blend": blend}


def entries(db: Session, blend: Blend) -> list[BlendEntry]:
    db.expire_all()
    return generate.current(db, blend)


def _meanwhile(
    monkeypatch: pytest.MonkeyPatch, blend_id: uuid.UUID, act: Callable[[Session, Blend], Any]
) -> None:
    """Something another request does once, after the plan was made and before it's stored."""
    real, done = generate_plan.make, []

    def make(*args: Any, **kwargs: Any) -> Any:
        found = real(*args, **kwargs)
        if not done:
            done.append(True)
            with session_scope() as other:
                act(other, other.get_one(Blend, blend_id))
        return found

    monkeypatch.setattr(generate_plan, "make", make)


# --- a whole playlist -------------------------------------------------------------------------------------------------


def test_a_playlist_from_start_to_end(db: Session, duo: dict[str, Any], dispatched: Dispatched) -> None:
    blend = duo["blend"]
    with h.recorded_signals() as seen:
        job = run(db, blend, dispatched, actor=duo["ana"])
    assert job.status == "completed", job.error
    rows = entries(db, blend)
    shot = db.get_one(BlendSnapshot, blend.current_snapshot_id)
    assert (shot.number, shot.kind, shot.trigger) == (1, "generated", "manual")
    assert len(rows) == 12 and [r.position for r in rows] == list(range(12))
    assert {r.first_added_at for r in rows} == {shot.created_at}
    assert job.result == {"snapshot_id": str(shot.id), "tracks": 12, "new": 12}
    assert shot.counts["tracks"] == 12 and shot.counts["duration_ms"] == 12 * 200_000
    assert shot.config["rules"]["length"]["value"] == 12 and shot.seed > 0
    assert shot.algorithm_version == registry.ALGORITHM_VERSIONS["generate"]
    assert shot.current_from is not None and shot.current_to is None
    sent = seen.of("generated")[0]
    assert (sent.tracks, sent.new_tracks, sent.actor_id) == (12, 12, duo["ana"].id)
    marks = {m.user_id: m.taste_mark for m in db.scalars(select(BlendMember))}
    assert all(marks.values()) and marks[duo["ana"].id] != marks[duo["ben"].id]

    again = run(db, blend, dispatched)
    second = db.get_one(BlendSnapshot, blend.current_snapshot_id)
    db.refresh(shot)
    assert again.status == "completed" and second.number == 2 and shot.current_to == second.current_from
    before = {r.recording_key for r in rows}
    for row in entries(db, blend):
        assert (row.first_added_at == shot.created_at) == (row.recording_key in before)
    here = set(keys(entries(db, blend)))
    assert second.counts["new"] == len(here - before) and second.counts["left"] == len(before - here)


def test_titles_are_kept_with_the_entries(db: Session, duo: dict[str, Any], dispatched: Dispatched) -> None:
    """Deleting a track takes nothing from old playlists (spec 57.16)."""
    run(db, duo["blend"], dispatched)
    row = entries(db, duo["blend"])[0]
    track = db.get_one(Track, row.track_id)
    assert (row.title, row.duration_ms) == (track.title, 200_000) and row.artist
    title, key = row.title, row.recording_key
    db.delete(track)
    db.commit()
    db.expire_all()
    left = entries(db, duo["blend"])[0]
    assert (left.title, left.recording_key) == (title, key)


# --- what changes while one is made -------------------------------------------------------------------------------------


def test_extensions_are_asked_before_anything_is_locked(
    db: Session,
    duo: dict[str, Any],
    blender: FakeBlendModule,
    dispatched: Dispatched,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A module may take seconds, and one that fails costs nobody their playlist (``extensions.run`` refuses to talk to
    one while anything is open)."""
    blend = duo["blend"]
    install(db, extension("rule", "late"), extension("strategy", "calm"), extension("voting", "jury"))
    choose(db, blend, "late", "calm", "jury")
    h.share(db, blend, duo["ana"], modules=True)
    blender.answers = {"late": {"exclude": []}, "calm": 503, "jury": {"keep": {}}}
    asked, real = [], extensions.run

    def spy(db: Session, blend: Blend, kind: str, payload: Any) -> Any:
        asked.append(kind)
        return real(db, blend, kind, payload)

    monkeypatch.setattr(extensions, "run", spy)
    job = run(db, blend, dispatched)
    assert job.status == "completed", job.error
    assert [kind for kind in asked if kind in ("voting", "rule", "strategy")] == [
        "voting",
        "rule",
        "strategy",
    ]
    shot = db.get_one(BlendSnapshot, blend.current_snapshot_id)
    assert "module_failed:calm" in {w["code"] for w in shot.warnings}
    assert {c["path"].split("/")[4] for c in blender.calls} >= {
        "late",
        "calm",
    }  # (and the jury: no votes to send)


def test_accounts_deleted_meanwhile(
    db: Session, duo: dict[str, Any], dispatched: Dispatched, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A checkpoint makes a job read people again, and someone may be gone by then: nothing goes on using their row."""
    blend, rock = duo["blend"], duo["rock"]
    cleo = h.make_user(db, "cleo", role="restricted", hide_explicit=True)
    h.join(db, blend, cleo)
    lives = []
    for artist in rock.artists:
        song = rock.tracks[artist.id][0]
        live = h.song(db, f"{song.title} (Live)", artist=artist, genres=[rock.genre], versions=["live"])
        h.work(db, song.title, song, live)
        lives.append(live)
    for user in (duo["ana"], cleo):  # (they would rather hear these live: ``analysis.group_version``)
        h.store_profile(db, user, fan(rock, mode="prefer_types", preferred_types=["live"]))
    blend.rules = {**(blend.rules or {}), "familiarity": 100}
    db.commit()
    checkpoint, lock, cleo_id = jobs.JobContext.checkpoint, jobs.JobContext.lock_blend, cleo.id

    def forget(ctx: jobs.JobContext) -> None:
        for row in list(ctx.db):
            if isinstance(row, BlendMember | BlendGuest | User):
                ctx.db.expire(row)

    def stop(ctx: jobs.JobContext, **kwargs: Any) -> None:
        checkpoint(ctx, **kwargs)
        if kwargs.get("step") == "choosing":
            with session_scope() as other:
                other.execute(delete(BlendMember).where(BlendMember.user_id == cleo_id))
                other.execute(delete(User).where(User.id == cleo_id))
        forget(ctx)

    def locked(ctx: jobs.JobContext) -> Blend:
        out = lock(ctx)
        forget(ctx)
        return out

    monkeypatch.setattr(jobs.JobContext, "checkpoint", stop)
    monkeypatch.setattr(jobs.JobContext, "lock_blend", locked)
    job = run(db, blend, dispatched)
    assert job.status == "completed", job.error
    assert {f"t:{live.id}" for live in lives} & set(keys(entries(db, blend)))
    searches = db.scalars(select(BlendJob).where(BlendJob.kind == "discover")).all()
    assert [j.status for j in searches] == ["completed"]
    preview = previews.start(db, blend, duo["ana"], {"mode": "comfort"})
    db.commit()
    h.run_jobs_inline(dispatched)
    db.expire_all()
    assert preview.status == "completed"


def test_someone_leaves_meanwhile(
    db: Session, duo: dict[str, Any], dispatched: Dispatched, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The playlist that was nearly done is thrown away, the last good one stays, and one new run makes it without
    them."""
    blend, ben_id = duo["blend"], h.member(db, duo["blend"], duo["ben"]).id
    run(db, blend, dispatched)
    good = blend.current_snapshot_id

    def leave(other: Session, row: Blend) -> None:
        members.erase(other, row, other.get_one(BlendMember, ben_id))
        service.mark_dirty(other, [row.id], "leave")

    _meanwhile(monkeypatch, blend.id, leave)
    h.set_settings(db, manual_cooldown_minutes=0, min_interval_hours=1)
    jobs.request_refresh(db, blend, "manual")
    db.commit()
    statuses = h.run_jobs_inline(dispatched)
    assert statuses.count("superseded") == 1 and "completed" in statuses
    rows = entries(db, blend)
    assert blend.current_snapshot_id != good
    assert all(str(ben_id) not in (r.sources or {}).get("members", []) for r in rows)
    ids = {f"t:{t.id}" for t in duo["rap"].all}
    assert not ids & set(keys(rows))


def test_a_veto_meanwhile(
    db: Session, duo: dict[str, Any], dispatched: Dispatched, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Votes are read again under the lock (``generate._still_wanted``): what was vetoed since the plan stays out."""
    blend, ben_id = duo["blend"], duo["ben"].id
    blend.voting = {**blend.voting, "rule": "any", "applies_to": "everything"}
    db.commit()
    tracks = [t.id for t in duo["rock"].all]
    wanted = [f"t:{t}" for t in tracks]

    def veto(other: Session, row: Blend) -> None:
        for track in tracks:
            vote(other, row, other.get_one(User, ben_id), other.get_one(Track, track), "veto")

    _meanwhile(monkeypatch, blend.id, veto)
    job = run(db, blend, dispatched)
    assert job.status == "completed", job.error
    rows = entries(db, blend)
    assert rows and not set(keys(rows)) & set(wanted)
    assert (
        db.get_one(BlendSnapshot, blend.current_snapshot_id).counts["tracks"]
        == len(rows)
        == job.result["tracks"]
    )


def test_a_voting_module_is_asked_once_and_holds_under_the_lock(
    db: Session,
    duo: dict[str, Any],
    blender: FakeBlendModule,
    dispatched: Dispatched,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """What a voting extension said still holds when the playlist is stored (``generate._still_wanted``), without asking
    it again; a vote that came in meanwhile from someone it doesn't speak for counts by the Blend's rule."""
    blend, ana, ben = duo["blend"], duo["ana"], duo["ben"]
    blend.voting = {**blend.voting, "rule": "majority", "applies_to": "everything", "open_days": 7}
    blend.rules = {**(blend.rules or {}), "turnover": {"min": 0, "max": 0}, "no_repeat_days": 0}
    db.commit()
    music = [*duo["rock"].all[:6], *duo["rap"].all[:6]]
    h.snapshot(db, blend, [h.entry(t) for t in music], at=utcnow() - timedelta(days=8))
    kept, ben_id = music[0], ben.id
    vote(db, blend, ana, kept, "reject")
    vote(db, blend, ben, kept, "approve")
    install(db, extension("voting", "jury"))
    choose(db, blend, "jury")
    h.share(db, blend, ana, modules=True)
    blender.answers["jury"] = lambda body: {"keep": {r["ref"]: True for r in body["recordings"]}}
    asked, real = [], extensions.run

    def spy(db: Session, blend: Blend, kind: str, payload: Any) -> Any:
        asked.append(kind)
        return real(db, blend, kind, payload)

    monkeypatch.setattr(extensions, "run", spy)
    job = run(db, blend, dispatched)
    assert job.status == "completed", job.error
    assert f"t:{kept.id}" in keys(entries(db, blend)) and asked.count("voting") == 1

    def rejects(other: Session, row: Blend) -> None:
        vote(other, row, other.get_one(User, ben_id), other.get_one(Track, kept.id), "reject")

    _meanwhile(monkeypatch, blend.id, rejects)
    job = run(db, blend, dispatched)
    assert job.status == "completed", job.error
    assert f"t:{kept.id}" not in keys(entries(db, blend)) and asked.count("voting") == 2


def test_taken_out_meanwhile(
    db: Session, duo: dict[str, Any], dispatched: Dispatched, monkeypatch: pytest.MonkeyPatch
) -> None:
    blend = duo["blend"]
    run(db, blend, dispatched)
    ids = [r.id for r in entries(db, blend)]
    gone = {r.recording_key for r in entries(db, blend)}

    def remove(other: Session, row: Blend) -> None:
        other.execute(update(BlendEntry).where(BlendEntry.id.in_(ids)).values(removed_at=utcnow()))

    _meanwhile(monkeypatch, blend.id, remove)
    run(db, blend, dispatched)
    assert not gone & set(keys(entries(db, blend)))


def test_something_added_meanwhile(
    db: Session, duo: dict[str, Any], dispatched: Dispatched, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What someone adds while a playlist is made is in it (curation lines it up as the playlist comes in)."""
    blend, ana_id, song_id = duo["blend"], duo["ana"].id, h.song(db, "Just added").id

    def adds(other: Session, row: Blend) -> None:
        add(other, row, other.get_one(User, ana_id), other.get_one(Track, song_id), position=0)

    _meanwhile(monkeypatch, blend.id, adds)
    run(db, blend, dispatched)
    rows = entries(db, blend)
    assert rows[0].title == "Just added" and rows[0].section == "curated"
    assert [r.title for r in rows].count("Just added") == 1
    run(db, blend, dispatched)
    assert [r.title for r in entries(db, blend)].count("Just added") == 1 and entries(db, blend)[
        0
    ].section == "curated"


def test_cancelling(
    db: Session, duo: dict[str, Any], dispatched: Dispatched, monkeypatch: pytest.MonkeyPatch
) -> None:
    blend = duo["blend"]
    _meanwhile(
        monkeypatch,
        blend.id,
        lambda other, row: jobs.cancel(other, jobs.active_generation(other, row.id)),  # type: ignore[arg-type]
    )
    job = run(db, blend, dispatched)
    assert job.status == "cancelled" and blend.current_snapshot_id is None
    assert db.scalars(select(BlendSnapshot)).all() == []


# --- failures -----------------------------------------------------------------------------------------------------------


def test_a_failure_leaves_the_last_playlist_and_says_what_to_do(
    db: Session, duo: dict[str, Any], dispatched: Dispatched
) -> None:
    blend = duo["blend"]
    run(db, blend, dispatched)
    good, rows = blend.current_snapshot_id, keys(entries(db, blend))
    for track in db.scalars(select(Track)):
        track.available = False
    db.commit()
    job = run(db, blend, dispatched)
    assert (job.status, job.result["code"]) == ("failed", "empty_library")
    assert blend.current_snapshot_id == good and keys(entries(db, blend)) == rows
    assert blend.last_error is not None and blend.last_error["code"] == "empty_library"
    assert blend.last_error["hint"] == registry.FAILURE_HINTS["empty_library"]
    for track in db.scalars(select(Track)):
        track.available = True
    db.commit()
    assert run(db, blend, dispatched, "retry").status == "completed" and blend.last_error is None


@pytest.mark.parametrize("case", ["no_tracks", "no_participants"])
def test_causes(db: Session, duo: dict[str, Any], dispatched: Dispatched, case: str) -> None:
    blend = duo["blend"]
    if case == "no_tracks":
        stored = dict(blend.rules or {})
        blend.rules = {**stored, "content": {"decades": [1910]}}
        db.commit()
    else:
        for user in (duo["ana"], duo["ben"]):
            h.share(db, blend, user, artists=False, tracks=False, genres=False)
    job = run(db, blend, dispatched)
    assert job.status == "failed" and blend.last_error is not None
    assert blend.last_error["code"] == case and blend.last_error["message"] and blend.last_error["hint"]
    for name in ("ana", "ben", "Ana", "Ben"):
        assert name not in str(blend.last_error)


def test_an_interrupted_run_is_made_again(
    db: Session, duo: dict[str, Any], dispatched: Dispatched, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whatever goes wrong in the middle: nothing half done is stored, and it is tried again."""
    blend = duo["blend"]
    real, calls = generate.add_entries, []

    def breaks(session: Session, snapshot_id: uuid.UUID, rows: Any) -> None:
        calls.append(snapshot_id)
        real(session, snapshot_id, rows)
        if len(calls) < 3:
            raise RuntimeError("the cable was pulled")

    monkeypatch.setattr(generate, "add_entries", breaks)
    job = run(db, blend, dispatched)
    assert (job.status, job.waiting_for) == ("waiting", "retry")
    assert db.scalars(select(BlendSnapshot)).all() == [] and blend.current_snapshot_id is None
    for _ in range(2):
        db.execute(update(BlendJob).where(BlendJob.id == job.id).values(next_attempt_at=utcnow()))
        db.expire_all()
        jobs.reconcile(db)
        db.commit()
        h.run_jobs_inline(dispatched)
    db.expire_all()
    assert job.status == "completed" and len(entries(db, blend)) == 12


# --- profiles -----------------------------------------------------------------------------------------------------------


def _again(db: Session, job: BlendJob, dispatched: Dispatched) -> str:
    """The job's wait is over."""
    db.execute(update(BlendJob).where(BlendJob.id == job.id).values(next_attempt_at=utcnow()))
    jobs.reconcile(db)
    db.commit()
    h.run_jobs_inline(dispatched)
    db.expire_all()
    return job.status


def test_it_waits_for_someone_new(
    db: Session, duo: dict[str, Any], dispatched: Dispatched, table: Desk
) -> None:
    blend = duo["blend"]
    cleo, folk = h.make_user(db, "cleo"), scene(db, "folk")
    row = h.join(db, blend, cleo)
    table.waiting = 1
    job = run(db, blend, dispatched, "join")
    assert (job.status, job.waiting_for, job.step) == ("waiting", "profiles", "profiles")
    assert cleo.id in table.ensured[-1]
    assert _again(db, job, dispatched) == "waiting"
    h.store_profile(db, cleo, fan(folk))
    table.waiting = 0
    assert _again(db, job, dispatched) == "completed"
    assert any(str(row.id) in r.sources["members"] for r in entries(db, blend))


def test_it_doesnt_wait_forever(
    db: Session, duo: dict[str, Any], dispatched: Dispatched, table: Desk
) -> None:
    """Profiles that never come: with the others' tastes a playlist is made and says so; without any, the last one
    stays."""
    blend = duo["blend"]
    cleo = h.make_user(db, "cleo")
    h.join(db, blend, cleo)
    table.waiting = 1
    job = run(db, blend, dispatched)
    for _ in range(generate.WAITS_MISSING):
        _again(db, job, dispatched)
    assert job.status == "completed" and job.attempts == generate.WAITS_MISSING + 1
    warnings = db.get_one(BlendSnapshot, blend.current_snapshot_id).warnings
    assert "stale_profile" in {w["code"] for w in warnings}
    empty = h.make_blend(db, cleo, h.make_user(db, "dan"))
    job = run(db, empty, dispatched)
    for _ in range(generate.WAITS_MISSING + jobs.MAX_FAILURES):
        _again(db, job, dispatched)
    assert job.status == "failed" and empty.last_error is not None
    assert empty.last_error["code"] == "temporary_problem" and empty.current_snapshot_id is None


def test_only_profiles_in_use_are_asked_for(
    db: Session, duo: dict[str, Any], dispatched: Dispatched, table: Desk
) -> None:
    """Nobody's profile is built for a Blend they only watch or share nothing with."""
    blend, quiet, viewer = duo["blend"], h.make_user(db, "quiet"), h.make_user(db, "viewer")
    h.join(db, blend, quiet, sharing=dict.fromkeys(registry.SWITCHES, False))
    h.join(db, blend, viewer, role="viewer")
    run(db, blend, dispatched)
    assert table.ensured and all(set(ids) == {duo["ana"].id, duo["ben"].id} for ids in table.ensured)


# --- what is kept ---------------------------------------------------------------------------------------------------------


def test_old_playlists_go_but_one_of_every_month_stays(
    db: Session, duo: dict[str, Any], dispatched: Dispatched
) -> None:
    blend = duo["blend"]
    h.set_settings(db, snapshots_kept=5)
    start = utcnow().replace(day=2, hour=0) - timedelta(days=200)
    for week in range(28):
        h.snapshot(db, blend, [h.entry(duo["rock"].all[0])], at=start + timedelta(weeks=week))
    saved = db.scalars(select(BlendSnapshot).where(BlendSnapshot.number == 2)).one()
    saved.keep = True
    db.commit()
    run(db, blend, dispatched)
    left = db.scalars(select(BlendSnapshot).order_by(BlendSnapshot.number)).all()
    numbers = [s.number for s in left]
    assert numbers[-5:] == [25, 26, 27, 28, 29] and 2 in numbers
    months: dict[tuple[int, int], datetime] = {}
    for week in range(28):
        at = start + timedelta(weeks=week)
        months[at.year, at.month] = at
    assert {(s.created_at.year, s.created_at.month) for s in left} >= set(months)
    assert len(left) < 16
    assert db.scalars(select(BlendEntry.snapshot_id).distinct()).all()


# --- new playlists by themselves --------------------------------------------------------------------------------------------


def _tick(db: Session, name: str, now: datetime | None = None) -> int:
    """One step of ``blend.tick`` now, whatever the last one was."""
    jobs.load_modules()
    done = tick._steps[name].fn(db, now or utcnow())
    db.commit()
    db.expire_all()
    return done


def test_a_changed_taste_asks_for_a_new_playlist(
    db: Session, duo: dict[str, Any], dispatched: Dispatched
) -> None:
    blend = duo["blend"]
    run(db, blend, dispatched)
    assert _tick(db, "generation.taste") == 0 and not blend.dirty_reasons
    h.store_profile(db, duo["ana"], fan(duo["rock"], plays=900))  # more of the same
    assert _tick(db, "generation.taste") == 0
    h.store_profile(db, duo["ana"], fan(scene(db, "jazz", artists=8)))
    assert refresh_triggers.taste_moved(db, blend)
    assert _tick(db, "generation.taste") == 1 and blend.dirty_reasons == ["taste"]
    assert _tick(db, "generation.taste") == 0  # once is enough
    run(db, blend, dispatched)
    assert not refresh_triggers.taste_moved(db, blend)


def test_nobodys_taste_is_compared_after_they_changed_what_they_share(
    db: Session, duo: dict[str, Any], dispatched: Dispatched
) -> None:
    blend = duo["blend"]
    run(db, blend, dispatched)
    row = h.member(db, blend, duo["ana"])
    choices = consent.Choices(sharing=config.Sharing(history=False), anonymous=False)
    consent.change(db, blend, row, choices)
    db.commit()
    assert h.member(db, blend, duo["ana"]).taste_mark is None
    assert h.member(db, blend, duo["ben"]).taste_mark
    h.leave(db, blend, duo["ben"])
    assert all(m.taste_mark is None for m in db.scalars(select(BlendMember)))


def test_the_switch_for_changed_tastes(db: Session, duo: dict[str, Any], dispatched: Dispatched) -> None:
    blend = duo["blend"]
    blend.refresh = {**(blend.refresh or {}), "on_taste_change": False}
    db.commit()
    run(db, blend, dispatched)
    h.store_profile(db, duo["ana"], fan(scene(db, "jazz", artists=8)))
    assert _tick(db, "generation.taste") == 0
    blend.refresh, blend.status = {}, "paused"
    db.commit()
    assert _tick(db, "generation.taste") == 0  # and a paused Blend isn't looked at


def test_new_music_in_the_library(db: Session, duo: dict[str, Any], dispatched: Dispatched) -> None:
    blend = duo["blend"]
    run(db, blend, dispatched)
    h.song(db, "Brand new")
    assert _tick(db, "generation.new_music") == 0  # off by default
    blend.refresh = {**(blend.refresh or {}), "on_new_music": True}
    db.commit()
    assert _tick(db, "generation.new_music") == 1 and blend.dirty_reasons == ["new_music"]
    run(db, blend, dispatched)
    assert _tick(db, "generation.new_music") == 0  # the library is the same as then


def test_the_first_playlist_brings_discoveries(db: Session, dispatched: Dispatched) -> None:
    """The mode "discovery" has new music to choose from at once."""
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    rock = scene(db, "rock", artists=6, each=6)
    for user in (ana, ben):
        h.store_profile(db, user, fan(rock, knows=2))
    blend = h.make_blend(db, ana, ben, settings={"mode": "discovery", "rules": RULES})
    job = run(db, blend, dispatched)
    assert job.status == "completed"
    found = {
        d.recording_key for d in db.scalars(select(BlendDiscovery).where(BlendDiscovery.blend_id == blend.id))
    }
    known = {f"t:{t.id}" for a in rock.artists for t in rock.tracks[a.id][:2]}
    assert found and not found & known
    assert sum(1 for r in entries(db, blend) if r.recording_key in found) >= 4


def test_generating_reads_nobodys_history(
    db: Session, duo: dict[str, Any], dispatched: Dispatched, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Everything about a person comes from what the consent gate gives out: with history switched off, not a single
    query looks at their plays."""
    from sqlalchemy import event

    blend = duo["blend"]
    for user in (duo["ana"], duo["ben"]):
        h.plays(db, user, duo["rock"].all[0], 3)
        h.share(db, blend, user, history=False)
    seen: list[str] = []

    def listen(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        if ListeningEvent.__tablename__ in statement.lower() and statement.lstrip().upper().startswith(
            "SELECT"
        ):
            seen.append(statement)

    from sonara.db.session import get_engine

    event.listen(get_engine(), "before_cursor_execute", listen)
    try:
        job = jobs.request_refresh(db, blend, "created")
        db.commit()
        assert job is not None
        name, kwargs = dispatched.pop()
        assert name == jobs.TASK and jobs.run(uuid.UUID(kwargs["job_id"]), worker_id="test") == "completed"
    finally:
        event.remove(get_engine(), "before_cursor_execute", listen)
    assert seen == []


def test_a_viewer_contributes_nothing(db: Session, duo: dict[str, Any], dispatched: Dispatched) -> None:
    blend, viewer = duo["blend"], h.make_user(db, "viewer")
    jazz = scene(db, "jazz")
    h.store_profile(db, viewer, fan(jazz))
    row = h.join(db, blend, viewer, role="viewer")
    run(db, blend, dispatched)
    shot = db.get_one(BlendSnapshot, blend.current_snapshot_id)
    assert str(row.id) not in str(shot.participants)
    assert not {f"t:{t.id}" for t in jazz.all} & set(keys(entries(db, blend)))


def test_the_person_is_never_stored_by_name(db: Session, duo: dict[str, Any], dispatched: Dispatched) -> None:
    job = run(db, duo["blend"], dispatched, actor=duo["ana"])
    shot = db.get_one(BlendSnapshot, duo["blend"].current_snapshot_id)
    stored = f"{shot.participants} {shot.coverage} {shot.counts} {shot.config} {shot.warnings} {job.result} {job.progress}"
    stored += " ".join(str(r.sources) for r in entries(db, duo["blend"]))
    for user in (duo["ana"], duo["ben"]):
        assert str(user.id) not in stored and not re.search(rf"\b{user.username}\b", stored, re.IGNORECASE)
