"""Phase 43 (§58.32): what a Blend's plays say about the group, counted by hand, only from three people on, and without
anybody who turned off what it rests on."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import Track
from sonara.services.blend import group_statistics, influence, ledger, period, statistics
from tests import blend_experience_helpers as x
from tests import blend_helpers as h

pytestmark = pytest.mark.integration

FEW = {"reason": "too_few_people"}


@pytest.fixture
def four(db: Session) -> SimpleNamespace:
    """Ana, Ben, Cleo and Dan in a Blend that is 100 days old. Its playlist has one track of each genre: the first from Ana,
    the next from Ben, and so on."""
    people = [h.make_user(db, n) for n in ("ana", "ben", "cleo", "dan")]
    blend = x.make_blend(db, *people, age=100)
    members = [h.member(db, blend, u) for u in people]
    tracks = {}
    for n, (genre, versions) in enumerate(
        (("Rock", ()), ("Jazz", ("cover",)), ("Folk", ("cover",)), ("Blues", ("live",)))
    ):
        track = tracks[genre] = h.song(
            db, f"{genre} song", artist=f"{genre} Band", genres=[genre], versions=versions
        )
        db.get_one(Track, track.id).versions_checked_at = utcnow()
        members[n].joined_at = x.days_ago(100)
    h.snapshot(
        db,
        blend,
        [h.entry(t, members=[members[n]]) for n, t in enumerate(tracks.values())],
        at=x.days_ago(95),
    )
    db.commit()
    return SimpleNamespace(db=db, blend=blend, people=people, members=members, tracks=tracks, **dict(zip(("ana", "ben", "cleo", "dan"), people, strict=True)))  # fmt: skip


def _group(t: SimpleNamespace, viewer: Any = None, key: str = "all") -> dict[str, Any]:
    found: dict[str, Any] = statistics.of_blend(t.db, t.blend, viewer or t.ana, period.parse(t.blend, key))[
        "group"
    ]
    return found


def _everybody_plays(t: SimpleNamespace, genre: str, days_ago: float, people: int = 4) -> None:
    for user in t.people[:people]:
        x.play(t.db, user, t.tracks[genre], x.days_ago(days_ago), blend=t.blend)


# --- genres -----------------------------------------------------------------------------------------------------------------


def test_genres_month_by_month(four: SimpleNamespace, db: Session) -> None:
    t = four
    _everybody_plays(t, "Rock", 90)
    _everybody_plays(t, "Jazz", 50)
    _everybody_plays(t, "Rock", 50)
    _everybody_plays(t, "Folk", 5, people=2)
    out = _group(t)["genre_exploration"]
    months = [period.month_key(x.days_ago(n).date()) for n in (90, 50, 5)]
    assert len(set(months)) == 3
    assert (out["people"], out["reason"], out["genres"], out["known"]) == (4, None, 3, 1.0)
    assert out["months"] == [
        {"month": months[0], "people": 4, "genres": 1, "new_genres": None},  # at first everything is new
        {"month": months[1], "people": 4, "genres": 2, "new_genres": 1},
        {
            "month": months[2],
            "people": 2,
            "genres": None,
            "new_genres": None,
        },  # two people: it would tell on them
    ]
    # whether a genre is new depends on all the Blend has played, not on where the period begins
    later = _group(t, key=months[1])["genre_exploration"]
    assert later["months"] == [out["months"][1]] and later["genres"] == 2


def test_plays_without_a_known_genre_are_said(four: SimpleNamespace, db: Session) -> None:
    t = four
    bare = h.song(db, "No genre")
    h.snapshot(db, t.blend, [h.entry(bare), h.entry(t.tracks["Rock"])], at=x.days_ago(60))
    _everybody_plays(t, "Rock", 50)
    for user in t.people:
        x.play(db, user, bare, x.days_ago(50), 3, blend=t.blend)
    assert _group(t)["genre_exploration"]["known"] == 0.25  # 4 of 16 plays


# --- recordings -------------------------------------------------------------------------------------------------------------


def test_kinds_of_recordings(four: SimpleNamespace, db: Session) -> None:
    t = four
    _everybody_plays(t, "Jazz", 50)  # a cover, 4 plays
    _everybody_plays(t, "Folk", 49, people=3)  # a cover, 3 plays
    _everybody_plays(t, "Rock", 48)  # nothing special, 4 plays
    x.play(db, t.ana, t.tracks["Blues"], x.days_ago(47), 5, blend=t.blend)  # live, by one person
    out = _group(t)["recording_preferences"]
    assert [(k["id"], k["plays"], k["share"]) for k in out["kinds"]] == [
        ("cover", 7, 0.4375),
        ("none", 4, 0.25),
    ]
    assert out["others"] == {"plays": 5, "share": 0.3125}  # which kind only one of them played isn't said
    assert "live" not in str(out).lower() and out["known"] == 1.0 and out["people"] == 4


# --- the playlist and discoveries -------------------------------------------------------------------------------------------


def test_what_the_playlist_leads_to(four: SimpleNamespace, db: Session) -> None:
    t = four
    _everybody_plays(t, "Rock", 50)
    _everybody_plays(t, "Jazz", 50, people=1)
    _everybody_plays(t, "Folk", 50, people=2)
    out = _group(t)["playlist"]
    # 4 + 1 + 2 of the 16 (four people, four recordings)
    assert out == {"people": 4, "reason": None, "recordings": 4, "played": 3, "played_by_several": 2, "average_share": 0.4375}  # fmt: skip
    assert _group(t, key="30d")["playlist"] == {"people": 0, **FEW}


def test_discoveries_and_how_many_were_kept(four: SimpleNamespace, db: Session) -> None:
    t = four
    # "Rock song" came from Ana: Ben comes back to it, Cleo likes it, Dan plays it once
    x.play(db, t.ben, t.tracks["Rock"], x.days_ago(50), 2, blend=t.blend)
    x.play(db, t.cleo, t.tracks["Rock"], x.days_ago(50), blend=t.blend)
    x.vote(db, t.members[2], t.tracks["Rock"], "like")
    x.play(db, t.dan, t.tracks["Rock"], x.days_ago(50), blend=t.blend)
    x.play(db, t.dan, t.tracks["Jazz"], x.days_ago(20), blend=t.blend)  # from Ben
    x.play(db, t.ana, t.tracks["Rock"], x.days_ago(50), 9, blend=t.blend)  # her own: no discovery
    job, _ = influence.start(db, t.blend)
    assert x.finish(db, job).status == "completed"
    out = _group(t)["discoveries"]
    assert out == {"people": 3, "reason": None, "found": 4, "kept": 2, "success_rate": None, "needs_found": 20,
                   "recordings": 2, "found_by_several": 1}  # fmt: skip
    assert _group(t, key="30d")["discoveries"] == {"people": 1, **FEW}  # only Dan found something lately


def test_a_success_rate_needs_twenty(
    four: SimpleNamespace, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    t = four
    for user in (t.ben, t.cleo, t.dan):
        x.play(db, user, t.tracks["Rock"], x.days_ago(50), 2 if user is t.ben else 1, blend=t.blend)
    job, _ = influence.start(db, t.blend)
    x.finish(db, job)
    assert _group(t)["discoveries"]["success_rate"] is None
    monkeypatch.setattr(group_statistics, "NEEDS_FOUND", 3)
    assert _group(t)["discoveries"]["success_rate"] == 0.3333


# --- who is in it -----------------------------------------------------------------------------------------------------------


def test_how_evenly_everybody_is_in_the_playlist(four: SimpleNamespace, db: Session) -> None:
    t = four
    assert _group(t)["representation"] == {"people": 4, "reason": None, "balance": "even", "equal_share": 0.25, "yours": 0.25}  # fmt: skip
    ana = t.members[0]
    h.snapshot(db, t.blend, [h.entry(h.song(db, f"Hers {n}"), members=[ana]) for n in range(9)]
               + [h.entry(t.tracks["Jazz"], members=[t.members[1]])], at=x.days_ago(3))  # fmt: skip
    out = _group(t)["representation"]
    assert (out["balance"], out["yours"]) == ("uneven", 0.9)
    assert _group(t, t.dan)["representation"]["yours"] == 0.0
    # a number would let three people work out each other's part
    assert not {"evenness", "shares", "people_shares"} & set(out)


def test_milestones_of_the_period(four: SimpleNamespace, db: Session) -> None:
    t = four
    for name, n in (("plays:100", 60), ("months:1", 70)):
        ledger.once(db, t.blend.id, "milestone", name, data={"day": x.days_ago(n).date().isoformat()})
    db.commit()
    assert [m["kind"] for m in _group(t)["milestones"]] == ["plays", "months"]
    assert _group(t, key="65d")["milestones"][0]["text"] == "100 plays from this Blend"
    assert len(_group(t, key="65d")["milestones"]) == 1


# --- small groups, and every switch ------------------------------------------------------------------------------------------


def _play_everything(t: SimpleNamespace, people: int = 4) -> None:
    for n, genre in enumerate(t.tracks):
        _everybody_plays(t, genre, 50 + n, people=people)
    job, _ = influence.start(t.db, t.blend)
    x.finish(t.db, job)


PARTS = ("genre_exploration", "recording_preferences", "playlist", "discoveries")


def test_with_two_people_there_are_no_numbers_and_the_reason_is_said(
    four: SimpleNamespace, db: Session
) -> None:
    t = four
    _play_everything(t, people=2)
    out = _group(t)
    assert out["needs"] == 3
    for part in PARTS:
        assert out[part] == {"people": 2, **FEW}, part
    for user in (t.cleo, t.dan):
        x.gone(db, t.blend, user)
    assert _group(t)["representation"] == {"people": 2, **FEW}


@pytest.mark.parametrize(
    ("switch", "without"),
    [("statistics", {*PARTS, "representation"}), ("history", set(PARTS)), ("genres", {"genre_exploration"}),
     ("tracks", {"recording_preferences", "playlist", "discoveries"}), ("historical", {"discoveries"})],
)  # fmt: skip
def test_turning_a_switch_off_takes_somebody_out_at_once(
    four: SimpleNamespace, db: Session, switch: str, without: set[str]
) -> None:
    t = four
    _play_everything(t)
    before = _group(t)
    assert all(before[part]["people"] == 4 for part in (*PARTS, "representation"))
    h.share(db, t.blend, t.dan, **{switch: False})
    after = _group(t)
    for part in (*PARTS, "representation"):
        assert after[part]["people"] == (3 if part in without else 4), (switch, part)
        assert after[part]["reason"] is None
    h.share(db, t.blend, t.cleo, **{switch: False})
    after = _group(t)
    for part in without:
        assert after[part] == {"people": 2, **FEW}, (switch, part)


def test_discoveries_also_follow_whom_they_came_from(four: SimpleNamespace, db: Session) -> None:
    """What came from somebody who no longer wants their name beside tracks isn't counted as found through them."""
    t = four
    _play_everything(t)
    assert _group(t)["discoveries"]["found"] == 12  # each of four found the three tracks of the others
    h.share(db, t.blend, t.ana, attribution=False)
    assert _group(t)["discoveries"]["found"] == 9


def test_private_sessions_and_what_came_before_joining_stay_out(four: SimpleNamespace, db: Session) -> None:
    from datetime import timedelta

    t = four
    _everybody_plays(t, "Rock", 50)
    h.private_session(db, t.dan, x.days_ago(50) - timedelta(hours=1), x.days_ago(50) + timedelta(hours=1))
    t.members[2].joined_at = x.days_ago(20)
    db.commit()
    assert _group(t)["playlist"] == {"people": 2, **FEW}


def test_nobody_and_nothing_is_named(four: SimpleNamespace, db: Session) -> None:
    t = four
    _play_everything(t)
    said = str(_group(t))
    for word in ("ana", "ben", "cleo", "dan", "Band", "song"):
        assert word not in said
