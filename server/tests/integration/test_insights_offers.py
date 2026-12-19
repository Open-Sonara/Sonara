"""Phase 43 (§58.15): what Sonara remembers of its recommendations, what became of them, and that none of it is kept where it
isn't wanted. Every expected number is counted by hand from the plays above it."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    DiscoveryFeedback,
    PreferenceChange,
    RecommendationOffer,
    RecommendationOfferDay,
    User,
    WishlistItem,
)
from sonara.services.insights import scope
from sonara.services.insights.discovery import algorithms, offers, outcomes, retention
from sonara.services.insights.discovery.offers import Offer
from tests import insights_helpers as h
from tests.helpers import complete_setup, login
from tests.insights_helpers import NOW, Listen

pytestmark = pytest.mark.integration

API = "/api/v1"
MORNING = datetime(2026, 3, 10, 8, 0, tzinfo=UTC)


def _offers(db: Session, user: User) -> list[RecommendationOffer]:
    db.expire_all()
    return list(db.scalars(select(RecommendationOffer).where(RecommendationOffer.user_id == user.id)
                           .order_by(RecommendationOffer.month, RecommendationOffer.algorithm, RecommendationOffer.recording_key)))  # fmt: skip


def _read(db: Session, user: User, first: date, last: date) -> dict[str, outcomes.Outcome]:
    with scope.as_person(db, user):
        found = outcomes.read(db, scope.listening_scope(db, user, now=NOW), first, last)
    return {o.key: o for o in found.offers}


def _said(db: Session, user: User, kind: str, track_id: uuid.UUID, at: datetime) -> None:
    db.add(PreferenceChange(user_id=user.id, kind=kind, entity_type="track", entity_id=track_id, track_id=track_id,
                            source="native", date_known=True, occurred_at=at))  # fmt: skip
    db.commit()


def _from(track: Any, at: datetime, ref: str = "daily-1", kind: str = "mix", ms: int = 200_000) -> Listen:
    return Listen(track, at, ms, more={"source_kind": kind, "source_ref": ref})


# --- remembering --------------------------------------------------------------------------------------------------------


def test_a_recording_counts_once_a_month_for_each_algorithm(db: Session) -> None:
    ana = h.make_user(db, "ana")
    made = [Offer("t:1", "daily_mix", "daily-1"), Offer("t:1", "daily_mix", "daily-2"), Offer("t:1", "on_repeat", "on-repeat"),
            Offer("x:9", "daily_mix", "daily-1", ("deezer",))]  # fmt: skip
    assert offers.record(db, ana, "mix", made, now=MORNING) == 3
    offers.record(db, ana, "mix", [Offer("t:1", "daily_mix", "daily-3"), Offer("x:9", "daily_mix", "daily-1", ("lastfm",))],
                  now=MORNING + timedelta(days=1))  # fmt: skip
    offers.record(db, ana, "mix", made[:1], now=datetime(2026, 4, 1, tzinfo=UTC))
    db.commit()
    rows = {(r.month.isoformat(), r.algorithm, r.recording_key): r for r in _offers(db, ana)}
    assert len(rows) == 4
    daily = rows[("2026-03-01", "daily_mix", "t:1")]
    assert (daily.times, daily.sets, daily.first_at, daily.last_at) == (
        2, ["daily-1", "daily-2", "daily-3"], MORNING, MORNING + timedelta(days=1))  # fmt: skip
    assert rows[("2026-03-01", "daily_mix", "x:9")].providers == ["deezer", "lastfm"]
    assert rows[("2026-04-01", "daily_mix", "t:1")].times == 1


@pytest.mark.parametrize("off", ["history", "outcomes", "person", "server", "insights", "private"])
def test_nothing_is_remembered_where_it_is_not_wanted(db: Session, off: str) -> None:
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    if off == "history":
        ana.history_enabled = False
        db.commit()
    elif off == "outcomes":
        h.set_preferences(db, ana, record_outcomes=False)
    elif off == "person":
        h.set_preferences(db, ana, enabled=False)
    elif off == "server":
        h.set_settings(db, record_offers=False)
    elif off == "insights":
        h.set_settings(db, enabled=False)
    else:
        h.private_session(db, ana, MORNING - timedelta(minutes=5), MORNING + timedelta(hours=1))
    assert offers.record(db, ana, "mix", [Offer("t:1", "daily_mix", "daily-1")], now=MORNING) == 0
    assert offers.shown(db, ana, [("mix", "daily-1")], now=MORNING) == 0
    assert _offers(db, ana) == []
    expected = 0 if off in ("server", "insights") else 1
    assert offers.record(db, ben, "mix", [Offer("t:1", "daily_mix", "daily-1")], now=MORNING) == expected
    if off == "private":  # afterwards it goes on
        later = MORNING + timedelta(hours=2)
        assert offers.record(db, ana, "mix", [Offer("t:1", "daily_mix", "daily-1")], now=later) == 1


def test_only_the_lists_on_the_screen_are_marked_and_only_your_own(db: Session) -> None:
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    for person in (ana, ben):
        offers.record(db, person, "mix", [Offer("t:1", "daily_mix", "daily-1"), Offer("t:2", "daily_mix", "daily-2")], now=MORNING)  # fmt: skip
    offers.record(db, ana, "discover", [Offer("x:1", "because", "because:Nena"), Offer("x:2", "because", "because:Falco")], now=MORNING)  # fmt: skip
    db.commit()
    later = MORNING + timedelta(hours=1)
    assert (
        offers.shown(
            db, ana, [("mix", "daily-1"), ("discover", "because:Nena"), ("mix", "nothing")], now=later
        )
        == 2
    )
    assert (
        offers.shown(db, ana, [("mix", "daily-1")], now=later + timedelta(hours=1)) == 0
    )  # the first time counts
    db.commit()
    assert {r.recording_key: r.shown_at for r in _offers(db, ana)} == {
        "t:1": later,
        "t:2": None,
        "x:1": later,
        "x:2": None,
    }
    assert all(r.shown_at is None for r in _offers(db, ben))
    # whose music a section is about isn't written down
    assert "Nena" not in str([r.sets for r in _offers(db, ana)])


def test_which_making_of_a_list_is_on_the_screen(db: Session) -> None:
    """Discover and Release Radar are made by jobs and may be looked at days later: the latest making is what's there. A
    Blend's discoveries stay where they are. A mix is made when it's opened: one of last week isn't on the screen."""
    ana = h.make_user(db, "ana")
    lists = (("discover", "new_for_you", "new_for_you", "x"), ("watch", "release_radar", "radar", "t"),
             ("blend", "blend_discovery", "blend:1", "t"), ("mix", "daily_mix", "daily-1", "t"))  # fmt: skip
    for surface, algorithm, name, kind in lists:
        offers.record(db, ana, surface, [Offer(f"{kind}:old", algorithm, name), Offer(f"{kind}:both", algorithm, name)],
                      now=MORNING)  # fmt: skip
        offers.record(db, ana, surface, [Offer(f"{kind}:both", algorithm, name), Offer(f"{kind}:new", algorithm, name)],
                      now=MORNING + timedelta(days=1))  # fmt: skip
    later = MORNING + timedelta(days=6)
    assert offers.shown(db, ana, [(surface, name) for surface, _, name, _ in lists], now=later) == 2 + 2 + 3
    db.commit()
    seen: dict[str, set[str]] = {}
    for row in _offers(db, ana):
        if row.shown_at:
            seen.setdefault(row.surface, set()).add(row.recording_key[2:])
    assert seen == {"discover": {"both", "new"}, "watch": {"both", "new"}, "blend": {"old", "both", "new"}}


