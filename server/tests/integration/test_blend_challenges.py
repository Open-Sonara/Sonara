"""Challenges of a Blend: six quizzes about its people and music, two goals, and what happens to them when somebody withdraws
(decisions §10.4, §57.19, §57.40)."""

from __future__ import annotations

import random
import uuid
from collections.abc import Iterator
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import BlendArchived, Conflict, Forbidden, NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import BlendChallenge, BlendChallengePlay, User
from sonara.services.blend import access, challenge_questions, challenges, ledger, tick
from sonara.services.blend.challenges import Wanted
from tests import blend_experience_helpers as x
from tests import blend_helpers as h

pytestmark = pytest.mark.integration


@pytest.fixture
def trio(db: Session) -> SimpleNamespace:
    ana, ben, cleo = (h.make_user(db, n) for n in ("ana", "ben", "cleo"))
    blend = x.make_blend(db, ana, ben, cleo, age=100)
    a, b, c = (h.member(db, blend, u) for u in (ana, ben, cleo))
    tracks = [h.song(db, f"Track {n}", artist=f"Artist {n}", genres=["Rock"]) for n in range(6)]
    h.snapshot(db, blend, [h.entry(s, members=[a]) for s in tracks], at=x.days_ago(90))
    return SimpleNamespace(db=db, blend=blend, ana=ana, ben=ben, cleo=cleo, a=a, b=b, c=c, tracks=tracks)


def _create(t: SimpleNamespace, kind: str, user: User | None = None, **wanted: Any) -> BlendChallenge:
    user = user or t.ana
    found = challenges.create(
        t.db, t.blend, user, h.member(t.db, t.blend, user).id, Wanted(kind, **wanted), rng=random.Random(7)
    )
    t.db.commit()
    return found


class _Player:
    """One person playing one quiz through, and everything they were shown."""

    def __init__(self, t: SimpleNamespace, challenge: BlendChallenge, user: User) -> None:
        self.t, self.challenge, self.user = t, challenge, user
        self.member = h.member(t.db, t.blend, user).id
        self.shown: list[dict[str, Any]] = []
        self.results: list[dict[str, Any]] = []
        challenges.start(t.db, t.blend, user, self.member, challenge.id)

    def ask(self, n: int) -> dict[str, Any]:
        question = challenges.ask(self.t.db, self.t.blend, self.user, self.member, self.challenge.id, n)
        self.shown.append(question)
        return question

    def answer(self, n: int, choice: int) -> dict[str, Any]:
        result = challenges.answer(
            self.t.db, self.t.blend, self.user, self.member, self.challenge.id, n, choice
        )
        self.results.append(result)
        return result

    def next(self) -> int | None:
        mine = self.view()["mine"]
        return int(mine["next_question"]) if mine["next_question"] is not None else None

    def view(self) -> dict[str, Any]:
        return challenges.get(self.t.db, self.t.blend, self.user, self.challenge.id)

    def play(self, *, right: bool = True) -> _Player:
        while (n := self.next()) is not None:
            self.ask(n)
            answer = int(self.challenge.questions[n]["answer"])
            count = len(self.challenge.questions[n]["choices"])
            self.answer(n, answer if right else (answer + 1) % count)
        self.t.db.commit()
        return self


def _steps(player: _Player) -> Iterator[tuple[dict[str, Any], dict[str, Any]]]:
    return zip(player.shown, player.results, strict=True)


# --- the six quizzes --------------------------------------------------------------------------------------------------


