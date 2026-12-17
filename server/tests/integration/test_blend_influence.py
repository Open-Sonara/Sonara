"""What people found through each other (``influence``): confirmed and inferred apart, only what both sides allow
(decisions §10.2, §57.18, §57.40)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import BlendInfluence, BlendJob, Favorite, User
from sonara.services.blend import influence, tick
from tests import blend_experience_helpers as x
from tests import blend_helpers as h

pytestmark = pytest.mark.integration


@pytest.fixture
def trio(db: Session) -> SimpleNamespace:
    """A Blend of 100 days; its playlist (90 days) has two tracks of Ana's and one of Ben's."""
    ana, ben, cleo = (h.make_user(db, n) for n in ("ana", "ben", "cleo"))
    blend = x.make_blend(db, ana, ben, cleo, age=100)
    a, b, c = (h.member(db, blend, u) for u in (ana, ben, cleo))
    hers, second, his = (
        h.song(db, t, artist=f"{t} Band", genres=["Rock"]) for t in ("Hers", "Second", "His")
    )
    h.snapshot(db, blend, [h.entry(hers, members=[a]), h.entry(second, members=[a]), h.entry(his, members=[b])],
               at=x.days_ago(90))  # fmt: skip
    return SimpleNamespace(
        db=db, blend=blend, ana=ana, ben=ben, cleo=cleo, a=a, b=b, c=c, hers=hers, second=second, his=his
    )


def _look(t: SimpleNamespace) -> None:
    job, _ = influence.start(t.db, t.blend)
    assert x.finish(t.db, job).status == "completed"


def _rows(t: SimpleNamespace) -> set[tuple[str, str, str, str]]:
    """``{(listener, kind, certainty, title or subject)}``."""
    people = {t.a.id: "ana", t.b.id: "ben", t.c.id: "cleo"}
    return {
        (people[r.listener_id], r.kind, r.certainty, r.title or r.subject_key)
        for r in t.db.scalars(select(BlendInfluence))
    }


def _list(t: SimpleNamespace, viewer: User, certainty: str = "confirmed") -> list[dict[str, Any]]:
    return influence.listing(t.db, t.blend, viewer, certainty)[0]


def test_a_first_play_from_the_blend_is_confirmed(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    x.play(db, t.ben, t.hers, x.days_ago(50), 3, blend=t.blend)
    x.play(db, t.ben, t.his, x.days_ago(50), 3, blend=t.blend)  # his own: nobody introduced it
    x.play(db, t.cleo, t.hers, x.days_ago(200))  # known for long
    x.play(db, t.cleo, t.hers, x.days_ago(50), blend=t.blend)
    _look(t)
    assert _rows(t) == {("ben", "first_play", "confirmed", "Hers")}
    row = _list(t, t.ben)[0]
    assert row["text"] == "You first played this from the Blend. It came from Ana."
    assert row["introducers"] == [{"member_id": str(t.a.id), "name": "Ana", "color": t.a.color, "you": False}]
    assert row["subject"]["recording"]["track"]["title"] == "Hers" and row["evidence"] == {"plays": 3}
    assert _list(t, t.cleo)[0]["text"] == "Ben first played this from the Blend. It came from Ana."
    assert _list(t, t.ana)[0]["text"] == "Ben first played this from the Blend. It came from you."
    assert _list(t, t.ben, "inferred") == []


def test_a_first_play_elsewhere_is_only_inferred(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    h.snapshot(
        db, t.blend, [h.entry(t.second, members=[t.a])], at=x.days_ago(60)
    )  # "Hers" is out after 30 days
    x.play(db, t.ben, t.hers, x.days_ago(50), 2)  # 10 days after it left
    x.play(db, t.cleo, t.hers, x.days_ago(20), 2)  # 40 days after: nothing to do with the Blend
    _look(t)
    assert _rows(t) == {("ben", "later_play", "inferred", "Hers")}
    row = _list(t, t.cleo, "inferred")[0]
    assert "may have" in row["text"] and row["certainty"] == "inferred"
    assert row["evidence"]["days_after"] == 40  # since it had come in
    assert _list(t, t.cleo) == []


def test_liking_it_there_and_making_it_a_favorite(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    x.vote(db, t.b, t.hers, "love", at=x.days_ago(40))
    x.vote(db, t.c, t.hers, "like", anonymous=True, at=x.days_ago(40))
    h.like(db, t.ben, t.hers, at=x.days_ago(10))
    h.like(db, t.cleo, t.hers, at=x.days_ago(10))  # nothing says it was found here
    _look(t)
    assert _rows(t) == {("ben", "liked", "confirmed", "Hers"), ("ben", "personal_favorite", "confirmed", "Hers")}  # fmt: skip
    texts = {r["kind"]: r["text"] for r in _list(t, t.ana)}
    assert (
        texts["personal_favorite"]
        == "Ben found this in the Blend through you. Now it's one of their favorites."
    )


def test_a_favorite_after_a_first_play_elsewhere_stays_inferred(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    x.play(db, t.ben, t.hers, x.days_ago(80), 2)
    h.like(db, t.ben, t.hers, at=x.days_ago(10))
    _look(t)
    assert _rows(t) == {("ben", "later_play", "inferred", "Hers"), ("ben", "personal_favorite", "inferred", "Hers")}  # fmt: skip
    assert all("may have" in r["text"] for r in _list(t, t.ana, "inferred"))


def test_what_was_known_before_counts_for_nothing(trio: SimpleNamespace, db: Session) -> None:
    """Liked before, imported without a date, or imported plays without dates: no "first"."""
    from tests.timemachine_helpers import make_source, seed_aggregate

    t = trio
    h.like(db, t.ben, t.hers, at=x.days_ago(200))
    h.like(db, t.cleo, t.hers, at=x.days_ago(20))
    favorite = db.scalar(select(Favorite).where(Favorite.user_id == t.cleo.id))
    assert favorite is not None
    favorite.date_known = False  # an import brought it and can't say since when
    seed_aggregate(db, t.cleo, make_source(db, t.cleo), track=t.second)
    db.commit()
    for user, track in ((t.ben, t.hers), (t.cleo, t.hers), (t.cleo, t.second)):
        x.play(db, user, track, x.days_ago(50), 3, blend=t.blend)
    _look(t)
    assert _rows(t) == set()


def test_first_needs_the_whole_history(trio: SimpleNamespace, db: Session) -> None:
    """Who shares only a part of it can't have a "first" told about them; a like they gave here still is one."""
    t = trio
    for user, tracks in ((t.ben, [t.hers, t.second]), (t.cleo, [t.hers])):
        for track in tracks:
            x.play(db, user, track, x.days_ago(50), 2, blend=t.blend)
    x.vote(db, t.b, t.second)
    h.share(db, t.blend, t.ben, historical=False)
    t.c.history_from = x.days_ago(95).date()
    db.commit()
    _look(t)
    assert _rows(t) == {("ben", "liked", "confirmed", "Second")}


