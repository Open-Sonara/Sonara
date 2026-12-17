"""Sonara Blend (Phase 42): the stored compatibility scores (decisions §6.5): one point a day, older ones never computed again,
and what each person may see of them, with everyone's switches as they are when it's read."""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from typing import Any

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import Blend, BlendCompatibility, BlendJob, BlendMember, User
from sonara.services import restrictions
from sonara.services.blend import members, signals
from sonara.services.blend.extensions import Answer
from sonara.services.blend.taste import compatibility
from sonara.services.blend.taste.document import GuestInput, GuestTrack
from tests import blend_helpers as h
from tests.blend_taste_helpers import Dispatched, compare, current, key, people_are_read_again, points

WHOLE = (None, None)


@pytest.fixture(autouse=True)
def _read_again(monkeypatch: pytest.MonkeyPatch) -> None:
    people_are_read_again(monkeypatch)


@pytest.fixture
def trio(db: Session, dispatched: Dispatched) -> dict[str, Any]:
    """Ana and Ben like the same rock, Cleo likes jazz. Everything is compared."""
    ana, ben, cleo = (h.make_user(db, n) for n in ("ana", "ben", "cleo"))
    ada, bo = h.make_artist(db, "Ada"), h.make_artist(db, "Bo")
    rock, jazz = h.genre(db, "Rock"), h.genre(db, "Jazz")
    songs = [h.song(db, f"Song {i}", artist=ada, genres=[rock]) for i in range(6)]
    same = {
        "artists": {ada: 1},
        "genres": {rock: 1},
        "decades": {"1990": 1},
        "tracks": dict.fromkeys(songs, 0.8),
    }
    h.store_profile(db, ana, h.make_profile(**same))
    h.store_profile(db, ben, h.make_profile(**same))
    h.store_profile(db, cleo, h.make_profile(artists={bo: 1}, genres={jazz: 1}, decades={"1950": 1}))
    current(db, ana, ben, cleo)
    blend = h.make_blend(db, ana, ben, cleo)
    current(db, ana, ben, cleo)
    compare(db, dispatched, blend)
    return {"blend": blend, "ana": ana, "ben": ben, "cleo": cleo, "songs": songs, "ada": ada, "rock": rock,
            "people": (ana, ben, cleo)}  # fmt: skip


def _pairs(db: Session, blend: Blend) -> dict[frozenset[uuid.UUID | None], BlendCompatibility]:
    """The newest stored points."""
    return {frozenset((p.member_a, p.member_b)): p for p in points(db, blend)}


def _pair(db: Session, t: dict[str, Any], a: str, b: str) -> BlendCompatibility:
    ids = frozenset(h.member(db, t["blend"], t[n]).id for n in (a, b))
    return _pairs(db, t["blend"])[ids]


def _days_ago(db: Session, blend: Blend, days: int) -> None:
    for point in points(db, blend):
        point.day -= timedelta(days=days)
    db.commit()


def _out(db: Session, blend: Blend, user: User) -> dict[str, Any]:
    db.expire_all()
    with restrictions.scoped(db, user):
        return compatibility.out(db, blend, user)


# --- what is stored -------------------------------------------------------------------------------------------------


def test_every_pair_and_the_blend_get_a_point(db: Session, trio: dict[str, Any]) -> None:
    blend = trio["blend"]
    stored = points(db, blend)
    assert len(stored) == 4 and {p.day for p in stored} == {utcnow().date()}
    assert _pair(db, trio, "ana", "ben").score == 100
    assert (_pair(db, trio, "ana", "cleo").score or 0) < 30
    whole = _pairs(db, blend)[frozenset([None])]
    scores = [p.score for p in stored if p.member_a is not None and p.score is not None]
    assert whole.score == pytest.approx(sum(scores) / 3, abs=0.1)
    assert all(v["weight"] == compatibility.WEIGHTS[k] for k, v in whole.categories.items())
    # the Blend's own point names nothing and nobody
    assert "shared" not in str(whole.categories) and "uses" not in str(whole.categories)