def test_who_added_it(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    for member, track in ((t.b, 0), (t.b, 1), (t.c, 2), (t.c, 3), (t.a, 4)):
        x.added(db, member, t.tracks[track])
    x.added(db, t.b, t.tracks[5], hide_name=True)
    challenge = _create(t, "who_added", count=10)
    assert len(challenge.questions) == 5  # the one without a name isn't in it
    assert str(t.tracks[5].id) not in str(challenge.questions)
    player = _Player(t, challenge, t.ana).play()
    assert len(player.shown) == 4  # nobody is asked about what they did themselves
    for question, result in _steps(player):
        assert question["prompt"].startswith("Who added “Track ") and "answer" not in question
        assert {c["label"] for c in question["choices"]} == {"You", "Ben", "Cleo"}
        assert result["correct"] and result["explanation"] in ("Ben added it.", "Cleo added it.")
    view = player.view()
    assert view["questions"] == 4 and view["mine"]["correct"] == 4 and view["mine"]["finished_at"]
    assert view["results"][0]["person"]["you"] and view["results"][0]["correct"] == 4


def test_who_plays_it_most(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    artists = [x.artist(db, f"Artist {n}") for n in range(4)]
    loves = {t.ana: (0.7, 0.1, 0.1, 0.1), t.ben: (0.1, 0.7, 0.1, 0.1), t.cleo: (0.1, 0.1, 0.7, 0.1)}
    for user, weights in loves.items():
        h.store_profile(db, user, h.make_profile(artists=dict(zip(artists, weights, strict=True))))
    challenge = _create(t, "who_plays_most", count=10)
    assert len(challenge.questions) == 3  # everyone plays the fourth as much: nobody clearly the most
    player = _Player(t, challenge, t.ben).play()
    assert {r["explanation"] for r in player.results} == {
        "Ana plays Artist 0 the most, by the last 12 months.", "You play Artist 1 the most, by the last 12 months.",
        "Cleo plays Artist 2 the most, by the last 12 months.",
    }  # fmt: skip


def test_who_plays_it_most_needs_comparable_listening(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    artists = [x.artist(db, f"Artist {n}") for n in range(3)]
    for user in (t.ana, t.ben):
        h.store_profile(db, user, h.make_profile(artists=dict.fromkeys(artists, 0.3)))
    with pytest.raises(ValidationFailed) as error:
        _create(t, "who_plays_most")
    assert "at least two people who share their listening" in str(error.value.details)


def test_which_one_do_you_share(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    both = t.tracks[:3]
    h.store_profile(db, t.ana, h.make_profile(tracks=dict.fromkeys(both, 0.9)))
    h.store_profile(db, t.ben, h.make_profile(tracks={both[0]: 0.9}, likes=[both[1]]))
    x.vote(db, t.b, both[2], "love")
    x.vote(db, t.c, t.tracks[4], anonymous=True)  # two may like it: it's in no question
    h.store_profile(db, t.cleo, h.make_profile(tracks={t.tracks[3]: 0.9}))
    more = [h.song(db, f"More {n}", artist=f"Other {n}") for n in range(3)]
    h.snapshot(db, t.blend, [h.entry(s, members=[t.c]) for s in more])
    challenge = _create(t, "shared_favorite")
    assert len(challenge.questions) == 3 and str(t.tracks[4].id) not in str(challenge.questions)
    player = _Player(t, challenge, t.cleo).play()
    assert {r["explanation"] for r in player.results} == {
        f"Ana and Ben like Track {n} — Artist {n}." for n in range(3)
    }  # fmt: skip
    mine = _Player(t, challenge, t.ben).play(right=False)
    assert all(r["explanation"].startswith("You and Ana like ") and not r["correct"] for r in mine.results)


def test_find_the_original(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    for n in range(3):
        h.work(db, f"Work {n}", h.song(db, f"Work {n}", artist="First"), h.song(db, f"Work {n} (Live)", artist="First"),
               h.song(db, f"Work {n}", artist="Cover Band"))  # fmt: skip
    h.work(db, "Lonely", h.song(db, "Lonely", artist="First"))
    challenge = _create(t, "original_recording", count=10)
    assert len(challenge.questions) == 3
    player = _Player(t, challenge, t.ben).play()
    for question, result in _steps(player):
        assert (
            len(question["choices"]) == 3
            and question["prompt"] == "Which of these is the original recording?"
        )
        assert result["explanation"].endswith("— First.") and "(Live)" not in result["explanation"]


def test_will_they_like_it(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    x.vote(db, t.b, t.tracks[0], "love")
    x.vote(db, t.b, t.tracks[1], "dislike")
    x.vote(db, t.c, t.tracks[2], "like")
    x.vote(db, t.c, t.tracks[3], "like", anonymous=True)
    challenge = _create(t, "predict_like")
    assert len(challenge.questions) == 3
    player = _Player(t, challenge, t.ana).play()
    assert {r["explanation"] for r in player.results} == {
        "Ben likes it.",
        "Ben doesn't like it.",
        "Cleo likes it.",
    }
    other = _Player(t, challenge, t.ben).play()
    assert len(other.shown) == 1  # their own two aren't asked
    assert {r["person"]["name"]: r["answered"] for r in other.view()["results"]} == {"You": 1, "Ana": 3}


def test_guess_the_song(trio: SimpleNamespace, db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    from sonara.services.rewind import quiz

    t = trio
    monkeypatch.setattr(quiz, "clips_available", lambda: True)
    challenge = _create(t, "guess_song")
    player = _Player(t, challenge, t.ben)
    n = player.next()
    assert n is not None
    question = player.ask(n)
    assert question["prompt"] == "Which song is this?" and len(question["choices"]) == 4
    url = f"/api/v1/blends/{t.blend.id}/challenges/{challenge.id}/questions/{n}/clip"
    assert question["media"]["clip"]["url"] == url
    assert "track" not in str(question["media"]).lower()  # the clip doesn't say what it is
    monkeypatch.setattr(quiz, "clips_available", lambda: False)
    with pytest.raises(ValidationFailed):
        _create(t, "guess_song")


def test_music_somebody_may_not_see_is_in_no_question(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    kid = x.restricted(db, "kid")
    h.join(db, t.blend, kid)
    for n in (0, 1, 2, 3):
        x.added(db, t.b, t.tracks[n])
    t.tracks[0].explicit = True
    db.commit()
    challenge = _create(t, "who_added", count=10)
    assert len(challenge.questions) == 3 and str(t.tracks[0].id) not in str(challenge.questions)
    t.tracks[1].explicit = True  # found out later
    db.commit()
    player = _Player(t, challenge, kid).play()
    assert "Track 1" not in str(player.shown) and len(player.shown) == 2
    assert len(_Player(t, challenge, t.ana).play().shown) == 3


# --- rules of an attempt ----------------------------------------------------------------------------------------------


@pytest.fixture
def quizzed(trio: SimpleNamespace) -> SimpleNamespace:
    """Ben and Cleo added two tracks each, Ana one; a quiz about all five."""
    for member, track in ((trio.b, 0), (trio.b, 1), (trio.c, 2), (trio.c, 3), (trio.a, 4)):
        x.added(trio.db, member, trio.tracks[track])
    trio.challenge = _create(trio, "who_added", count=10)
    return trio


def test_one_attempt_in_order(quizzed: SimpleNamespace, db: Session) -> None:
    t = quizzed
    with pytest.raises(Conflict):  # nobody is in it until they want to be
        challenges.ask(db, t.blend, t.ana, t.a.id, t.challenge.id, 0)
    player = _Player(t, t.challenge, t.ana)
    first = player.next()
    assert first is not None
    player.ask(first)
    with pytest.raises((ValidationFailed, NotFound)):
        player.answer(first, 17)
    result = player.answer(first, int(t.challenge.questions[first]["answer"]))
    assert result["correct"] and not result["finished"] and result["next_question"] == player.next()
    with pytest.raises(Conflict):
        player.answer(first, 0)  # once
    again = player.ask(first)  # reading it again shows the result
    assert again["result"]["correct"] and again["result"]["correct_choice"] == result["correct_choice"]
    player.play(right=False)
    with pytest.raises(NotFound):
        player.ask(99)
    challenges.start(db, t.blend, t.ana, t.a.id, t.challenge.id)  # starting again changes nothing
    db.commit()
    assert len(db.scalars(select(BlendChallengePlay)).all()) == 1
    assert player.view()["mine"]["correct"] == 1 and player.view()["mine"]["answered"] == 4


def test_the_answer_is_never_in_the_question(quizzed: SimpleNamespace, db: Session) -> None:
    player = _Player(quizzed, quizzed.challenge, quizzed.ana)
    n = player.next()
    assert n is not None
    question = player.ask(n)
    assert question["result"] is None and "answer" not in question and "explanation" not in question
    assert str(quizzed.b.id) not in str(question)
    assert "answer" not in challenges.get(db, quizzed.blend, quizzed.ana, quizzed.challenge.id)


def test_closing_and_deleting(quizzed: SimpleNamespace, db: Session) -> None:
    t = quizzed
    made_by_ben = _create(t, "who_added", t.ben)

    def granted(user: User) -> access.Access:
        return access.access_of(t.blend, h.member(db, t.blend, user), user.permission_codes)

    with pytest.raises(Forbidden):
        challenges.close(db, t.blend, made_by_ben.id, granted(t.cleo))
    player = _Player(t, made_by_ben, t.ana)
    challenges.close(db, t.blend, made_by_ben.id, granted(t.ben))
    with pytest.raises(Conflict):
        player.ask(player.view()["questions"] - 1)
    assert player.view()["status"] == "closed" and player.next() is None
    challenges.delete(db, t.blend, made_by_ben.id, granted(t.ana))  # the owner may
    db.commit()
    assert db.get(BlendChallenge, made_by_ben.id) is None
    assert db.scalar(select(BlendChallengePlay.member_id)) is None


def test_an_archived_blend_shows_results_and_asks_nothing(quizzed: SimpleNamespace, db: Session) -> None:
    t = quizzed
    player = _Player(t, t.challenge, t.ana)
    n = player.next()
    assert n is not None
    player.ask(n)
    player.answer(n, 0)
    t.blend.status = "archived"
    db.commit()
    with pytest.raises(BlendArchived):
        player.answer(n + 1, 0)
    assert player.ask(n)["result"] is not None
    assert player.view()["mine"]["answered"] == 1


def test_running_out(quizzed: SimpleNamespace, db: Session) -> None:
    t = quizzed
    short = _create(t, "who_added", days=1)
    assert short.closes_at is not None
    tick.run(now=utcnow() + timedelta(hours=25), only="challenges")
    db.expire_all()
    assert short.status == "closed" and t.challenge.status == "open"
    late = _create(t, "who_added", days=1)
    late.closes_at = utcnow() - timedelta(minutes=1)  # over, before the tick came by
    db.commit()
    granted = access.access_of(t.blend, t.a, t.ana.permission_codes)
    closed, _ = challenges.listing(db, t.blend, t.ana, granted, status="closed")
    assert {c["id"] for c in closed} == {str(short.id), str(late.id)}
    opened, _ = challenges.listing(db, t.blend, t.ana, granted, status="open")
    assert [c["id"] for c in opened] == [str(t.challenge.id)]
    with pytest.raises(Conflict):
        challenges.start(db, t.blend, t.ana, t.a.id, late.id)


def test_limits(quizzed: SimpleNamespace, db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    t = quizzed
    monkeypatch.setattr(challenges, "MOST_OPEN", 1)
    with pytest.raises(Conflict):
        _create(t, "who_added")
    monkeypatch.undo()
    alone = x.make_blend(db, t.ana)
    with pytest.raises(ValidationFailed):
        challenges.create(db, alone, t.ana, h.member(db, alone, t.ana).id, Wanted("like_together"))


# --- somebody withdraws -----------------------------------------------------------------------------------------------


def _left_of(t: SimpleNamespace, viewer: User) -> int | None:
    """How many questions a challenge has left for somebody (None: it's gone)."""
    try:
        return int(challenges.get(t.db, t.blend, viewer, t.challenge.id)["questions"])
    except NotFound:
        return None


@pytest.mark.parametrize("switch", ["statistics", "attribution", "anonymous"])
def test_whoever_withdraws_is_in_no_question(quizzed: SimpleNamespace, db: Session, switch: str) -> None:
    t = quizzed
    off = {"anonymous": True} if switch == "anonymous" else {switch: False}
    h.share(db, t.blend, t.ben, **off)
    # Ben was a choice in every question: at once, without anything being deleted, none is left
    assert _left_of(t, t.ana) is None and db.get(BlendChallenge, t.challenge.id) is not None
    x.change(db, t.blend, t.ben, **off)
    db.expire_all()
    assert db.get(BlendChallenge, t.challenge.id) is None


def test_questions_about_people_who_left_count_for_nobody(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    for n, member in enumerate((t.b, t.b, t.c, t.c)):
        x.vote(db, member, t.tracks[n])
    t.challenge = _create(t, "predict_like")
    ana = _Player(t, t.challenge, t.ana).play()
    cleo = _Player(t, t.challenge, t.cleo).play()
    assert (ana.view()["mine"]["correct"], cleo.view()["mine"]["correct"]) == (4, 2)
    x.gone(db, t.blend, t.cleo)
    db.expire_all()
    view = challenges.get(db, t.blend, t.ana, t.challenge.id)
    assert view["questions"] == 2 and view["mine"]["correct"] == 2 and view["mine"]["answered"] == 2
    assert [r["person"]["name"] for r in view["results"]] == ["You"]
    stored = db.get(BlendChallenge, t.challenge.id)
    assert stored is not None and str(t.c.id) not in str(stored.questions)
    for n, question in enumerate(stored.questions):
        if question.get("void"):
            with pytest.raises(NotFound):
                ana.ask(n)
        else:
            assert "Ben" in ana.ask(n)["prompt"]


def test_an_untrue_question_is_not_asked(quizzed: SimpleNamespace, db: Session) -> None:
    """Somebody takes their track out again: "Who added it?" would tell something that isn't so."""
    from sonara.models import BlendCurated

    t = quizzed
    row = db.scalar(select(BlendCurated).where(BlendCurated.track_id == t.tracks[0].id))
    db.delete(row)
    db.commit()
    assert _left_of(t, t.ana) == 3
    player = _Player(t, t.challenge, t.ana).play()
    assert "Track 0" not in str(player.shown)


def test_results_name_only_people_who_allow_it(quizzed: SimpleNamespace, db: Session) -> None:
    t = quizzed
    for user in (t.ben, t.cleo):
        _Player(t, t.challenge, user).play()
    granted = access.access_of(t.blend, t.a, t.ana.permission_codes)

    def seen() -> list[str]:
        rows, _ = challenges.listing(db, t.blend, t.ana, granted)
        return [r["person"]["name"] for c in rows for r in c["results"]]

    assert seen() == ["Ben", "Cleo"]
    kid = h.make_user(db, "dan")
    member = h.join(db, t.blend, kid)
    _Player(t, t.challenge, kid).play(right=False)
    assert seen() == ["Ben", "Cleo", "Dan"]
    h.share(db, t.blend, kid, statistics=False)
    assert seen() == ["Ben", "Cleo"]
    h.share(db, t.blend, kid, statistics=True, anonymous=True)
    assert seen() == ["Ben", "Cleo"]  # and nothing says that somebody else played
    assert str(member.id) not in str(challenges.listing(db, t.blend, t.ana, granted))


def test_viewers_play_for_themselves(quizzed: SimpleNamespace, db: Session) -> None:
    """Nothing about a viewer is used, so the others don't read how they did."""
    t = quizzed
    vera = h.make_user(db, "vera")
    h.join(db, t.blend, vera, role="viewer")
    player = _Player(t, t.challenge, vera).play()
    assert x.names(player.view()["results"]) == ["You"]
    assert challenges.get(db, t.blend, t.ana, t.challenge.id)["results"] == []


def test_deleting_ones_history_takes_the_questions_about_it(trio: SimpleNamespace, db: Session) -> None:
    from sonara.services.blend import withdrawn

    t = trio
    artists = [x.artist(db, f"Artist {n}") for n in range(3)]
    for user, top in ((t.ana, 0), (t.ben, 1), (t.cleo, 2)):
        h.store_profile(db, user, h.make_profile(artists={a: 0.8 if n == top else 0.1 for n, a in enumerate(artists)}))  # fmt: skip
    challenge = _create(t, "who_plays_most", count=3)
    withdrawn.history_deleted(db, t.ben.id)
    db.commit()
    db.expire_all()
    assert db.get(BlendChallenge, challenge.id) is None


# --- goals ------------------------------------------------------------------------------------------------------------


def test_finding_tracks_everyone_likes(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    ledger.once(db, t.blend.id, "shared_favorite", f"t:{t.tracks[0].id}")  # before the challenge
    db.commit()
    goal = _create(t, "like_together", target=2)
    view = challenges.get(db, t.blend, t.ben, goal.id)
    assert (
        view["goal"]["progress"] == 0
        and view["quiz"] is False
        and view["tracks"] == {"items": [], "hidden": 0}
    )
    for n in (1, 2):
        ledger.once(db, t.blend.id, "shared_favorite", f"t:{t.tracks[n].id}")
    db.commit()
    view = challenges.get(db, t.blend, t.ben, goal.id)
    assert view["goal"]["progress"] == 2 and view["goal"]["reached"]
    assert set(x.titles(view["tracks"])) == {"Track 1", "Track 2"}
    t.tracks[1].explicit = True
    kid = x.restricted(db, "kid")
    h.join(db, t.blend, kid)
    view = challenges.get(db, t.blend, kid, goal.id)
    assert x.titles(view["tracks"]) == ["Track 2"] and view["tracks"]["hidden"] == 1
    t.blend.voting = {**(t.blend.voting or {}), "enabled": False}
    db.commit()
    with pytest.raises(ValidationFailed):
        _create(t, "like_together")


@pytest.fixture
def genre_goal(trio: SimpleNamespace) -> SimpleNamespace:
    """Ben's favorite genre is Jazz (with Bebop below it); Ana wants to explore it."""
    t = trio
    t.jazz = h.genre(t.db, "Jazz")
    h.genre(t.db, "Bebop", t.jazz)
    t.jazzy = [h.song(t.db, f"Jazz {n}", genres=["Jazz" if n else "Bebop"]) for n in range(4)]
    h.store_profile(t.db, t.ben, h.make_profile(genres={t.jazz: 1.0}))
    t.goal = _create(t, "explore_genre", target=3)
    return t


def _progress(t: SimpleNamespace, user: User) -> Any:
    return challenges.get(t.db, t.blend, user, t.goal.id)


def test_exploring_somebodys_favorite_genre(genre_goal: SimpleNamespace, db: Session) -> None:
    t = genre_goal
    view = _progress(t, t.ana)
    assert view["goal"]["genre"]["name"] == "Jazz" and view["goal"]["person"]["name"] == "Ben"
    with pytest.raises(Conflict):
        challenges.start(db, t.blend, t.ben, t.b.id, t.goal.id)  # it's their genre
    x.play(db, t.ana, t.jazzy[3], utcnow() - timedelta(hours=1))  # before they joined
    challenges.start(db, t.blend, t.ana, t.a.id, t.goal.id)
    db.commit()
    later = utcnow() + timedelta(seconds=5)
    x.play(db, t.ana, t.jazzy[0], later, 3)  # the same track counts once; Bebop is Jazz
    x.play(db, t.ana, t.jazzy[1], later)
    x.play(db, t.ana, t.tracks[0], later)  # Rock
    assert _progress(t, t.ana)["mine"]["progress"] == 2
    assert _progress(t, t.cleo)["results"][0]["progress"] == 0  # the others see what the tick counted
    tick.run(now=utcnow() + timedelta(hours=1), only="challenges")
    db.expire_all()
    assert _progress(t, t.cleo)["results"][0]["progress"] == 2
    x.play(db, t.ana, t.jazzy[2], later)
    tick.run(now=utcnow() + timedelta(hours=2), only="challenges")
    db.expire_all()
    done = _progress(t, t.cleo)["results"][0]
    assert done["finished"] and done["progress"] == 3


def test_whose_genre_it_is_can_withdraw(genre_goal: SimpleNamespace, db: Session) -> None:
    t = genre_goal
    h.share(db, t.blend, t.ben, genres=False)
    with pytest.raises(NotFound):
        _progress(t, t.ana)
    x.change(db, t.blend, t.ben, genres=False)
    assert db.scalar(select(BlendChallenge.id).where(BlendChallenge.id == t.goal.id)) is None


def test_a_goal_counts_only_what_somebody_shares(genre_goal: SimpleNamespace, db: Session) -> None:
    t = genre_goal
    vera = h.make_user(db, "vera")
    with pytest.raises(Forbidden):
        challenges.start(db, t.blend, vera, h.join(db, t.blend, vera, role="viewer").id, t.goal.id)
    h.share(db, t.blend, t.cleo, history=False)
    with pytest.raises(Conflict) as error:
        challenges.start(db, t.blend, t.cleo, t.c.id, t.goal.id)
    assert "My privacy" in str(error.value)
    challenges.start(db, t.blend, t.ana, t.a.id, t.goal.id)
    db.commit()
    x.play(db, t.ana, t.jazzy[1], utcnow() + timedelta(seconds=5), 2)
    tick.run(now=utcnow() + timedelta(hours=1), only="challenges")
    db.expire_all()
    assert len(_progress(t, t.cleo)["results"]) == 1
    h.share(db, t.blend, t.ana, history=False)
    assert _progress(t, t.cleo)["results"] == [] and _progress(t, t.ana)["mine"]["progress"] is None


def test_whose_genre_must_allow_it(trio: SimpleNamespace, db: Session) -> None:
    t = trio
    jazz, rock = h.genre(db, "Jazz"), h.genre(db, "Rock")
    h.store_profile(db, t.ben, h.make_profile(genres={jazz: 1.0}))
    with pytest.raises(ValidationFailed):
        _create(t, "explore_genre", member_id=t.c.id)  # nothing is known about Cleo
    with pytest.raises(ValidationFailed):
        _create(t, "explore_genre", member_id=t.b.id, genre_id=rock.id)
    with pytest.raises(ValidationFailed):
        _create(t, "explore_genre", member_id=uuid.uuid4())
    h.share(db, t.blend, t.ben, anonymous=True)
    with pytest.raises(ValidationFailed):
        _create(t, "explore_genre")


def test_every_kind_has_a_maker_and_a_reason() -> None:
    assert set(challenges.NOT_ENOUGH) == set(challenges.QUIZZES) == {*challenge_questions.MAKERS, "module"}
    assert set(challenges.KINDS) == {*challenges.QUIZZES, *challenges.GOALS}


def test_stored_challenges_hold_no_names(quizzed: SimpleNamespace, db: Session) -> None:
    stored = str([c.questions for c in db.scalars(select(BlendChallenge))])
    assert "Ben" not in stored and "Track" not in stored
    assert str(quizzed.b.id) in stored
