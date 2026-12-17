"""Sonara Blend (Phase 42): keeping taste profiles up to date (decisions §6.1): which are built, when, what makes one out of
date, and that deleted listening never comes back."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import BlendJob, BlendTasteProfile, TimeMachineState, User
from sonara.services.blend import taste, tick
from sonara.services.blend.taste import build, compatibility, gate, profile
from sonara.services.blend.taste.document import TasteProfile
from tests import blend_helpers as h
from tests import timemachine_helpers as tm
from tests.blend_taste_helpers import Dispatched, ensure, people_are_read_again, points, rows

PLAIN = (None, False)


@pytest.fixture(autouse=True)
def _read_again(monkeypatch: pytest.MonkeyPatch) -> None:
    people_are_read_again(monkeypatch)


def _duo(db: Session, *, plays: int = 60) -> tuple[Any, User, User, Any]:
    """Ana and Ben in a Blend; Ana played one track."""
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    track = h.song(db, "One", artist="Ada")
    h.plays(db, ana, track, plays)
    return h.make_blend(db, ana, ben), ana, ben, track


# --- what is built --------------------------------------------------------------------------------------------------


def test_the_job_builds_what_the_switches_need(db: Session, dispatched: Dispatched) -> None:
    blend, ana, ben, _ = _duo(db)
    h.run_jobs_inline(dispatched)
    h.store_profile(db, ben, stale=True)
    h.store_profile(db, ana, stale=True)
    assert profile.ensure(db, [ana.id, ben.id]) == 2
    assert profile.ensure(db, [ana.id]) == 1
    db.commit()
    active = select(BlendJob).where(BlendJob.kind == "profile", BlendJob.status == "queued")
    assert len(db.scalars(active).all()) == 2  # one each, however often they're asked for
    assert "failed" not in h.run_jobs_inline(dispatched)
    assert set(rows(db, ana)) == {PLAIN} and rows(db, ana)[PLAIN].status == "ready"
    assert profile.ensure(db, [ana.id, ben.id]) == 0

    # another start day is another profile; the old one goes once nothing reads it
    since = utcnow().date() - timedelta(days=10)
    h.member(db, blend, ana).history_from = since
    db.commit()
    h.share(db, blend, ana, private_sessions=True)
    me = h.member(db, blend, ana).id
    seen = gate.for_blend(db, blend, purpose="generation")[me]
    assert seen.missing and seen.profile.empty  # never the full one instead
    ensure(db, dispatched, ana)
    assert rows(db, ana)[(since, True)].status == "ready"
    assert not gate.for_blend(db, blend, purpose="generation")[me].missing
    profile.prune(db, utcnow() + profile.OWN_KEPT + timedelta(minutes=1))
    assert set(rows(db, ana)) == {(since, True)}


def test_nothing_is_built_for_people_who_share_nothing(db: Session, dispatched: Dispatched) -> None:
    ana, ben, cleo = (h.make_user(db, n) for n in ("ana", "ben", "cleo"))
    blend = h.make_blend(db, ana, ben)
    h.join(db, blend, cleo, role="viewer")
    h.share(db, blend, ben, artists=False, tracks=False, genres=False)
    for job in db.scalars(select(BlendJob)):
        db.delete(job)
    db.commit()
    dispatched.clear()
    assert profile.ensure(db, [ben.id, cleo.id]) == 0 and not dispatched
    assert profile.refresh(db, utcnow()) == 1  # ana
    db.commit()
    h.run_jobs_inline(dispatched)
    assert rows(db, ben) == {} and rows(db, cleo) == {} and set(rows(db, ana)) == {PLAIN}


def test_joining_builds_the_profile_and_compares(db: Session, dispatched: Dispatched) -> None:
    """Nothing is read before someone is in it; from then on it happens by itself."""
    from sonara.services.blend import signals

    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    h.plays(db, ben, h.song(db, "One"), 60)
    blend = h.make_blend(db, ana)
    h.run_jobs_inline(dispatched)
    assert rows(db, ben) == {}
    member = h.join(db, blend, ben)
    signals.send(db, blend, "member_joined", member_id=member.id, participants=2)
    db.commit()
    kinds = {j.kind for j in db.scalars(select(BlendJob).where(BlendJob.status == "queued"))}
    assert kinds == {"profile", "compatibility"}
    h.run_jobs_inline(dispatched)
    assert rows(db, ben)[PLAIN].plays == 60


def test_only_what_changed_is_built_again(
    db: Session, dispatched: Dispatched, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, ana, ben, _ = _duo(db)
    two = h.song(db, "Two")
    ensure(db, dispatched, ana, ben)
    builds: list[uuid.UUID] = []
    real = build.build

    def count(db_: Session, user: User, **kw: Any) -> TasteProfile:
        builds.append(user.id)
        return real(db_, user, **kw)

    monkeypatch.setattr(build, "build", count)
    assert profile.refresh(db, utcnow()) == 0
    # marked stale, and nothing changed after all: looked at, not built
    taste.mark_stale(db, ana.id)
    db.commit()
    assert rows(db, ana)[PLAIN].stale_since is not None
    assert profile.refresh(db, utcnow()) == 0 and rows(db, ana)[PLAIN].stale_since is None

    h.like(db, ana, two)  # within the hour
    assert profile.refresh(db, utcnow()) == 1
    db.commit()
    h.run_jobs_inline(dispatched)
    assert builds == [ana.id]

    h.plays(db, ana, two, 3, days_ago=1)  # new plays alone: not more often than every six hours
    assert profile.refresh(db, utcnow()) == 0
    assert profile.refresh(db, utcnow() + profile.PLAYS_AGAIN + timedelta(minutes=1)) >= 1


def test_what_modules_know_counts_and_is_noticed_once(
    db: Session, dispatched: Dispatched, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Modules are asked by the job only; the hourly check compares with what they knew then."""
    from sqlalchemy import text

    from sonara.services.blend.extensions import Answer

    _, ana, _, _ = _duo(db)
    ensure(db, dispatched, ana)
    plain = rows(db, ana)[PLAIN]
    before, built_at, confidence = dict(plain.data or {}), plain.built_at, plain.confidence
    jazz = h.genre(db, "Jazz")
    bebop, zed = h.genre(db, "Bebop thing", jazz), h.make_artist(db, "Zed")
    db.commit()
    knows: list[Answer] = [Answer("m:p", "Elsewhere", {"artists": {str(zed.id): 1.0}, "genres": {str(bebop.id): 1.0},
                                                       "decades": {"1950": 1.0}, "languages": {"fr": 1.0}, "moods": {"calm": 1.0}}),
                           Answer("n:p", "Broken", warning="module_failed:n:p")]  # fmt: skip
    calm: list[bool] = []

    def ask(session: Session, _: User) -> build.Given:
        calm.append(session.scalar(text("SELECT pg_current_xact_id_if_assigned() IS NULL")) is True)
        return build.from_modules(knows)

    monkeypatch.setattr(profile, "asked_modules", ask)
    taste.mark_stale(db, ana.id)
    ensure(db, dispatched, ana)
    row = rows(db, ana)[PLAIN]
    found = TasteProfile.from_json(row.data or {})
    assert calm == [True] and row.built_at != built_at and row.confidence == confidence
    assert found.chosen.of("artists") == {str(zed.id): 1.0} and found.chosen.of("genres") == {
        str(jazz.id): 1.0
    }
    assert found.chosen.of("subgenres") == {str(bebop.id): 1.0} and found.chosen.of("moods") == {"calm": 1.0}
    assert found.chosen.of("decades") == {"1950": 1.0} and found.chosen.of("languages") == {"fr": 1.0}
    assert found.window("now").of("artists") == TasteProfile.from_json(before).window("now").of("artists")
    assert "module_failed" not in str(row.data)  # other participants see a profile's warnings

    assert profile.refresh(db, utcnow()) == 0  # asks nobody and finds nothing to do
    built_at = row.built_at
    taste.mark_stale(db, ana.id)
    ensure(db, dispatched, ana)
    assert rows(db, ana)[PLAIN].built_at == built_at  # the same answer: nothing to build
    knows.clear()
    taste.mark_stale(db, ana.id)
    ensure(db, dispatched, ana)
    assert TasteProfile.from_json(rows(db, ana)[PLAIN].data or {}).chosen.of("artists") == {}


