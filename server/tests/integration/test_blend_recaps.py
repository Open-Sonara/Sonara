"""Blend Rewind (``recaps``, ``recap_cards``): facts are stored per person, cards are made for the viewer from the people who
allow it now (decisions §10.3, §57.20, §57.40)."""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound
from sonara.core.timeutil import utcnow
from sonara.models import BlendDiscovery, BlendJob, BlendRecap, User
from sonara.services.blend import evolution, jobs, period, recap_cards, recaps, signals, tick
from tests import blend_experience_helpers as x
from tests import blend_helpers as h

pytestmark = pytest.mark.integration


@pytest.fixture
def trio(db: Session) -> SimpleNamespace:
    """A Blend of 200 days whose playlist (190 days) is listened to 100 days ago, in one month."""
    ana, ben, cleo = (h.make_user(db, n) for n in ("ana", "ben", "cleo"))
    blend = x.make_blend(db, ana, ben, cleo, age=200)
    a, b, c = (h.member(db, blend, u) for u in (ana, ben, cleo))
    one, two, three = (
        h.song(
            db, f"Track {n}", artist=f"Artist {n}", genres=["Rock" if n < 3 else "Jazz"], album=f"Album {n}"
        )
        for n in (1, 2, 3)
    )
    h.snapshot(db, blend, [h.entry(one, members=[a]), h.entry(two, members=[b]), h.entry(three, "discovery")],
               at=x.days_ago(190))  # fmt: skip
    month = period.month_key(x.days_ago(100).date())
    there = datetime.fromisoformat(f"{month}-10T12:00:00+00:00")  # (always in that month, and over)
    x.play(db, ana, one, there, 4, blend=blend)
    x.play(db, ben, one, there, 3, blend=blend)
    x.play(db, ben, two, there + timedelta(days=1), 2, blend=blend)
    x.play(db, cleo, three, there + timedelta(days=2), 5, blend=blend)
    return SimpleNamespace(
        db=db, blend=blend, ana=ana, ben=ben, cleo=cleo, a=a, b=b, c=c, one=one, two=two, three=three,
        month=month, there=there,
    )  # fmt: skip


def _build(t: SimpleNamespace, kind: str = "month", key: str | None = None) -> BlendRecap:
    recap = recaps.build(t.db, t.blend, kind, key or t.month)
    t.db.commit()
    return recap


def _report(t: SimpleNamespace, viewer: User, kind: str = "month", key: str | None = None) -> dict[str, Any]:
    report, _ = recaps.get(t.db, t.blend, viewer, kind, key or t.month)
    assert report is not None
    return report


