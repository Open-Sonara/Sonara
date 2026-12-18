"""The Blend Time Machine: the playlist on a day (``history.at``) and reconstructions of music from before
(``reconstruct``); decisions §10.5, §57.21, §57.39 (no history, Time Machine off), §57.40."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import BlendAppearance, BlendEntry, BlendJob, BlendSnapshot, TimeMachineExclusion, User
from sonara.services.blend import appearances, history, reconstruct, snapshots
from sonara.services.timemachine import preferences
from tests import blend_experience_helpers as x
from tests import blend_helpers as h

pytestmark = pytest.mark.integration


def _titles(db: Session, snapshot: BlendSnapshot) -> list[str]:
    rows = select(BlendEntry).where(BlendEntry.snapshot_id == snapshot.id).order_by(BlendEntry.position)
    return [str(e.title) for e in db.scalars(rows)]


# --- what it was on a day ---------------------------------------------------------------------------------------------


@pytest.fixture
def duo(db: Session) -> SimpleNamespace:
    """A Blend of 100 days: one playlist from day -90 to -50 (a track of it taken out on day -70), another from then on."""
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    blend = x.make_blend(db, ana, ben, age=100)
    a, b = h.member(db, blend, ana), h.member(db, blend, ben)
    one, two, three = (h.song(db, t) for t in ("One", "Two", "Three"))
    first = h.snapshot(db, blend, [h.entry(one, members=[a]), h.entry(two, members=[b])], at=x.days_ago(90))
    taken = db.scalar(select(BlendEntry).where(BlendEntry.track_id == two.id))
    assert taken is not None
    taken.removed_at = x.days_ago(70)
    db.commit()
    second = h.snapshot(
        db, blend, [h.entry(three, members=[a, b]), h.entry(one, members=[a])], at=x.days_ago(50)
    )
    return SimpleNamespace(db=db, blend=blend, ana=ana, ben=ben, a=a, b=b, one=one, two=two, three=three,
                           first=first, second=second)  # fmt: skip


def _at(t: SimpleNamespace, ago: int, viewer: User | None = None) -> dict[str, Any]:
    return history.at(t.db, t.blend, viewer or t.ana, x.days_ago(ago).date())


def test_the_playlist_of_a_day(duo: SimpleNamespace, db: Session) -> None:
    t = duo
    for ago, basis, found, days in (
        (95, "nearest", ["One", "Two"], 5), (90, "snapshot", ["One", "Two"], 0), (80, "snapshot", ["One", "Two"], 0),
        (70, "snapshot", ["One"], 0), (60, "snapshot", ["One"], 0), (50, "snapshot", ["Three", "One"], 0),
        (0, "snapshot", ["Three", "One"], 0),
    ):  # fmt: skip
        out = _at(t, ago)
        assert (out["basis"], x.titles(out), out["days_away"]) == (basis, found, days), ago
        assert out["snapshot"]["id"] == str((t.second if ago <= 50 else t.first).id)
    with pytest.raises(NotFound) as error:
        _at(t, 101)
    assert "reconstruct" in str(error.value)
    with pytest.raises(ValidationFailed):
        _at(t, -1)


def test_old_playlists_are_known_after_their_snapshot_is_gone(duo: SimpleNamespace, db: Session) -> None:
    t = duo
    appearances.absorb(db, t.blend)
    db.delete(t.first)
    db.commit()
    out = _at(t, 80)
    assert out["basis"] == "record" and out["snapshot"] is None
    assert set(x.titles(out)) == {"One", "Two"} and "order and reasons" in out["note"]
    assert x.titles(_at(t, 60)) == ["One"]
    assert _at(t, 95)["basis"] == "nearest" and _at(t, 95)["snapshot"]["id"] == str(t.second.id)
    for row in db.scalars(select(BlendAppearance)).all():
        db.delete(row)
    db.commit()
    assert (_at(t, 80)["basis"], _at(t, 80)["days_away"]) == ("nearest", 30)


def test_a_day_of_a_blend_without_a_playlist(db: Session) -> None:
    ana = h.make_user(db, "ana")
    blend = x.make_blend(db, ana, age=10)
    out = history.at(db, blend, ana, x.days_ago(3).date())
    assert out["basis"] is None and out["items"] == [] and out["note"] == "This Blend has no playlist yet."


def test_a_day_for_a_restricted_viewer_and_about_unnamed_people(duo: SimpleNamespace, db: Session) -> None:
    t = duo
    kid = x.restricted(db, "kid")
    h.join(db, t.blend, kid)
    t.one.explicit = True
    db.commit()
    out = _at(t, 80, kid)
    assert (
        x.titles(out) == ["Two"] and out["hidden"] == 1 and "One of" in str(out) and "'One'" not in str(out)
    )
    h.share(db, t.blend, t.ben, anonymous=True)
    assert "Ben" not in str(_at(t, 80)) and str(t.b.id) not in str(_at(t, 80)["items"])


# --- reconstructions --------------------------------------------------------------------------------------------------

SUMMER = datetime(2019, 7, 1, 12, tzinfo=UTC)


@pytest.fixture
def then(db: Session) -> SimpleNamespace:
    """Ana, Ben and Cleo made a Blend 100 days ago. In 2019 Ana and Ben both played "Ours", and each something of their
    own."""
    ana, ben, cleo = (h.make_user(db, n) for n in ("ana", "ben", "cleo"))
    blend = x.make_blend(db, ana, ben, cleo, age=100)
    a, b, c = (h.member(db, blend, u) for u in (ana, ben, cleo))
    songs = {t: h.song(db, t, artist=f"{t} Band") for t in ("Ours", "Once", "Anas", "Bens", "Cleos")}
    for user, title, n in ((ana, "Ours", 12), (ben, "Ours", 8), (ana, "Once", 1), (ben, "Once", 4), (ana, "Anas", 9),
                           (ben, "Bens", 7)):  # fmt: skip
        x.play(db, user, songs[title], SUMMER + timedelta(days=n), n)
    x.play(db, cleo, songs["Cleos"], x.days_ago(20), 5)
    for user in (ana, ben, cleo):
        h.rebuild_now(db, user)
    return SimpleNamespace(
        db=db, blend=blend, ana=ana, ben=ben, cleo=cleo, a=a, b=b, c=c, songs=songs, spec="season:2019-summer"
    )


def _make(t: SimpleNamespace, focus: str = "shared", spec: str | None = None, limit: int = 50) -> BlendJob:
    job, _ = reconstruct.start(t.db, t.blend, spec or t.spec, focus, limit, user=t.ana)
    return x.finish(t.db, job)


def _failed(t: SimpleNamespace, focus: str = "shared", spec: str | None = None) -> str:
    """The code a reconstruction fails with."""
    job = _make(t, focus, spec)
    assert job.status == "failed" and job.error
    return str(job.result["code"])


def _made(
    t: SimpleNamespace, focus: str = "shared", spec: str | None = None, limit: int = 50
) -> BlendSnapshot:
    job = _make(t, focus, spec, limit)
    assert job.status == "completed", job.error
    found = t.db.get(BlendSnapshot, uuid.UUID(job.result["snapshot_id"]))
    assert found is not None
    return found


def test_a_reconstruction_says_what_it_is(then: SimpleNamespace, db: Session) -> None:
    t = then
    with h.recorded_signals() as seen:
        made = _made(t)
    assert made.kind == "reconstructed" and made.current_from is None and t.blend.current_snapshot_id is None
    assert made.title == "Shared favorites: Summer 2019"
    assert (
        made.period["note"] == reconstruct.NOTE == "Reconstructed from listening history, not a past playlist"
    )
    assert (made.period["first_day"], made.period["last_day"], made.period["focus"]) == ("2019-06-01", "2019-08-31", "shared")  # fmt: skip
    assert made.coverage["participants"] == 2 and made.coverage["of"] == 3 and made.coverage["none"] == 1
    shown = snapshots.head(t.blend, made)["coverage"]  # what the list and the snapshot say: counts, never who
    assert set(shown) == {"participants", "of", "sufficient", "partial", "none"}
    read = shown["sufficient"] + shown["partial"]
    assert (shown["participants"], shown["of"], read, shown["none"]) == (2, 3, 2, 1)
    assert _titles(db, made) == ["Ours"]
    entry = db.scalars(select(BlendEntry).where(BlendEntry.snapshot_id == made.id)).one()
    assert entry.reason == "nostalgia" and entry.sources["year"] == 2019
    assert set(entry.sources["members"]) == {str(t.a.id), str(t.b.id)}
    assert [s.kind for s in seen.of("snapshot_created")] == ["reconstructed"]
    assert db.scalar(select(BlendAppearance.id)) is None  # it never was the playlist


def test_what_it_can_look_for(then: SimpleNamespace, db: Session) -> None:
    t = then
    assert _titles(db, _made(t, "together")) == ["Ours", "Once"]
    enjoyed = _made(t, "enjoyed")
    assert _titles(db, enjoyed)[0] == "Ours" and set(_titles(db, enjoyed)) == {"Ours", "Anas", "Bens", "Once"}
    assert "Cleos" not in _titles(db, enjoyed)  # that isn't from then, and nothing is filled in
    assert _titles(db, _made(t, "enjoyed", limit=2))[0] == "Ours"
    assert _titles(db, _made(t, "forgotten")) == ["Ours"]
    x.play(db, t.ben, t.songs["Ours"], x.days_ago(3))
    h.rebuild_now(db, t.ben)
    assert _failed(t, "forgotten") == "nothing_found_then"
    with pytest.raises(ValidationFailed):
        reconstruct.start(db, t.blend, "ago:1m", "forgotten", 50, user=t.ana)


@pytest.mark.parametrize("switch", ["history", "historical", "tracks"])
def test_only_people_who_allow_it(then: SimpleNamespace, db: Session, switch: str) -> None:
    t = then
    h.share(db, t.blend, t.ben, **{switch: False})
    assert _failed(t) == "too_few_people"
    made = _made(t, "enjoyed")
    assert set(_titles(db, made)) == {"Ours", "Anas"}
    assert all(e.sources["members"] == [str(t.a.id)] for e in db.scalars(select(BlendEntry)))


def test_nothing_before_the_day_somebody_chose(then: SimpleNamespace, db: Session) -> None:
    t = then
    t.b.history_from = date(2020, 1, 1)
    db.commit()
    assert _failed(t) == "too_few_people"
    t.b.history_from = date(2019, 7, 9)  # some of it: four plays of "Once" are before
    db.commit()
    made = _made(t, "together")
    assert _titles(db, made) == ["Ours"] and made.coverage["partial"] >= 1


def test_people_without_time_machine(then: SimpleNamespace, db: Session) -> None:
    """Only their last twelve months are known, which is said and not filled in."""
    t = then
    preferences.update(db, t.ben, {"enabled": False})
    db.commit()
    assert _failed(t) == "too_few_people"
    for user in (t.ana, t.ben):
        x.play(db, user, t.songs["Bens"], x.days_ago(40), 6)
    h.rebuild_now(db, t.ana)
    made = _made(t, "shared", f"range:2019-01-01..{x.days_ago(30).date()}")
    assert _titles(db, made) == ["Bens"]
    assert made.warnings == [{"code": "time_machine_off"}] and made.coverage["partial"] >= 1


def test_a_time_nobodys_history_covers(then: SimpleNamespace, db: Session) -> None:
    t = then
    assert _failed(t, spec="year:2012") == "no_history_then"
    assert db.scalar(select(BlendSnapshot.id)) is None


def test_exclusions_and_private_sessions(then: SimpleNamespace, db: Session) -> None:
    t = then
    db.add(TimeMachineExclusion(user_id=t.ben.id, kind="track", ref_id=t.songs["Ours"].id))
    db.commit()
    h.rebuild_now(db, t.ben)
    assert _titles(db, _made(t, "together")) == ["Once"]
    start = SUMMER + timedelta(days=4) - timedelta(hours=1)
    h.private_session(db, t.ben, start, start + timedelta(hours=10))
    assert _failed(t, "together") == "nothing_found_then"
    h.share(db, t.blend, t.ben, private_sessions=True)
    assert _titles(db, _made(t, "together")) == ["Once"]


def test_the_same_one_again_replaces_it_and_old_ones_go(
    then: SimpleNamespace, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    t = then
    first = _made(t).id
    second = _made(t)
    assert [s.id for s in db.scalars(select(BlendSnapshot))] == [second.id] and second.id != first
    monkeypatch.setattr(reconstruct, "KEPT", 2)
    second.keep = True
    db.commit()
    for focus in ("together", "enjoyed", "forgotten"):
        _made(t, focus)
    left = {s.period["focus"] for s in db.scalars(select(BlendSnapshot))}
    assert left == {"shared", "enjoyed", "forgotten"}  # the kept one, and the latest two


def test_whoever_withdraws_is_taken_out_of_them(then: SimpleNamespace, db: Session) -> None:
    t = then
    shared, enjoyed = _made(t), _made(t, "enjoyed")
    x.change(db, t.blend, t.ben, historical=False)
    db.expire_all()
    assert db.get(BlendSnapshot, shared.id) is None  # what two shared needs two
    left = _titles(db, enjoyed)
    assert left == ["Anas"]
    assert str(t.b.id) not in str([e.sources for e in db.scalars(select(BlendEntry))])
    assert enjoyed.counts["tracks"] == 1 and len(enjoyed.participants) == 1
    # Ben still takes part, but his listening isn't in it anymore: nor in how much of that time it covers
    covered = snapshots.head(t.blend, enjoyed)["coverage"]
    read = covered["sufficient"] + covered["partial"]
    assert (covered["participants"], covered["of"], read, covered["none"]) == (1, 3, 1, 1)
    x.gone(db, t.blend, t.cleo)
    db.expire_all()
    assert snapshots.head(t.blend, enjoyed)["coverage"] == {**covered, "of": 2, "none": 0}
    x.gone(db, t.blend, t.ana)
    db.expire_all()
    assert db.scalar(select(BlendSnapshot.id)) is None


def test_somebody_withdraws_while_it_is_made(
    then: SimpleNamespace, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    t = then
    listen = reconstruct._listen
    seen = []

    def slowly(session: Session, member: Any, user: User, found: Any) -> Any:
        out = listen(session, member, user, found)
        seen.append(user.id)
        if len(seen) == 1:  # Ana's history was read; she, and Cleo before anybody looked, take it back
            h.share(db, t.blend, t.ana, historical=False)
            h.share(db, t.blend, t.cleo, historical=False)
        return out

    monkeypatch.setattr(reconstruct, "_listen", slowly)
    made = _made(t, "enjoyed")
    assert seen == [t.ana.id, t.ben.id]
    assert "Anas" not in _titles(db, made) and [p["member_id"] for p in made.participants] == [str(t.b.id)]


def test_deleting_ones_history_takes_it_out(then: SimpleNamespace, db: Session) -> None:
    from sonara.services.blend import withdrawn

    t = then
    made = _made(t, "enjoyed")
    withdrawn.history_deleted(db, t.ben.id)
    db.commit()
    db.expire_all()
    assert _titles(db, made) == ["Anas"]


def test_around_the_day_it_was_made(db: Session) -> None:
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    blend = x.make_blend(db, ana, ben, age=100)
    song = h.song(db, "Back then")
    for user in (ana, ben):
        x.play(db, user, song, x.days_ago(110), 4)
        h.rebuild_now(db, user)
    t = SimpleNamespace(db=db, blend=blend, ana=ana)
    made = _made(t, spec="created")
    assert made.title == "Shared favorites: When this Blend was created" and _titles(db, made) == [
        "Back then"
    ]
    assert made.period["spec"] == "created"
    assert (utcnow().date() - date.fromisoformat(made.period["first_day"])).days in (129, 130, 131)