def test_the_same_day_is_replaced_and_earlier_ones_stay(
    db: Session, dispatched: Dispatched, trio: dict[str, Any]
) -> None:
    blend, cleo = trio["blend"], trio["cleo"]
    compare(db, dispatched, blend)
    assert len(points(db, blend)) == 4  # nothing new to say
    _days_ago(db, blend, 10)
    before = {p.id: (p.score, p.categories) for p in points(db, blend)}
    compare(db, dispatched, blend)
    assert len(points(db, blend)) == 4  # still nothing new: no point for today
    profile = h.make_profile(artists={trio["ada"]: 1}, genres={trio["rock"]: 1}, decades={"1990": 1},
                             tracks=dict.fromkeys(trio["songs"], 0.8))  # fmt: skip
    h.store_profile(db, cleo, profile)
    current(db, cleo)
    compare(db, dispatched, blend)
    stored = points(db, blend)
    today = [p for p in stored if p.day == utcnow().date()]
    assert len(today) == 3 and all(p.score == 100 for p in today)  # (Ana and Ben didn't change)
    for old in stored:
        if (
            old.id in before
        ):  # the scores of that day stay; only what they had in common is kept for the newest
            score, categories = before[old.id]
            assert old.score == score
            assert {k: v["score"] for k, v in old.categories.items()} == {
                k: v["score"] for k, v in categories.items()
            }
    h.store_profile(db, cleo, h.make_profile())
    current(db, cleo)
    compare(db, dispatched, blend)
    assert len([p for p in points(db, blend) if p.day == utcnow().date()]) == 3


def test_an_import_is_noted_and_changes_no_earlier_day(
    db: Session, dispatched: Dispatched, trio: dict[str, Any]
) -> None:
    blend, ana = trio["blend"], trio["ana"]
    _days_ago(db, blend, 30)
    old = {p.id: p.score for p in points(db, blend)}
    profile = h.make_profile(
        artists={trio["ada"]: 0.5, h.make_artist(db, "New"): 0.5}, genres={trio["rock"]: 1}
    )
    profile.basis.imported = True
    h.store_profile(db, ana, profile)
    current(db, ana)
    compare(db, dispatched, blend)
    stored = points(db, blend)
    assert {p.id: p.score for p in stored if p.id in old} == old
    assert {p.note for p in stored if p.id not in old} == {compatibility.NOTE_IMPORTED}
    assert _out(db, blend, ana)["note"] == compatibility.NOTE_IMPORTED


def test_the_signal_comes_with_a_changed_score_only(
    db: Session, dispatched: Dispatched, trio: dict[str, Any]
) -> None:
    blend, cleo = trio["blend"], trio["cleo"]
    told = round(_pairs(db, blend)[frozenset([None])].score or 0)
    with h.recorded_signals() as seen:
        compare(db, dispatched, blend)
        assert "compatibility_updated" not in seen.names
        h.store_profile(db, cleo, h.make_profile(artists={trio["ada"]: 1}, genres={trio["rock"]: 1}))
        current(db, cleo)
        compare(db, dispatched, blend)
        (data,) = seen.of("compatibility_updated")
        assert data.previous == told and data.score > told
        assert "compatibility_reached" in seen.names


def test_someone_who_turned_it_off_is_not_compared(
    db: Session, dispatched: Dispatched, trio: dict[str, Any]
) -> None:
    blend, ben = trio["blend"], trio["ben"]
    _days_ago(db, blend, 3)
    h.share(db, blend, ben, compatibility=False)
    compare(db, dispatched, blend)
    ben_id = h.member(db, blend, ben).id
    fresh = [p for p in points(db, blend) if p.day == utcnow().date()]
    assert fresh and all(ben_id not in (p.member_a, p.member_b) for p in fresh)