def _cards(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {c["type"]: c for c in report["cards"]}


def test_a_month(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    db.add(BlendDiscovery(blend_id=t.blend.id, recording_key=f"t:{t.three.id}", track_id=t.three.id,
                          title="Track 3", source="similar_artists", first_shown_at=t.there))  # fmt: skip
    for member in (t.a, t.c):
        x.vote(db, member, t.two, "love", at=t.there)
    x.vote(db, t.b, t.three, "like", at=t.there)
    recap = _build(t)
    assert recap.finalized
    out = _report(t, t.ana)
    assert out["available"] and out["reason"] is None and out["personality"] is None and out["hidden"] == 0
    assert out["totals"] == {"listening_ms": 14 * 180_000, "plays": 14, "tracks": 3}
    assert out["counted"] == {"participants": 3, "of": 3}
    assert out["period"]["key"] == t.month and out["period"]["tz"] == "UTC"
    cards = _cards(out)
    assert cards["listening_time"]["minutes"] == 42 and cards["listening_time"]["previous_minutes"] is None
    assert cards["variety"] == {"type": "variety", "tracks": 3, "artists": 3, "albums": 3}
    assert cards["top_track"]["track"]["title"] == "Track 1" and cards["top_track"]["plays"] == 7
    assert [r["track"]["title"] for r in cards["top_track"]["runners_up"]] == ["Track 3", "Track 2"]
    assert [(r["track"]["title"], r["listeners"]) for r in cards["blend_shared_tracks"]["tracks"]] == [("Track 1", 2)]  # fmt: skip
    assert cards["top_artist"]["artist"]["name"] == "Artist 1" and cards["top_artist"]["runners_up"] == []
    assert cards["top_genre"]["genre"] == "Rock" and cards["top_genre"]["share"] == round(9 / 14, 3)
    assert [(r["track"]["title"], r["likes"]) for r in cards["blend_discoveries"]["tracks"]] == [
        ("Track 3", 1)
    ]
    assert [(r["track"]["title"], r["likes"], r["from"]) for r in cards["blend_unexpected"]["tracks"]] == [("Track 2", 2, 1)]  # fmt: skip
    assert [(g["genre"]["name"], g["listeners"]) for g in cards["blend_genres_together"]["genres"]] == [("Rock", 2)]  # fmt: skip
    people = cards["blend_contributions"]["people"]
    assert [(r["person"]["name"], r["tracks"]) for r in people] == [("You", 1), ("Ben", 1)]
    assert "blend_forgotten" not in cards and "blend_compatibility" not in cards
    assert recap.data["version"] == 1
    assert "Track" not in str(recap.data) and "Ben" not in str(recap.data)  # ids and numbers only


def test_switching_statistics_off_takes_a_person_out_of_a_finished_recap(
    trio: SimpleNamespace, db: Session
) -> None:
    t = trio
    recap = _build(t)
    h.share(db, t.blend, t.ben, statistics=False)  # (without the signal: reading is what protects)
    out = _report(t, t.ana)
    assert out["totals"]["plays"] == 9 and out["counted"] == {"participants": 2, "of": 3}
    assert "Track 2" not in str(out) and "Ben" not in str(out) and "blend_shared_tracks" not in _cards(out)
    h.share(db, t.blend, t.ben, statistics=True)
    x.change(db, t.blend, t.ben, statistics=False)
    db.refresh(recap)
    assert str(t.b.id) not in str(recap.data)  # and what was stored about them is deleted
    assert str(t.two.id) not in str(recap.data["tracks"])


@pytest.mark.parametrize("removed", [False, True])
def test_people_who_left_are_gone_from_recaps(trio: SimpleNamespace, db: Session, removed: bool) -> None:
    t = trio
    recap = _build(t)
    x.gone(db, t.blend, t.ben, removed=removed)
    db.refresh(recap)
    assert str(t.b.id) not in str(recap.data)
    out = _report(t, t.ana)
    assert (
        out["totals"]["plays"] == 9
        and "Ben" not in str(out)
        and out["counted"] == {"participants": 2, "of": 2}
    )


def test_deactivated_people_are_left_out_while_they_are(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    _build(t)
    h.deactivate(db, t.ben)
    assert _report(t, t.ana)["totals"]["plays"] == 9
    t.ben.is_active = True
    db.commit()
    assert _report(t, t.ana)["totals"]["plays"] == 14


def test_each_card_asks_for_its_own_switch(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    _build(t)
    h.share(db, t.blend, t.ben, tracks=False)
    cards = _cards(_report(t, t.ana))
    assert cards["listening_time"]["minutes"] == 42  # a number
    assert "Track 2" not in str(cards) and cards["top_track"]["plays"] == 5
    assert "blend_shared_tracks" not in cards
    assert cards["blend_genres_together"]["genres"][0]["listeners"] == 2  # Ben still shares genres
    h.share(db, t.blend, t.ben, genres=False)
    assert "blend_genres_together" not in _cards(_report(t, t.ana))


def test_nobody_is_named_who_is_anonymous(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    _build(t)
    h.share(db, t.blend, t.ben, anonymous=True)
    out = _report(t, t.ana)
    people = _cards(out)["blend_contributions"]
    assert x.names(people["people"]) == ["You"] and people["others"]["tracks"] == 1
    assert "Ben" not in str(out) and str(t.b.id) not in str(out)
    assert out["totals"]["plays"] == 14


def test_a_restricted_viewer(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    kid = x.restricted(db, "kid")
    h.join(db, t.blend, kid)
    t.one.explicit = True
    db.commit()
    _build(t)
    out = _report(t, kid)
    assert "Track 1" not in str(out) and out["hidden"] == 1
    assert _cards(out)["top_track"]["track"]["title"] == "Track 3"
    assert "Track 1" in str(_report(t, t.ana))


def test_compatibility_and_forgotten_favorites(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    x.scored(db, t.blend, t.a, t.b, 50, x.days_ago(195))
    x.scored(db, t.blend, t.a, t.b, 64, x.days_ago(3))
    _build(t, "lifetime", "all")
    cards = _cards(_report(t, t.ana, "lifetime", "all"))
    assert cards["blend_compatibility"]["change"] == 14
    assert [(r["track"]["title"], r["people"]) for r in cards["blend_forgotten"]["tracks"]] == [
        ("Track 1", 2)
    ]
    assert cards["blend_forgotten"]["tracks"][0]["last_on"] == t.there.date().isoformat()
    x.play(db, t.ana, t.one, x.days_ago(5), blend=t.blend)  # somebody remembered it
    _build(t, "lifetime", "all")
    assert "blend_forgotten" not in _cards(_report(t, t.ana, "lifetime", "all"))


def test_genres_that_became_shared_are_new(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    rock, pop = h.genre(db, "Rock"), h.genre(db, "Pop")
    for user in (t.ana, t.ben):
        h.store_profile(db, user, h.make_profile(genres={(rock if user is t.ana else pop): 1.0}))
    evolution.note_shared(db, t.blend, now=t.there)
    h.store_profile(db, t.ben, h.make_profile(genres={rock: 1.0}))
    evolution.note_shared(db, t.blend, now=t.there)
    _build(t)
    genres = _cards(_report(t, t.ana))["blend_genres_together"]["genres"]
    assert [(g["genre"]["name"], g["new"]) for g in genres] == [("Rock", True)]


def test_the_month_before_is_compared_only_with_the_same_people(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    after = period.month_key((t.there + timedelta(days=30)).date())
    later = t.there + timedelta(days=30)
    for user, track in ((t.ana, t.one), (t.ben, t.two), (t.cleo, t.three)):
        x.play(db, user, track, later, 2, blend=t.blend)
    _build(t)
    _build(t, "month", after)
    assert _cards(_report(t, t.ana, "month", after))["listening_time"]["previous_minutes"] == 42
    h.share(db, t.blend, t.ben, statistics=False)
    assert (
        _cards(_report(t, t.ana, "month", after))["listening_time"]["previous_minutes"] == 27
    )  # both without Ben
    x.gone(db, t.blend, t.cleo)
    assert _cards(_report(t, t.ana, "month", after))["listening_time"]["previous_minutes"] == 12


def test_too_little_listening_says_so(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    month = period.month_key(x.days_ago(190).date())  # there was a playlist, nobody listened to it
    if month == t.month:
        pytest.skip("the two months are one today")
    recaps.build(db, t.blend, "month", month)
    for user in (t.ana, t.ben, t.cleo):
        h.share(db, t.blend, user, statistics=False)
    out = _report(t, t.ana, "month", month)
    assert not out["available"] and "isn't enough" in out["reason"] and out["cards"] == []
    assert out["totals"] == {"listening_ms": 0, "plays": 0, "tracks": 0}


# --- when -------------------------------------------------------------------------------------------------------------


def test_the_tick_finishes_months_and_years_once(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    t.blend.created_at = x.days_ago(500)
    db.commit()
    now = utcnow()
    with h.recorded_signals() as seen:
        assert tick.run(now=now, only="recaps.finish") == {"recaps.finish": 2}
        made = db.scalars(select(BlendJob).where(BlendJob.kind == "recap")).all()
        ended = {p.key for p in period.ended(t.blend, now=now - recaps.SETTLE)}
        assert {j.params["period_key"] for j in made} == ended and len(ended) == 2
        for job in made:
            assert x.finish(db, job).status == "completed"
        assert all(r.finalized for r in db.scalars(select(BlendRecap)))
        assert tick.run(now=now + timedelta(hours=1), only="recaps.finish") == {"recaps.finish": 0}
    ready = {s.period_key for s in seen.of("recap_ready")}
    told = {r.period_key for r in db.scalars(select(BlendRecap)) if r.data["members"]}
    assert ready == told  # a recap nobody listened for isn't announced


def test_the_tick_knows_each_blends_own_midnight(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    first = utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    now = first + timedelta(
        hours=7
    )  # 7 in the morning in UTC; on Kiritimati (+14) it's 21:00, in Honolulu the day before
    for zone, made in (("UTC", 1), ("Pacific/Honolulu", 0), ("Pacific/Kiritimati", 1)):
        blend = x.make_blend(db, t.ana, t.ben, age=60, timezone=zone)
        h.snapshot(db, blend, [h.entry(t.one)], at=x.days_ago(50))
        t.blend.status = "archived"
        db.commit()
        tick.run(now=now, only="recaps.finish")
        made_jobs = db.scalars(
            select(BlendJob).where(BlendJob.blend_id == blend.id, BlendJob.kind == "recap")
        ).all()  # (joining asks for taste jobs too)
        months = [j.params["period_key"] for j in made_jobs if j.params["kind"] == "month"]
        last = period.month_key((first - timedelta(days=1)).date())
        assert months.count(last) == made, zone


def test_the_running_month_is_made_again_after_a_while(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    key = period.month_key(period.day_of(t.blend, utcnow()))
    report, job = recaps.get(db, t.blend, t.ana, "month", key)
    assert report is None and job is not None and job.status == "queued"
    again = recaps.get(db, t.blend, t.ben, "month", key)[1]
    assert again is not None and again.id == job.id
    assert x.finish(db, job).status == "completed"
    report, job = recaps.get(db, t.blend, t.ana, "month", key)
    assert report is not None and not report["finalized"] and job is None
    recap = recaps.stored(db, t.blend, "month", key)
    assert recap is not None
    recap.generated_at = utcnow() - timedelta(hours=7)
    db.commit()
    report, job = recaps.get(db, t.blend, t.ana, "month", key)
    assert report is not None and job is not None  # the old one is shown meanwhile


def test_a_recap_for_a_time_without_the_blend(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    for kind, key in (
        ("month", "2001-01"),
        ("year", "2001"),
        ("month", "2099-01"),
        ("lifetime", "2026"),
        ("x", "all"),
    ):
        with pytest.raises(NotFound):
            recaps.get(db, t.blend, t.ana, kind, key)


def test_listing(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    _build(t)
    rows = recaps.listing(db, t.blend)
    assert rows[-1]["kind"] == "lifetime" and rows[-1]["generated_at"] is None
    assert [r["last_day"] for r in rows[:-1]] == sorted((r["last_day"] for r in rows[:-1]), reverse=True)
    mine = next(r for r in rows if r["period_key"] == t.month)
    assert mine["finished"] and mine["plays"] == 14 and mine["listened_ms"] == 14 * 180_000
    h.share(db, t.blend, t.ben, history=False)
    mine = next(r for r in recaps.listing(db, t.blend) if r["period_key"] == t.month)
    assert mine["plays"] == 9
    assert len({(r["kind"], r["period_key"]) for r in rows}) == len(rows)


def test_a_blend_that_ended_gets_its_lifetime(trio: SimpleNamespace, db: Session) -> None:
    from sonara.services.blend import access

    t = trio
    t.blend.status = "expired"
    signals.send(db, t.blend, "archived", expired=True)
    db.commit()
    job = db.scalars(select(BlendJob).where(BlendJob.kind == "recap")).one()
    assert t.blend.status not in access.OPEN_STATUSES
    with h.recorded_signals() as seen:
        done = x.finish(db, job)
    assert done.status == "completed", done.error
    assert [s.kind for s in seen.of("recap_ready")] == ["lifetime"]
    assert _report(t, t.ana, "lifetime", "all")["totals"]["plays"] == 14


@pytest.mark.parametrize("kind", ["month", "year", "lifetime"])
def test_flow_asks_for_one_with_its_own_key(trio: SimpleNamespace, db: Session, kind: str) -> None:
    """Sonara Flow's "Make a recap" doesn't go through ``recaps.start``: these params and this key are the contract."""
    t = trio
    key = {"month": t.month, "year": t.month[:4], "lifetime": "all"}[kind]
    params = {"kind": kind, "period_key": key}
    job, created = jobs.create_or_get(
        db, "recap", blend_id=t.blend.id, job_key=f"recap:{t.blend.id}:{kind}:{key}", params=params, origin="flow",
        actor_id=t.ana.id,
    )  # fmt: skip
    assert created
    assert recaps.start(db, t.blend, kind, key) == (job, False)  # the website's request is the same job
    done = x.finish(db, job)
    recap = recaps.stored(db, t.blend, kind, key)
    assert done.status == "completed" and recap is not None
    assert done.result == {"recap_id": str(recap.id), **params}


def test_flow_may_ask_for_a_time_without_the_blend(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    job, _ = jobs.create_or_get(
        db, "recap", blend_id=t.blend.id, job_key=f"recap:{t.blend.id}:month:2001-01",
        params={"kind": "month", "period_key": "2001-01"}, origin="flow", actor_id=t.ana.id,
    )  # fmt: skip
    done = x.finish(db, job)
    assert (done.status, done.error) == ("failed", "This Blend didn't exist yet.")  # once, with a reason
    assert recaps.stored(db, t.blend, "month", "2001-01") is None


def test_facts_are_read_without_changes_or_locks(
    trio: SimpleNamespace, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Modules may only be asked then (``extensions.run`` refuses otherwise): before and after reading the facts, until the
    Blend is locked."""
    t = trio
    job, _ = recaps.start(db, t.blend, "month", t.month)
    facts = recaps._facts
    seen = []

    def watched(session: Session, *args: Any) -> dict[str, Any]:
        seen.append(x.writing(session))
        found = facts(session, *args)
        seen.append(x.writing(session))
        return found

    monkeypatch.setattr(recaps, "_facts", watched)
    assert x.finish(db, job).status == "completed"
    assert seen == [False, False]


def test_withdrawing_while_it_is_made(
    trio: SimpleNamespace, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Facts are read without a lock on the Blend; what somebody takes back in the meantime isn't stored."""
    t = trio
    job, _ = recaps.start(db, t.blend, "month", t.month)
    facts = recaps._facts

    def slowly(*args: Any) -> dict[str, Any]:
        found = facts(*args)
        x.change(db, t.blend, t.ben, statistics=False)
        return found

    monkeypatch.setattr(recaps, "_facts", slowly)
    assert x.finish(db, job).status == "completed"
    recap = recaps.stored(db, t.blend, "month", t.month)
    assert recap is not None and str(t.b.id) not in str(recap.data) and str(t.a.id) in str(recap.data)


def test_cards_have_rewinds_names() -> None:
    """Cards Rewind's components draw keep their names; every other one is ours."""
    import inspect

    from sonara.services.rewind import report

    ours = inspect.getsource(recap_cards)
    for kind in ("listening_time", "variety", "top_track", "top_artist", "top_genre"):
        assert f'"type": "{kind}"' in ours and f'"{kind}"' in inspect.getsource(report)