def test_a_broken_write_never_reaches_the_list(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    ana = h.make_user(db, "ana")
    monkeypatch.setattr(offers, "_version", lambda algorithm: "many")
    assert offers.record(db, ana, "mix", [Offer("t:1", "daily_mix", "daily-1")], now=MORNING) == 0
    assert db.get(User, ana.id) is not None  # the transaction goes on


def test_every_source_of_a_play_leads_to_its_algorithm() -> None:
    assert [algorithms.algorithm_of(*s) for s in (
        ("mix", "daily-3"), ("mix", "discover"), ("mix", "daypart-night"), ("mix", "on-repeat"), ("mix", "repeat-rewind"),
        ("mix", "new"), ("mix", "mood-calm"), ("radio", "track:1"), ("radio", "artist:1"), ("autoplay", None),
        ("related", "artist:1"), ("discover", "because:abc"), ("watch", "radar"), ("blend", None),
        ("time_machine", "then_and_now"), ("related", None), ("related", "track:1"),
    )] == ["daily_mix", "discover_mix", "daypart", "on_repeat", "repeat_rewind", "new_in_library", "mood_mix", "track_radio",
           "artist_radio", "autoplay", "related_artists", "because", "release_radar", "blend_discovery", "then_and_now",
           "related_artists", "related_tracks"]  # fmt: skip
    assert [algorithms.algorithm_of(*s) for s in (
        (None, None), ("mix", None), ("mix", "made-up"), ("search", "daily-1"), ("watch", "inbox"), ("discover", "daily_mix"),
    )] == [None] * 6  # fmt: skip


# --- what became of them --------------------------------------------------------------------------------------------------


def test_what_became_of_each_recording(db: Session) -> None:
    """Six songs in a Daily Mix on 10 March. Each has one story."""
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    chosen, skipped, elsewhere, ignored, known, hated = (h.song(db, t) for t in ("Chosen", "Skipped", "Elsewhere", "Ignored", "Known", "Hated"))  # fmt: skip
    every = (chosen, skipped, elsewhere, ignored, known, hated)
    h.listen(db, ana, Listen(known, datetime(2025, 5, 1, 10)))  # an old favorite
    offers.record(db, ana, "mix", [Offer(f"t:{t.id}", "daily_mix", "daily-1") for t in every], now=MORNING)
    offers.shown(db, ana, [("mix", "daily-1")], now=MORNING + timedelta(minutes=1))
    h.listen(
        db, ana,
        _from(chosen, MORNING + timedelta(minutes=2)), Listen(chosen, MORNING + timedelta(days=3)),
        _from(skipped, MORNING + timedelta(minutes=10), ms=5_000),
        Listen(elsewhere, MORNING + timedelta(hours=1), more={"source_kind": "search"}),
        _from(known, MORNING + timedelta(minutes=20), ms=100_000),
    )  # fmt: skip
    h.listen(db, ben, _from(ignored, MORNING + timedelta(hours=2)))  # somebody else's play says nothing
    _said(db, ana, "liked", chosen.id, MORNING + timedelta(minutes=4))
    _said(db, ana, "liked", ignored.id, MORNING + timedelta(days=40))  # too late to be about it
    _said(db, ana, "playlist_added", known.id, MORNING + timedelta(days=1))
    _said(db, ana, "hidden", hated.id, MORNING + timedelta(minutes=3))
    h.rebuild_now(db, ana, now=NOW)
    found = _read(db, ana, date(2026, 3, 10), date(2026, 3, 18))

    def story(track: Any) -> set[str]:
        o = found[f"t:{track.id}"]
        return {f for f in ("shown", *outcomes.FLAGS) if getattr(o, f)}

    assert story(chosen) == {"shown", "selected", "played", "completed", "first_listens", "repeated", "liked"}
    assert story(skipped) == {"shown", "selected", "skipped"}  # not a dislike
    assert story(elsewhere) == {"shown"}  # played, but not from the mix
    assert story(ignored) == {"shown"}
    assert story(known) == {"shown", "selected", "played", "added"}
    assert story(hated) == {"shown", "hidden"}
    assert _read(db, ben, date(2026, 3, 10), date(2026, 3, 18)) == {}


def test_each_play_belongs_to_one_offer_the_latest_before_it(db: Session) -> None:
    ana = h.make_user(db, "ana")
    track = h.song(db, "Twice")
    key = f"t:{track.id}"
    offers.record(
        db, ana, "mix", [Offer(key, "daily_mix", "daily-1")], now=datetime(2026, 2, 27, 9, tzinfo=UTC)
    )
    offers.record(
        db, ana, "mix", [Offer(key, "daily_mix", "daily-1")], now=datetime(2026, 3, 2, 9, tzinfo=UTC)
    )
    h.listen(
        db, ana, _from(track, datetime(2026, 3, 2, 10)), _from(track, datetime(2026, 3, 1, 10), ms=3_000)
    )
    ds = {"dataset": "recommendations", "period": (date(2026, 2, 1), date(2026, 3, 18))}
    both = h.ask(db, ana, ["offered", "selected", "played", "skipped"], ["month"], **ds)
    assert h.rows(both, "offered") == {"2026-02": 1, "2026-03": 1}
    assert h.rows(both, "played") == {"2026-02": 0, "2026-03": 1}
    assert h.rows(both, "skipped") == {"2026-02": 1, "2026-03": 0}
    # asked about February alone, the play of March doesn't move to it
    february = h.ask(
        db,
        ana,
        ["offered", "played"],
        dataset="recommendations",
        period=(date(2026, 2, 1), date(2026, 2, 28)),
    )
    assert h.totals(february) == {"offered": 1, "played": 0}


def test_only_native_plays_count_as_chosen(db: Session) -> None:
    ana = h.make_user(db, "ana")
    track = h.song(db, "Imported")
    offers.record(db, ana, "mix", [Offer(f"t:{track.id}", "daily_mix", "daily-1")], now=MORNING)
    source = h.make_source(db, ana)
    h.imported(db, ana, source, track, MORNING + timedelta(hours=1), 200_000, more={"source_kind": "mix", "source_ref": "daily-1"})  # fmt: skip
    assert not _read(db, ana, date(2026, 3, 1), date(2026, 3, 18))[f"t:{track.id}"].selected


def test_music_from_outside_arrives_and_is_played(db: Session) -> None:
    ana = h.make_user(db, "ana")
    wanted, arrived, refused = (
        h.make_external(db, t, artists=["Out"]) for t in ("Wanted", "Arrived", "Refused")
    )
    offers.record(db, ana, "discover", [Offer(f"x:{r.id}", "new_for_you", "new_for_you", ("deezer",)) for r in (wanted, arrived, refused)],
                  now=MORNING)  # fmt: skip
    db.add_all([
        WishlistItem(user_id=ana.id, recording_id=wanted.id, title="Wanted", origin="discovery", created_at=MORNING + timedelta(hours=1)),
        WishlistItem(user_id=ana.id, recording_id=arrived.id, title="Arrived", origin="discovery", created_at=MORNING + timedelta(hours=1)),
        DiscoveryFeedback(user_id=ana.id, subject="recording", subject_key=str(refused.id), action="not_interested",
                          created_at=MORNING + timedelta(hours=1)),
    ])  # fmt: skip
    track = h.song(db, "Arrived", artist="Out")
    track.added_at = MORNING + timedelta(days=2)
    arrived.local_track_id = track.id
    db.commit()
    h.listen(db, ana, Listen(track, MORNING + timedelta(days=3), 100_000, more={"source_kind": "library"}))
    found = _read(db, ana, date(2026, 3, 1), date(2026, 3, 18))

    def story(recording: Any) -> set[str]:
        return {f for f in outcomes.FLAGS if getattr(found[f"x:{recording.id}"], f)}

    assert story(wanted) == {"selected"}
    assert story(arrived) == {"selected", "acquired", "played", "first_listens"}
    assert story(refused) == {"hidden"}


def test_a_recommended_artist_is_chosen_by_playing_them_from_there(db: Session) -> None:
    ana = h.make_user(db, "ana")
    track, other = h.song(db, "One", artist="Found"), h.song(db, "Two", artist="Passed")
    artist, passed = (t.artist_links[0].artist_id for t in (track, other))
    offers.record(
        db,
        ana,
        "related",
        [Offer(f"a:{a}", "related_artists", "artist:1") for a in (artist, passed)],
        now=MORNING,
    )
    h.listen(
        db,
        ana,
        _from(track, MORNING + timedelta(hours=1), "artist:1", "related"),
        Listen(other, MORNING + timedelta(hours=2)),
    )
    found = _read(db, ana, date(2026, 3, 1), date(2026, 3, 18))
    assert found[f"a:{artist}"].played and found[f"a:{artist}"].first_listens
    assert not found[f"a:{passed}"].selected


def test_related_tracks_and_artists_are_told_apart(db: Session) -> None:
    """A song chosen from a list of similar tracks doesn't choose its artist, who was recommended elsewhere."""
    ana = h.make_user(db, "ana")
    track = h.song(db, "One", artist="Found")
    artist = track.artist_links[0].artist_id
    offers.record(db, ana, "related", [Offer(f"a:{artist}", "related_artists", "artist:1"),
                                       Offer(f"t:{track.id}", "related_tracks", "track:1")], now=MORNING)  # fmt: skip
    h.listen(db, ana, _from(track, MORNING + timedelta(hours=1), "track:1", "related"))
    found = _read(db, ana, date(2026, 3, 1), date(2026, 3, 18))
    assert found[f"t:{track.id}"].selected and found[f"t:{track.id}"].played
    assert not found[f"a:{artist}"].selected


def test_radio_is_never_shown_and_says_so(db: Session) -> None:
    ana = h.make_user(db, "ana")
    track = h.song(db, "On the radio")
    offers.record(db, ana, "radio", [Offer(f"t:{track.id}", "track_radio", "track:1")], now=MORNING)
    h.listen(db, ana, _from(track, MORNING + timedelta(minutes=5), "track:1", "radio"))
    answer = h.ask(
        db, ana, ["offered", "shown", "played", "chosen_rate"], dataset="recommendations", period="month"
    )
    assert h.totals(answer) == {"offered": 1, "shown": None, "played": 1, "chosen_rate": None}
    assert {c["key"]: (c["known"], c["total"]) for c in answer["coverage"]}["shown"] == (0, 1)


# --- rates, restrictions, drill ---------------------------------------------------------------------------------------------


def test_rates_need_twenty(db: Session) -> None:
    ana = h.make_user(db, "ana")
    tracks = [h.song(db, f"Song {n}") for n in range(24)]
    many, few = tracks[:20], tracks[20:]
    offers.record(db, ana, "mix", [Offer(f"t:{t.id}", "daily_mix", "daily-1") for t in many]
                  + [Offer(f"t:{t.id}", "mood_mix", "mood-calm") for t in few], now=MORNING)  # fmt: skip
    offers.shown(db, ana, [("mix", "daily-1"), ("mix", "mood-calm")], now=MORNING)
    h.listen(db, ana, *(_from(t, MORNING + timedelta(minutes=5 * n)) for n, t in enumerate(many[:5])),
             _from(few[0], MORNING + timedelta(hours=4), "mood-calm"))  # fmt: skip
    answer = h.ask(db, ana, ["shown", "selected", "not_chosen", "chosen_rate"], ["algorithm"], dataset="recommendations", period="month")  # fmt: skip
    assert h.rows(answer, "selected") == {"daily_mix": 5, "mood_mix": 1}
    assert h.rows(answer, "not_chosen") == {"daily_mix": 15, "mood_mix": 3}
    assert h.rows(answer, "chosen_rate") == {"daily_mix": 25.0, "mood_mix": None}  # 5 of 20; 4 say nothing
    behind = h.tracks_behind(db, ana, h_items("recommendations", {"all": [
        {"field": "algorithm", "op": "eq", "value": "mood_mix"}, {"field": "outcome", "op": "eq", "value": "not_chosen"}]}))  # fmt: skip
    assert {i["title"] for i in behind["items"]} == {t.title for t in few[1:]} and behind["total"] == 3


def h_items(dataset: str, filters: dict[str, Any] | None, period: str = "month") -> Any:
    from sonara.services.insights.query import ItemsRequest, Period

    return ItemsRequest(dataset=dataset, filters=filters, period=Period(preset=period))


def test_what_somebody_may_not_see_is_left_out(db: Session) -> None:
    ana = h.make_user(db, "ana", hide_explicit=True)
    clean, explicit = h.song(db, "Clean"), h.song(db, "Not for Ana", explicit=True)
    offers.record(
        db, ana, "mix", [Offer(f"t:{t.id}", "daily_mix", "daily-1") for t in (clean, explicit)], now=MORNING
    )
    answer = h.ask(db, ana, ["offered"], dataset="recommendations", period="month")
    assert h.totals(answer) == {"offered": 1}
    assert [w["code"] for w in answer["warnings"]] == ["hidden"]
    behind = h.tracks_behind(db, ana, h_items("recommendations", None))
    assert [i["title"] for i in behind["items"]] == ["Clean"] and "Not for Ana" not in json.dumps(behind)


# --- how long it is kept ------------------------------------------------------------------------------------------------------


def test_old_offers_become_sums_and_the_numbers_stay(db: Session) -> None:
    ana = h.make_user(db, "ana")
    h.set_settings(db, retention={"offers": 30})
    tracks = [h.song(db, f"Old {n}") for n in range(3)]
    old = datetime(2026, 1, 5, 9, tzinfo=UTC)
    offers.record(db, ana, "mix", [Offer(f"t:{t.id}", "daily_mix", "daily-1") for t in tracks], now=old)
    offers.shown(db, ana, [("mix", "daily-1")], now=old)
    h.listen(
        db,
        ana,
        _from(tracks[0], old + timedelta(minutes=5)),
        _from(tracks[1], old + timedelta(minutes=9), ms=2_000),
    )
    question: dict[str, Any] = {"dataset": "recommendations", "period": (date(2026, 1, 1), date(2026, 3, 18))}
    metrics = ["offered", "shown", "selected", "played", "skipped", "not_chosen"]
    before = h.totals(h.ask(db, ana, metrics, **question))
    assert before == {"offered": 3, "shown": 3, "selected": 2, "played": 1, "skipped": 1, "not_chosen": 1}
    offers.record(db, ana, "mix", [Offer(f"t:{tracks[2].id}", "daily_mix", "daily-1")], now=MORNING)
    assert retention._retention(db, NOW) == 3
    db.commit()
    assert [r.month for r in _offers(db, ana)] == [date(2026, 3, 1)]
    summed = db.scalars(select(RecommendationOfferDay)).one()
    assert (summed.day, summed.offered, summed.shown, summed.selected, summed.played, summed.skipped) == (date(2026, 1, 5), 3, 3, 2, 1, 1)  # fmt: skip
    after = h.ask(db, ana, metrics, ["month"], **question)
    assert h.rows(after, "offered") == {"2026-01": 3, "2026-02": 0, "2026-03": 1}
    assert h.rows(after, "selected")["2026-01"] == 2
    assert retention._retention(db, NOW) == 0


def test_sums_are_not_kept_for_somebody_without_a_history(db: Session) -> None:
    ana = h.make_user(db, "ana")
    offers.record(
        db, ana, "mix", [Offer("t:1", "daily_mix", "daily-1")], now=datetime(2025, 1, 1, tzinfo=UTC)
    )
    ana.history_enabled = False
    db.commit()
    assert retention._retention(db, NOW) == 1
    assert _offers(db, ana) == [] and db.scalars(select(RecommendationOfferDay)).all() == []


def test_they_follow_a_merge(db: Session) -> None:
    from sonara.services.insights import merges

    ana = h.make_user(db, "ana")
    kept, gone = h.song(db, "Kept"), h.song(db, "Gone")
    offers.record(db, ana, "mix", [Offer(f"t:{kept.id}", "daily_mix", "daily-1"), Offer(f"t:{gone.id}", "daily_mix", "daily-2"),
                                   Offer(f"t:{gone.id}", "on_repeat", "on-repeat")], now=MORNING)  # fmt: skip
    offers.shown(db, ana, [("mix", "daily-2")], now=MORNING)
    merges.merged(db, "track", gone.id, kept.id)
    db.commit()
    rows = {r.algorithm: r for r in _offers(db, ana)}
    assert {r.recording_key for r in rows.values()} == {f"t:{kept.id}"}
    assert (rows["daily_mix"].times, rows["daily_mix"].sets, rows["daily_mix"].shown_at) == (
        2,
        ["daily-1", "daily-2"],
        MORNING,
    )


def test_a_module_that_goes_takes_its_name_along(db: Session) -> None:
    ana = h.make_user(db, "ana")
    offers.record(db, ana, "discover", [Offer("x:1", "new_for_you", "new_for_you", ("mod_a",)),
                                        Offer("x:2", "new_for_you", "new_for_you", ("mod_a", "deezer"))], now=MORNING)  # fmt: skip
    for providers, count in ((["mod_a"], 4), (["mod_a", "deezer"], 2), (["deezer"], 3)):
        db.add(RecommendationOfferDay(user_id=ana.id, day=date(2025, 1, 1), surface="discover", algorithm="new_for_you",
                                      algorithm_version=1, providers=tuple(providers), offered=count))  # fmt: skip
    db.commit()
    offers.module_removed(db, "mod_a")
    db.commit()
    assert {r.recording_key: r.providers for r in _offers(db, ana)} == {"x:2": ["deezer"]}
    assert [(d.providers, d.offered) for d in db.scalars(select(RecommendationOfferDay))] == [
        (("deezer",), 5)
    ]


# --- through the API ------------------------------------------------------------------------------------------------------------


@pytest.fixture
def people(client: TestClient, app: Any, db: Session) -> dict[str, Any]:
    complete_setup(client)
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    for n in range(16):
        track = h.song(
            db, f"Song {n}", artist=f"Artist {n % 5}", genres=["Test pop"], moods=["dark"], file=True
        )
        h.listen(db, ana, Listen(track, utcnow() - timedelta(days=1, minutes=5 * n)))
        h.listen(db, ana, Listen(track, utcnow() - timedelta(days=2, minutes=5 * n)))
    return {"ana": ana, "ben": ben, "api": login(TestClient(app), "ana", h.PASSWORD), "ben_api": login(TestClient(app), "ben", h.PASSWORD)}  # fmt: skip


def test_home_radio_and_related_remember_what_they_offer(people: dict[str, Any], db: Session) -> None:
    api, ana = people["api"], people["ana"]
    home = api.get(f"{API}/recommendations/home").json()
    names = {m["id"]: m["track_count"] for s in home["sections"] for m in s["mixes"]}
    assert "on-repeat" in names
    rows = _offers(db, ana)
    assert {r.surface for r in rows} == {"mix"}
    assert sum(1 for r in rows if r.algorithm == "on_repeat") == names["on-repeat"]
    times = {r.recording_key: r.times for r in rows if r.algorithm == "on_repeat"}
    api.get(f"{API}/recommendations/home")  # from the day's cache: no new list
    assert {r.recording_key: r.times for r in _offers(db, ana) if r.algorithm == "on_repeat"} == times

    seed = uuid.UUID(next(iter(times))[2:])
    radio = api.get(f"{API}/radio/track/{seed}").json()["tracks"]
    api.get(f"{API}/radio/track/{seed}", params={"purpose": "autoplay", "exclude": [str(seed)]})
    by = {(r.surface, r.algorithm) for r in _offers(db, ana)}
    assert {("radio", "track_radio"), ("autoplay", "autoplay")} <= by
    offered = {r.recording_key for r in _offers(db, ana) if r.surface == "radio"}
    assert offered == {f"t:{t['id']}" for t in radio} - {
        f"t:{seed}"
    }  # the song it started from isn't a recommendation

    panel = api.get(f"{API}/radio/track/{seed}", params={"purpose": "related", "limit": 12}).json()["tracks"]
    similar = [r for r in _offers(db, ana) if r.surface == "related"]
    assert {r.algorithm for r in similar} == {"related_tracks"} and similar[0].sets == [f"track:{seed}"]
    assert {r.recording_key for r in similar} == {f"t:{t['id']}" for t in panel} - {f"t:{seed}"}

    artist = radio[0]["artists"][0]["id"]
    related = api.get(f"{API}/artists/{artist}/related").json()["items"]
    assert related and {r.recording_key for r in _offers(db, ana) if r.algorithm == "related_artists"} == {
        f"a:{a['id']}" for a in related
    }
    assert _offers(db, people["ben"]) == []


def test_saying_what_was_on_the_screen(people: dict[str, Any], db: Session) -> None:
    api = people["api"]
    api.get(f"{API}/recommendations/home")
    url = f"{API}/insights/offers/shown"
    body = {"lists": [{"surface": "mix", "set": "on-repeat"}]}
    marked = api.post(url, json=body).json()["recordings"]
    assert marked == sum(1 for r in _offers(db, people["ana"]) if r.shown_at) > 0
    assert people["ben_api"].post(url, json=body).json() == {"recordings": 0}
    for wrong in (
        {"lists": []},
        {"lists": [{"surface": "radio", "set": "x"}]},
        {"lists": [{"surface": "mix", "set": ""}]},
    ):
        assert api.post(url, json=wrong).status_code == 422
    h.set_preferences(db, people["ana"], record_outcomes=False)
    assert api.post(url, json=body).json() == {"recordings": 0}


def test_they_are_in_the_export_and_go_with_the_history(people: dict[str, Any], db: Session) -> None:
    api, ana = people["api"], people["ana"]
    api.get(f"{API}/recommendations/home")
    db.add(RecommendationOfferDay(user_id=ana.id, day=date(2025, 1, 1), surface="mix", algorithm="daily_mix", algorithm_version=1,
                                  providers=(), offered=7))  # fmt: skip
    db.commit()
    export = api.get(f"{API}/me/export").json()
    assert len(export["recommendations"]) == len(_offers(db, ana)) > 0
    assert (
        export["recommendations"][0]["surface"] == "mix" and export["recommendation_days"][0]["offered"] == 7
    )
    assert people["ben_api"].get(f"{API}/me/export").json()["recommendations"] == []
    assert (
        api.delete(
            f"{API}/me/history", params={"since": (utcnow() - timedelta(hours=1)).isoformat()}
        ).status_code
        == 204
    )
    db.expire_all()
    assert _offers(db, ana) == [] and db.scalars(select(RecommendationOfferDay)).one().offered == 7
    api.delete(f"{API}/me/history")
    db.expire_all()
    assert db.scalars(select(RecommendationOfferDay)).all() == []