def test_the_hourly_steps_are_registered() -> None:
    from sonara.services.blend import jobs

    jobs.load_modules()
    steps = tick.steps()
    assert steps.index("taste.refresh") < steps.index("taste.compatibility") < steps.index("taste.unused")


def test_while_it_is_built_again_the_last_one_is_used(db: Session, dispatched: Dispatched) -> None:
    blend, ana, ben, _ = _duo(db)
    ensure(db, dispatched, ana, ben)
    taste.mark_stale(db, ana.id)
    db.commit()
    seen = taste.for_blend(db, blend, purpose="generation")[h.member(db, blend, ana).id]
    assert seen.stale and seen.warnings == ("stale_profile",) and not seen.profile.empty


def test_nothing_is_built_while_blend_is_off(db: Session, dispatched: Dispatched) -> None:
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    blend = h.make_blend(db, ana, ben)
    for job in db.scalars(select(BlendJob)):
        db.delete(job)
    h.set_settings(db, enabled=False)
    dispatched.clear()
    assert profile.ensure(db, [ana.id]) == 1
    compatibility.request(db, blend.id)
    db.commit()
    assert not dispatched


# --- failures -------------------------------------------------------------------------------------------------------


def test_a_failed_build_keeps_the_old_profile_and_isnt_waited_for(
    db: Session, dispatched: Dispatched, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, ana, ben, _ = _duo(db)
    ensure(db, dispatched, ana, ben)
    before = rows(db, ana)[PLAIN].data

    def fail(*args: Any, **kwargs: Any) -> TasteProfile:
        raise RuntimeError("a detail nobody should see")

    monkeypatch.setattr(build, "build", fail)
    h.like(db, ana, h.song(db, "Two"))
    taste.mark_stale(db, ana.id)
    assert profile.ensure(db, [ana.id]) == 1
    db.commit()
    assert h.run_jobs_inline(dispatched)[0] == "waiting"  # it's tried again later
    row = rows(db, ana)[PLAIN]
    assert row.status == "failed" and row.data == before and row.error == "RuntimeError"
    assert profile.ensure(db, [ana.id]) == 0  # nobody waits for it
    assert profile.refresh(db, utcnow()) == 0


def test_asking_again_while_it_runs_isnt_lost(
    db: Session, dispatched: Dispatched, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara.db.session import session_scope

    _, ana, ben, _ = _duo(db)
    late = h.song(db, "Late")
    real = build.build
    seen: list[int] = []

    def slow(db_: Session, user: User, **kw: Any) -> TasteProfile:
        found = real(db_, user, **kw)
        if user.id == ana.id:
            seen.append(len(found.likes.tracks))
            if len(seen) == 1:
                with session_scope() as other:
                    h.like(other, user, late)
                    taste.mark_stale(other, ana.id)
                    profile.ensure(other, [ana.id])
        return found

    monkeypatch.setattr(build, "build", slow)
    ensure(db, dispatched, ana, ben)
    assert seen == [0, 1] and rows(db, ana)[PLAIN].stale_since is None


# --- deleted listening ----------------------------------------------------------------------------------------------


def test_deleting_the_history_empties_the_profile_at_once(db: Session, dispatched: Dispatched) -> None:
    from sonara.services import privacy

    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    tracks = [h.song(db, f"Secret {n}", artist=f"Hidden {n}") for n in range(6)]
    for track in tracks:
        h.plays(db, ana, track, 10)
        h.plays(db, ben, track, 10)
    blend = h.make_blend(db, ana, ben)
    ensure(db, dispatched, ana, ben)
    assert str(tracks[0].id) in str([p.categories for p in points(db, blend)])
    privacy.delete_history(db, ana)
    db.commit()
    row = rows(db, ana)[PLAIN]
    assert row.data == {} and row.plays == 0 and row.status == "building"
    assert str(tracks[0].id) not in str([p.categories for p in points(db, blend)])
    assert taste.for_blend(db, blend, purpose="generation")[h.member(db, blend, ana).id].missing
    h.run_jobs_inline(dispatched)
    db.expire_all()
    assert rows(db, ana)[PLAIN].status == "ready" and rows(db, ana)[PLAIN].plays == 0
    assert str(tracks[0].id) not in str([p.categories for p in points(db, blend)])


def test_listening_deleted_while_it_was_read_is_not_kept(
    db: Session, dispatched: Dispatched, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara.db.session import session_scope
    from sonara.services import privacy

    _, ana, ben, track = _duo(db)
    real = build.build
    tries: list[int | None] = []

    def slow(db_: Session, user: User, **kw: Any) -> TasteProfile:
        found = real(db_, user, **kw)
        if user.id == ana.id:
            tries.append(found.basis.plays)
            if len(tries) == 1:
                with session_scope() as other:
                    person = other.get(User, ana.id)
                    assert person is not None
                    privacy._delete_history(other, person, since=None)
        return found

    monkeypatch.setattr(build, "build", slow)
    ensure(db, dispatched, ana, ben)
    assert tries[:2] == [60, 0]
    assert str(track.id) not in str(rows(db, ana)[PLAIN].data)


# --- unused ones ----------------------------------------------------------------------------------------------------


def test_an_account_deleted_while_its_profile_is_built(
    db: Session, dispatched: Dispatched, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara.db.session import session_scope

    _, ana, ben, _ = _duo(db)
    h.run_jobs_inline(dispatched)
    real = build.build

    def meanwhile(*args: Any, **kwargs: Any) -> TasteProfile:
        found = real(*args, **kwargs)
        with session_scope() as other:
            other.execute(delete(User).where(User.id == ben.id))
        return found

    monkeypatch.setattr(build, "build", meanwhile)
    job = profile.rebuild_own(db, ben)
    job_id, ben_id = job.id, ben.id
    db.commit()
    assert "gone" in h.run_jobs_inline(dispatched)
    db.expire_all()
    assert db.get(BlendJob, job_id) is None
    assert not db.scalars(select(BlendTasteProfile).where(BlendTasteProfile.user_id == ben_id)).all()
    assert rows(db, ana)[PLAIN].status == "ready"


def test_unused_profiles_go(db: Session, dispatched: Dispatched) -> None:
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    blend = h.make_blend(db, ana, ben)
    for job in db.scalars(select(BlendJob)):
        db.delete(job)
    db.commit()
    h.store_profile(db, ben)
    assert profile.drop_unused(db, ben.id) == 0
    h.leave(db, blend, ben)
    profile.drop_unused(db, ben.id)
    db.commit()
    assert rows(db, ben) == {}
    # one's own, to look at, stays for a day; any other goes at once
    h.store_profile(db, ben)
    now = utcnow()
    assert profile.prune(db, now) == 0
    assert profile.prune(db, now + profile.OWN_KEPT + timedelta(minutes=1)) == 1
    h.store_profile(db, ben, since=date(2026, 1, 1))
    assert profile.prune(db, now) == 1


# --- what follows ---------------------------------------------------------------------------------------------------


def test_a_taste_that_moved_far_makes_playlists_out_of_date(db: Session, dispatched: Dispatched) -> None:
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    rock = [h.song(db, f"R{n}", artist=f"Rocker {n}", genres=["Rock"]) for n in range(5)]
    jazz = [h.song(db, f"J{n}", artist=f"Jazzer {n}", genres=["Jazz"]) for n in range(5)]
    for track in rock:
        h.plays(db, ana, track, 12)
    made, empty = h.make_blend(db, ana, ben), h.make_blend(db, ana, ben, name="Never generated")
    ensure(db, dispatched, ana, ben)
    h.snapshot(db, made, [h.entry(rock[0])])
    made.dirty_since, made.dirty_reasons = None, []
    empty.dirty_since, empty.dirty_reasons = None, []
    db.commit()

    h.plays(db, ana, rock[0], 2, days_ago=1)
    h.like(db, ana, rock[1])
    taste.mark_stale(db, ana.id)
    ensure(db, dispatched, ana)
    db.refresh(made)
    assert made.dirty_reasons == []  # a little more of the same

    for track in jazz:
        h.plays(db, ana, track, 40)
    h.like(db, ana, jazz[0])
    taste.mark_stale(db, ana.id)
    ensure(db, dispatched, ana)
    db.refresh(made)
    db.refresh(empty)
    assert made.dirty_reasons == ["taste"] and empty.dirty_reasons == []


def test_time_machine_starts_counting_and_the_profile_follows(db: Session, dispatched: Dispatched) -> None:
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    h.plays(db, ana, h.song(db, "Old"), 60, days_ago=800)
    h.plays(db, ana, h.song(db, "New"), 10, days_ago=2)
    h.make_blend(db, ana, ben)
    assert db.get(TimeMachineState, ana.id) is None
    ensure(db, dispatched, ana, ben)
    row = rows(db, ana)[PLAIN]
    assert row.data["basis"]["warnings"] == ["history_counting"] and row.plays == 10
    assert tm.run_jobs_inline(dispatched) == ["completed"]
    h.run_jobs_inline(dispatched)
    db.expire_all()
    row = rows(db, ana)[PLAIN]
    assert row.data["basis"]["warnings"] == [] and row.plays == 70


# --- what marks them out of date ------------------------------------------------------------------------------------


def _likes(db: Session, ana: User, track: Any) -> None:
    from sonara.services import playback

    playback.set_favorite(db, ana, "track", track.id, True)


def _rates(db: Session, ana: User, track: Any) -> None:
    from sonara.services import playback

    playback.set_rating(db, ana, track.id, 5)


def _hides(db: Session, ana: User, track: Any) -> None:
    from sonara.services.discovery import recommend

    recommend.hide(db, ana, "artist", track.display_artists[0].id)


def _tells_discover(db: Session, ana: User, track: Any) -> None:
    from sonara.services.external_discovery import engine

    engine.feedback(db, ana, subject="genre", key="Jazz", action="hide")


def _prefers_originals(db: Session, ana: User, track: Any) -> None:
    from sonara.services.versions import prefs

    prefs.save(db, ana, {"mode": "prefer_original"})


def _leaves_imports_out(db: Session, ana: User, track: Any) -> None:
    from sonara.services import imported_history

    imported_history.save(db, ana, {"recommendations": False})


def _listens_privately(db: Session, ana: User, track: Any) -> None:
    from sonara.services import now_playing

    now_playing.update_profile(db, ana, {"private_minutes": 60})


def _excludes(db: Session, ana: User, track: Any) -> None:
    from sonara.services.timemachine import exclusions

    exclusions.create(db, ana, {"kind": "track", "id": track.id})


def _turns_time_machine_off(db: Session, ana: User, track: Any) -> None:
    from sonara.services.timemachine import preferences

    preferences.update(db, ana, {"enabled": False})


def _imports(db: Session, ana: User, track: Any) -> None:
    from sonara.services.migrate import history

    day = utcnow().date() - timedelta(days=300)
    history.after_history_change(db, ana.id, track_ids=[track.id], spans=[(day, day)])


def _loses_a_track(db: Session, ana: User, track: Any) -> None:
    from sonara.services.vault import recycle_purge

    recycle_purge.fill_snapshots(db, [track.id])


def _merges(db: Session, ana: User, track: Any) -> None:
    from sonara.services.library import duplicates

    duplicates.merge_track_into(db, track.id, h.song(db, "The other one").id)


@pytest.mark.parametrize(
    "change",
    [_likes, _rates, _hides, _tells_discover, _prefers_originals, _leaves_imports_out, _listens_privately, _excludes,
     _turns_time_machine_off, _imports, _loses_a_track, _merges],
)  # fmt: skip
def test_a_change_marks_the_profile(
    db: Session, dispatched: Dispatched, change: Callable[[Session, User, Any], None]
) -> None:
    _, ana, ben, track = _duo(db)
    ensure(db, dispatched, ana, ben)
    assert rows(db, ana)[PLAIN].stale_since is None
    change(db, ana, track)
    db.commit()
    assert rows(db, ana)[PLAIN].stale_since is not None, change.__name__
    assert rows(db, ben)[PLAIN].stale_since is None
    h.run_jobs_inline(dispatched)
    # and it isn't only marked: what was read before isn't what it rests on now
    assert profile.refresh(db, utcnow()) == 1


def test_a_play_marks_nothing(db: Session, dispatched: Dispatched) -> None:
    """Nothing in the play path (BT17): the hourly step finds new plays."""
    _, ana, ben, track = _duo(db)
    ensure(db, dispatched, ana, ben)
    from sonara.services import playback

    statements: list[str] = []
    from sqlalchemy import event

    def record(conn: Any, cursor: Any, statement: str, *rest: Any) -> None:
        statements.append(statement)

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        playback.record_event(
            db, ana, client_event_id=uuid.uuid4().hex, track_id=track.id, started_at=utcnow(), played_ms=190_000,
            final=True,
        )  # fmt: skip
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert statements and not any("blend_taste" in s for s in statements)


def test_a_mark_changes_nobody_else(db: Session) -> None:
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    h.store_profile(db, ana)
    h.store_profile(db, ben)
    taste.mark_stale(db, ana.id)
    taste.touched(db, [])
    db.commit()
    assert rows(db, ana)[PLAIN].stale_since and rows(db, ben)[PLAIN].stale_since is None
    taste.touched(db, None)
    db.commit()
    assert rows(db, ben)[PLAIN].stale_since is not None