def test_a_change_of_mind_during_the_comparison_wins(
    db: Session, dispatched: Dispatched, trio: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """What was read of someone before they shared less isn't stored after it."""
    blend, ana, ben, cleo = trio["blend"], *trio["people"]
    db.execute(BlendCompatibility.__table__.delete())
    db.commit()
    real = compatibility.compare

    def slow(*args: Any) -> Any:
        h.share(db, blend, ben, artists=False)
        return real(*args)

    monkeypatch.setattr(compatibility, "compare", slow)
    compare(db, dispatched, blend)
    ids = {h.member(db, blend, p).id for p in (ana, cleo)}
    assert {frozenset((p.member_a, p.member_b)) for p in points(db, blend) if p.member_a} == {frozenset(ids)}


def test_people_who_go_during_the_comparison(
    db: Session, dispatched: Dispatched, trio: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A guest's row and an account are deleted after the tastes were read: the others are compared, the job goes on."""
    from sonara.db.session import session_scope
    from sonara.services.blend.taste import analysis

    blend, ana, ben, cleo = trio["blend"], *trio["people"]
    gil = h.guest(db, blend, "Gil", taste=GuestInput(tracks=[GuestTrack(title="Song 1", artist="Ada")]))
    ours = [h.member(db, blend, who).id for who in (ana, ben)]
    guest, account = gil.id, cleo.id
    db.execute(delete(BlendCompatibility).where(BlendCompatibility.blend_id == blend.id))
    db.commit()
    real = analysis.prepare

    def meanwhile(*args: Any) -> None:
        real(*args)
        with session_scope() as other:
            other.execute(delete(BlendMember).where(BlendMember.id == guest))
            other.execute(delete(User).where(User.id == account))

    monkeypatch.setattr(analysis, "prepare", meanwhile)
    compatibility.request(db, blend.id)
    db.commit()
    assert set(h.run_jobs_inline(dispatched)) == {"completed"}
    db.expire_all()
    stored = {(p.member_a, p.member_b) for p in points(db, blend)}
    assert {frozenset(pair) for pair in stored} == {frozenset(ours), frozenset((None,))}
    assert _out(db, blend, ana)["score"] is not None


def test_the_comparison_waits_for_profiles_but_not_forever(
    db: Session, dispatched: Dispatched, trio: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara.services.blend import taste

    blend = trio["blend"]
    monkeypatch.setattr(taste, "ensure", lambda *_: 1)
    db.execute(BlendCompatibility.__table__.delete())
    db.commit()
    assert compare(db, dispatched, blend) == ["waiting"]
    job = db.scalar(select(BlendJob).where(BlendJob.kind == "compatibility", BlendJob.status == "waiting"))
    assert job is not None and job.waiting_for == "profiles" and points(db, blend) == []
    job.progress = {**job.progress, "waited": compatibility.WAITS}
    db.commit()
    assert "completed" in compare(db, dispatched, blend)  # with what there is
    assert points(db, blend)


# --- reading --------------------------------------------------------------------------------------------------------


def test_one_persons_view(db: Session, trio: dict[str, Any]) -> None:
    blend, ana = trio["blend"], trio["ana"]
    found = _out(db, blend, ana)
    assert found["highest"] == 100 and found["lowest"] < 30 < found["score"] < 100 and found["reason"] is None
    assert (found["participants"], found["compared"], found["unlisted_pairs"], found["you_allow"]) == (
        3,
        3,
        0,
        True,
    )
    assert [[p["name"] for p in pair["people"]] for pair in found["pairs"]] == [["You", "Ben"], ["You", "Cleo"],
                                                                             ["Ben", "Cleo"]]  # fmt: skip
    first = {c["id"]: c for c in found["pairs"][0]["categories"]}
    assert [a["name"] for a in first["artists"]["shared"]["items"]] == ["Ada"]
    assert len(first["tracks"]["shared"]["items"]) == 6 and first["tracks"]["shared"]["hidden"] == 0
    assert [g["name"] for g in first["genres"]["shared"]["items"]] == ["Rock"]
    assert [d["name"] for d in first["eras"]["shared"]["items"]] == ["1990s"]
    unknown = first["languages"]
    assert (
        unknown["score"] is None and unknown["reason"]["code"] == "not_known" and unknown["reason"]["message"]
    )
    assert not any(
        (c["shared"] or {}).get("items") for c in found["categories"]
    )  # the Blend's own score names nothing
    assert "uses" not in str(found) and "since" not in found


def test_a_switch_turned_off_later_acts_at_once(db: Session, trio: dict[str, Any]) -> None:
    blend, ana, ben, cleo = trio["blend"], *trio["people"]
    before = _out(db, blend, ana)
    h.share(db, blend, ben, artists=False)
    after = _out(db, blend, ana)
    pair = {c["id"]: c for c in after["pairs"][0]["categories"]}
    assert pair["artists"]["score"] is None and pair["artists"]["reason"]["code"] == "changed"
    assert "Ada" not in str(
        [c for c in pair.values() if c["id"] != "tracks"]
    )  # (a track they share names its artist)
    h.share(db, blend, ben, artists=True, compatibility=False)
    after = _out(db, blend, ana)
    assert [[p["name"] for p in pair["people"]] for pair in after["pairs"]] == [["You", "Cleo"]]
    assert after["score"] < before["score"] and after["compared"] == 2
    assert after["highest"] == after["lowest"]
    assert not _out(db, blend, ben)["you_allow"]
    h.share(db, blend, cleo, compatibility=False)
    after = _out(db, blend, ana)
    assert after["score"] is None and after["reason"]["code"] == "few_people" and after["pairs"] == []
    assert "Ben" not in str(after) and "Cleo" not in str(after)  # who turned it off isn't told


def test_a_later_start_day_takes_back_what_rested_on_earlier_plays(db: Session, trio: dict[str, Any]) -> None:
    blend, ana, ben = trio["blend"], trio["ana"], trio["ben"]
    h.member(db, blend, ben).history_from = utcnow().date()
    db.commit()
    pair = _out(db, blend, ana)["pairs"]
    ours = next(p for p in pair if {"You", "Ben"} == {x["name"] for x in p["people"]})
    assert ours["score"] is None and ours["reason"]["code"] == "changed"


def test_people_without_a_name_are_not_shown_as_pairs(db: Session, trio: dict[str, Any]) -> None:
    blend, ana, ben, cleo = trio["blend"], *trio["people"]
    h.share(db, blend, cleo, anonymous=True)
    found = _out(db, blend, ana)
    assert [[p["name"] for p in pair["people"]] for pair in found["pairs"]] == [["You", "Ben"]]
    assert found["unlisted_pairs"] == 2
    assert found["lowest"] is None and found["highest"] is None  # they'd be about the one who isn't named
    assert str(h.member(db, blend, cleo).id) not in str(found) and "Cleo" not in str(found)
    # for herself she's "you", with the people who are named
    hers = _out(db, blend, cleo)
    assert [[p["name"] for p in pair["people"]] for pair in hers["pairs"]] == [["You", "Ana"], ["You", "Ben"],
                                                                            ["Ana", "Ben"]]  # fmt: skip
    h.share(db, blend, ben, attribution=False)
    assert _out(db, blend, ana)["pairs"] == []


def test_a_former_participant_is_gone_from_the_score(db: Session, trio: dict[str, Any]) -> None:
    blend, ana, ben, cleo = trio["blend"], *trio["people"]
    cleo_id = h.member(db, blend, cleo).id
    h.leave(db, blend, cleo)
    found = _out(db, blend, ana)
    assert found["score"] == 100 and len(found["pairs"]) == 1 and found["compared"] == 2
    assert str(cleo_id) not in str(found) and "former" not in str(found)
    assert ben.id and members.count(db, blend) == 2


def test_names_follow_the_viewers_restrictions(db: Session, trio: dict[str, Any]) -> None:
    blend, ana = trio["blend"], trio["ana"]
    for song in trio["songs"]:
        song.explicit = True
    ana.restrictions = {"hide_explicit": True}
    db.commit()
    pair = {c["id"]: c for c in _out(db, blend, ana)["pairs"][0]["categories"]}
    assert pair["tracks"]["score"] == 100
    assert pair["tracks"]["shared"] == {"kind": "tracks", "items": [], "hidden": 6}
    assert pair["artists"]["shared"]["items"] == [] and pair["artists"]["shared"]["hidden"] == 1
    assert "Song" not in str(pair) and "Ada" not in str(pair)
    assert "Ada" in str(_out(db, blend, trio["ben"]))


def test_without_a_comparison_there_is_no_score(db: Session, dispatched: Dispatched) -> None:
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    blend = h.make_blend(db, ana, ben)
    found = _out(db, blend, ana)
    assert found["score"] is None and found["reason"]["code"] == "waiting" and found["updating"]
    h.store_profile(db, ana, h.make_profile(plays=3))
    h.store_profile(db, ben)
    current(db, ana, ben)
    compare(db, dispatched, blend)
    found = _out(db, blend, ana)
    assert found["score"] is None and found["reason"]["code"] == "too_little" and not found["updating"]
    assert found["pairs"][0]["score"] is None


def test_latest_leaves_out_what_they_have_in_common(db: Session, trio: dict[str, Any]) -> None:
    found = compatibility.latest(db, trio["blend"], trio["ana"])
    assert found.overall is not None and found.overall.score is not None and len(found.pairs) == 3
    assert "shared" not in str(found.pairs) and key(trio["songs"][0]) not in str(found)


def test_guests_are_compared_by_what_they_chose(
    db: Session, dispatched: Dispatched, trio: dict[str, Any]
) -> None:
    blend, ana = trio["blend"], trio["ana"]
    given = GuestInput.model_validate({
        "artists": [{"name": "Ada", "id": str(trio["ada"].id)}], "genres": [str(trio["rock"].id)],
        "ratings": [{"key": key(t), "rating": 5} for t in trio["songs"]],
        "answers": {"decades": [1990]},
    })  # fmt: skip
    for i in range(6):
        h.song(db, f"More {i}", artist="Ada", genres=[trio["rock"]])
    given.tracks = [GuestTrack(title=f"More {i}", artist="Ada") for i in range(6)]
    h.guest(db, blend, "Gil", taste=given)
    compare(db, dispatched, blend)
    found = _out(db, blend, ana)
    ours = next(p for p in found["pairs"] if {"You", "Gil"} == {x["name"] for x in p["people"]})
    assert ours["score"] is not None and ours["score"] > 60
    assert {c["id"]: c["basis"] for c in ours["categories"]}["artists"] == "chosen"


# --- over time ------------------------------------------------------------------------------------------------------


def _point(
    db: Session, blend: Blend, day: date, score: float, a: Any = None, b: Any = None, note: str | None = None
) -> None:
    categories = {c: {"score": round(score), "reason": None, "basis": "measured", "weight": compatibility.WEIGHTS[c],
                      "uses": [["artists"], ["artists"]]} for c in ("artists", "tracks", "genres")}  # fmt: skip
    db.add(BlendCompatibility(blend_id=blend.id, member_a=a, member_b=b, day=day, score=score, categories=categories,
                              basis={"confidence": 0.9, "since": [None, None]}, algorithm_version=1, note=note))  # fmt: skip


def test_history_is_made_of_the_pairs_that_count_now(db: Session, dispatched: Dispatched) -> None:
    ana, ben, cleo = (h.make_user(db, n) for n in ("ana", "ben", "cleo"))
    blend = h.make_blend(db, ana, ben, cleo)
    a, b, x = (h.member(db, blend, p).id for p in (ana, ben, cleo))
    (p, q), (r, s) = sorted((a, b)), sorted((a, x))
    today = utcnow().date()
    first = today - timedelta(days=20)
    _point(db, blend, first, 40, p, q)
    _point(db, blend, first, 80, r, s)
    _point(db, blend, first + timedelta(days=10), 60, p, q, note="Imported")
    db.commit()
    found = compatibility.history(db, blend, today - timedelta(days=30), today)
    assert [(f.day, f.score, f.note) for f in found] == [
        (first, 60, None),
        (first + timedelta(days=10), 70, "Imported"),
    ]
    # from the middle on: the state before still counts
    later = compatibility.history(db, blend, first + timedelta(days=5), today)
    assert [f.score for f in later] == [70]
    h.share(db, blend, cleo, compatibility=False)
    assert [f.score for f in compatibility.history(db, blend, first, today)] == [40, 60]
    h.share(db, blend, ben, compatibility=False)
    assert compatibility.history(db, blend, first, today) == []


def test_a_long_history_has_fewer_points(db: Session, dispatched: Dispatched) -> None:
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    blend = h.make_blend(db, ana, ben)
    p, q = sorted(h.member(db, blend, u).id for u in (ana, ben))
    today = utcnow().date()
    for n in range(100):
        _point(db, blend, today - timedelta(days=n), n % 100, p, q)
    db.commit()
    weekly = compatibility.history(db, blend, today - timedelta(days=99), today)
    assert 14 <= len(weekly) <= 16 and weekly[-1].score == 0
    assert len(compatibility.history(db, blend, today - timedelta(days=30), today)) == 31


def _scored(*pairs: tuple[BlendMember, BlendMember, int | None, dict[str, int | None]]) -> list[Answer]:
    data = {"overall": 1, "categories": {}, "pairs": [{"members": (a.id, b.id), "overall": score, "categories": categories}
                                                      for a, b, score, categories in pairs]}  # fmt: skip
    return [Answer("bench:score", "Other scores", data)]


def test_scores_of_a_module_count_while_everything_is_shared_as_it_was(
    db: Session, dispatched: Dispatched, trio: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    blend, ana, ben, cleo = trio["blend"], *trio["people"]
    a, b, c = (h.member(db, blend, p) for p in (ana, ben, cleo))
    before = _pair(db, trio, "ana", "ben")
    own = before.score
    _days_ago(db, blend, 1)
    asked: list[bool] = []

    def scores(session: Session, _: Blend) -> list[Answer]:
        asked.append(session.scalar(text("SELECT pg_current_xact_id_if_assigned() IS NULL")) is True)
        return _scored((b, a, 12, {"artists": 10}), (a, c, None, {}))

    monkeypatch.setattr(compatibility, "asked_modules", scores)
    compare(db, dispatched, blend)
    assert asked == [True]  # nothing uncommitted, nothing locked
    point = _pair(db, trio, "ana", "ben")
    assert point.score == 12 != own and point.note == compatibility.NOTE_ALGORITHM
    whole = _pairs(db, blend)[frozenset((None,))]
    assert whole.note == compatibility.NOTE_ALGORITHM  # the Blend's own, for its history
    seen = _out(db, blend, ana)
    ours, other = seen["pairs"][0], seen["pairs"][1]
    artists = next(x for x in ours["categories"] if x["id"] == "artists")
    assert (ours["score"], artists["score"]) == (12, 10)
    assert artists["shared"]["items"]  # what they have in common is still true
    assert other["score"] is None and other["reason"]["code"] == "too_little"  # it couldn't say
    assert seen["compared"] == 3  # Ben and Cleo: not in its answer, so Sonara's own score
    assert "bench" not in str(seen)

    h.share(db, blend, ben, statistics=False)  # the module may have used it
    pair = _out(db, blend, ana)["pairs"]
    ours = next(p for p in pair if {"You", "Ben"} == {x["name"] for x in p["people"]})
    assert ours["score"] is None and ours["reason"]["code"] == "changed"


def test_a_module_that_fails_changes_nothing(
    db: Session, dispatched: Dispatched, trio: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    own = _pair(db, trio, "ana", "ben").score
    failed = Answer("bench:score", "Other scores", warning="module_failed:bench:score")
    monkeypatch.setattr(compatibility, "asked_modules", lambda *_: [failed])
    compare(db, dispatched, trio["blend"])
    assert _pair(db, trio, "ana", "ben").score == own
    job = db.scalars(
        select(BlendJob).where(BlendJob.kind == "compatibility").order_by(BlendJob.created_at.desc())
    ).first()
    assert job is not None and (job.result or {}).get("warnings") == ["module_failed:bench:score"]


def test_deleting_a_blend_or_leaving_takes_the_points_along(db: Session, trio: dict[str, Any]) -> None:
    blend, cleo = trio["blend"], trio["cleo"]
    row = h.member(db, blend, cleo)
    user_id = members.erase(db, blend, row)
    signals.send(db, blend, "member_left", member_id=row.id, user_id=user_id, participants=2)
    db.commit()
    assert all(row.id not in (p.member_a, p.member_b) for p in points(db, blend))