def test_an_import_takes_a_first_play_back(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    x.play(db, t.ben, t.hers, x.days_ago(50), 2, blend=t.blend)
    _look(t)
    assert len(_rows(t)) == 1
    x.play(db, t.ben, t.hers, x.days_ago(900))
    _look(t)
    assert _rows(t) == set()


def test_more_of_an_artist_than_before(trio: SimpleNamespace, db: Session) -> None:
    from sonara.services.blend.taste.document import Window

    t = trio
    band, rock = x.artist(db, "Hers Band"), h.genre(db, "Rock")
    other = x.artist(db, "His Band")
    h.store_profile(db, t.ana, h.make_profile(tracks={t.hers: 0.9}, artists={band: 0.6}, genres={rock: 0.9}))
    grown = h.make_profile(tracks={t.his: 0.9}, artists={other: 1.0})
    grown.windows["now"] = Window(plays=60, listened_ms=1)
    grown.windows["now"].put("artists", {str(band.id): 0.3, str(other.id): 0.7})
    grown.windows["year"] = Window(plays=200, listened_ms=1)
    grown.windows["year"].put("artists", {str(band.id): 0.05, str(other.id): 0.95})
    h.store_profile(db, t.ben, grown)
    _look(t)
    assert _rows(t) == set()  # nothing connects it with the Blend
    x.play(db, t.ben, t.hers, x.days_ago(300))
    x.play(db, t.ben, t.hers, x.days_ago(5), 4, blend=t.blend)
    _look(t)
    assert _rows(t) == {("ben", "artist_growth", "inferred", f"artist:{band.id}")}
    row = _list(t, t.ana, "inferred")[0]
    assert row["subject"]["artist"]["name"] == "Hers Band"
    assert row["evidence"] == {"before": 0.05, "after": 0.3, "plays": 4}
    assert row["text"] == (
        "Ben may have got into Hers Band through you: it's a bigger part of what they play than before."
    )


# --- who may see it ---------------------------------------------------------------------------------------------------


@pytest.fixture
def told(trio: SimpleNamespace) -> SimpleNamespace:
    """Ben found something of Ana's and Cleo something of Ben's; both confirmed."""
    t = trio
    x.play(t.db, t.ben, t.hers, x.days_ago(50), 3, blend=t.blend)
    x.play(t.db, t.cleo, t.his, x.days_ago(45), 2, blend=t.blend)
    _look(t)
    assert len(_rows(t)) == 2
    return t


@pytest.mark.parametrize(
    ("user", "switch", "viewer", "left"),
    [
        ("ben", "statistics", "ana", {"Cleo"}),  # the listener's numbers (what Cleo found through Ben is Cleo's)
        ("ana", "attribution", "ana", {"Cleo"}),
        ("ana", "attribution", "ben", {"Cleo"}),  # what Ben found came from Ana, who isn't named anymore
        ("ben", "tracks", "ana", set()),  # neither what Ben plays nor what came from them
        ("ben", "historical", "ana", {"Cleo"}),  # "first" needs the whole history
        ("ben", "history", "ana", {"Cleo"}),
    ],
)  # fmt: skip
def test_switches_act_when_it_is_read(
    told: SimpleNamespace, db: Session, user: str, switch: str, viewer: str, left: set[str]
) -> None:
    t = told
    h.share(db, t.blend, getattr(t, user), **{switch: False})  # nothing was recalculated
    assert {r["listener"]["name"] for r in _list(t, getattr(t, viewer))} == left


@pytest.mark.parametrize("how", ["leaves", "is removed", "is turned off"])
def test_people_who_are_gone_are_in_nothing(told: SimpleNamespace, db: Session, how: str) -> None:
    t = told
    if how == "is turned off":
        h.deactivate(db, t.ben)
    else:
        x.gone(db, t.blend, t.ben, removed=how == "is removed")
        assert _rows(t) == set()  # also at rest: Cleo's came only from Ben
    for viewer in (t.ana, t.cleo):
        assert _list(t, viewer) == []
        assert influence.contributions(db, t.blend, viewer) == {"people": [], "others": None}


def test_switching_statistics_off_deletes_what_was_found(told: SimpleNamespace, db: Session) -> None:
    t = told
    x.change(db, t.blend, t.ben, statistics=False)
    db.expire_all()
    assert _rows(t) == {("cleo", "first_play", "confirmed", "His")}
    x.change(db, t.blend, t.ben, attribution=False)
    db.expire_all()
    assert _rows(t) == set()


def test_anonymous_listeners_are_a_participant(told: SimpleNamespace, db: Session) -> None:
    t = told
    for name in ("dan", "eve"):
        h.join(db, t.blend, h.make_user(db, name), anonymous=True)
    h.share(db, t.blend, t.ben, anonymous=True)
    rows = _list(t, t.ana)
    assert len(rows) == 1  # what came from Ben isn't told: there would be no source to name
    assert rows[0]["listener"] == {"member_id": None, "name": "A participant", "color": None, "you": False}
    assert rows[0]["text"] == "A participant first played this from the Blend. It came from you."
    assert "Ben" not in str(rows) and str(t.b.id) not in str(rows)


def test_in_a_small_group_an_unnamed_listener_is_not_hinted_at(told: SimpleNamespace, db: Session) -> None:
    t = told
    h.share(db, t.blend, t.ben, anonymous=True)  # the only one without a name
    assert _list(t, t.ana) == []
    # Ben still sees what they found themselves; what Cleo found came from Ben, who isn't a source anymore
    assert [r["listener"]["you"] for r in _list(t, t.ben)] == [True]


def test_a_restricted_viewer_gets_a_count_not_a_title(told: SimpleNamespace, db: Session) -> None:
    t = told
    kid = x.restricted(db, "kid")
    h.join(db, t.blend, kid)
    t.hers.explicit = True
    db.commit()
    rows, hidden, _ = influence.listing(db, t.blend, kid, "confirmed")
    assert [r["subject"]["recording"]["track"]["title"] for r in rows] == ["His"] and hidden == 1
    assert "Hers" not in str(rows)
    assert influence.contributions(db, t.blend, kid)["people"] == [
        {"person": {"member_id": str(t.b.id), "name": "Ben", "color": t.b.color, "you": False},
         "confirmed": 1, "inferred": 0}
    ]  # fmt: skip


def test_contributions_count_what_others_found(told: SimpleNamespace, db: Session) -> None:
    t = told
    out = influence.contributions(db, t.blend, t.ana)
    assert [(r["person"]["name"], r["confirmed"]) for r in out["people"]] == [("You", 1), ("Ben", 1)]
    good = influence.successes(db, t.blend, t.ana)
    assert [(i["track"]["title"], i["plays"]) for i in good["items"]] == [("Hers", 3), ("His", 2)]


def test_pages(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    tracks = [h.song(db, f"N{n}") for n in range(5)]
    h.snapshot(db, t.blend, [h.entry(s, members=[t.a]) for s in tracks], at=x.days_ago(80))
    for n, track in enumerate(tracks):
        x.play(db, t.ben, track, x.days_ago(60 - n // 2), blend=t.blend)
    _look(t)
    seen: list[str] = []
    after = None
    for _ in range(3):
        rows, _, after = influence.listing(db, t.blend, t.ana, "confirmed", limit=2, after=after)
        seen += [r["subject"]["recording"]["track"]["title"] for r in rows]
    assert after is None and sorted(seen) == ["N0", "N1", "N2", "N3", "N4"]


# --- when -------------------------------------------------------------------------------------------------------------


def test_once_a_day_for_blends_with_a_playlist_and_two_people(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    alone = x.make_blend(db, t.ana, age=10)
    h.snapshot(db, alone, [h.entry(t.hers)])
    x.make_blend(db, t.ana, t.ben, age=10)  # no playlist yet
    now = utcnow()
    assert tick.run(now=now, only="influence.due") == {"influence.due": 1}
    job = db.scalars(select(BlendJob).where(BlendJob.kind == "influence")).one()
    assert job.blend_id == t.blend.id
    assert x.finish(db, job).status == "completed"
    assert tick.run(now=now + timedelta(hours=2), only="influence.due") == {"influence.due": 0}
    assert tick.run(now=now + timedelta(hours=23), only="influence.due") == {"influence.due": 1}


def test_nothing_is_open_before_the_first_person(
    trio: SimpleNamespace, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Modules may be asked after the step ``influence`` and before anybody is looked at (``extensions.run`` refuses inside a
    transaction with changes or locks)."""
    t = trio
    allowing = influence.taste.allowing
    seen = []

    def watched(session: Session, *args: Any) -> Any:
        seen.append(x.writing(session))
        return allowing(session, *args)

    monkeypatch.setattr(influence.taste, "allowing", watched)
    _look(t)
    assert seen[0] is False and True in seen  # later the Blend is locked


def test_someone_who_withdraws_while_it_runs(
    trio: SimpleNamespace, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Who may be looked at is asked again for each person, with the Blend locked."""
    t = trio
    for user, track in ((t.ben, t.hers), (t.cleo, t.his)):
        x.play(db, user, track, x.days_ago(50), 2, blend=t.blend)
    look_at: Callable[..., None] = influence._look_at
    seen = []

    def once(session: Session, blend: Any, member: Any, **kwargs: Any) -> None:
        look_at(session, blend, member, **kwargs)
        seen.append(member.id)
        if len(seen) == 1:
            session.commit()
            later = t.cleo if member.id != t.c.id else t.ben
            h.share(db, t.blend, later, statistics=False)

    monkeypatch.setattr(influence, "_look_at", once)
    _look(t)
    assert len(seen) == 2  # of three people
