"""Phase 43, IP: deleting a selection of the listening history (``services/insights/{selection,privacy}.py``). Random
histories and random choices against a plain Python count of what must be left; that a preview says what a deletion takes;
and that a play's test (:meth:`Chosen.covers`) and the SQL say the same."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.models import Artist, ListeningEvent, Track, VaultDeletionRecord
from sonara.services import privacy
from sonara.services.insights import privacy as insights_privacy
from sonara.services.insights import selection as selections
from sonara.services.insights.selection import Chosen, Selection
from sonara.services.timemachine import aggregates, history, sealing
from tests.listening_worlds import NOW, Counted, World, answers, expected, same, split, world
from tests.timemachine_helpers import (
    Play,
    make_external,
    make_source,
    make_track,
    make_user,
    rebuild_now,
    seed_aggregate,
    seed_events,
)

BORDER = date(2026, 1, 1)


# --- the choice, in plain Python -----------------------------------------------------------------------------------------


def _artists(db: Session, w: World) -> dict[str, set[str]]:
    """Recording key to the names its plays count for, as ``listening_worlds`` made the tracks: Song n by Artist n % 5,
    every sixth with a guest; unmatched plays by what they say."""
    out = {}
    for n, track in enumerate(w.tracks):
        out[f"t:{track.id}"] = {f"artist {n % 5}"} | ({"guest"} if n % 6 == 0 else set())
    for e in w.events:
        if e.play.track is None:
            out[e.key] = {(e.play.artist or "").lower()}
    return out


def _draw(db: Session, w: World) -> tuple[Selection, Callable[[Counted], bool]]:
    """A random choice and the same as a test of one play."""
    rng, zone = w.rng, ZoneInfo(w.tz)
    made: dict[str, Any] = {}
    tests: list[Callable[[Counted], bool]] = []
    by_name = _artists(db, w)

    def moment() -> datetime:
        return datetime(2025, 2, 10, tzinfo=UTC) + timedelta(minutes=rng.randrange(490 * 1440))

    def whole(day: date, a: datetime, b: datetime) -> bool:
        start, end = (datetime.combine(d, time.min, tzinfo=zone) for d in (day, day + timedelta(days=1)))
        return a <= start and end <= b

    how = rng.random()
    if how < 0.35:
        a, b = sorted((moment(), moment()))
        made |= {"since": a, "until": b}
        tests.append(lambda e: whole(e.day, a, b) if e.day_only else a <= e.start < b)
    elif how < 0.7:
        first, last = sorted((moment().date(), moment().date()))
        made |= {"first_day": first, "last_day": last}
        lo, hi = (
            datetime.combine(d, time.min, tzinfo=zone).astimezone(UTC)
            for d in (first, last + timedelta(days=1))
        )
        tests.append(lambda e: first <= e.day <= last if e.day_only else lo <= e.start < hi)
    if rng.random() < 0.5:
        kind = rng.choice(("tracks", "artists", "albums", "recordings"))
        if kind == "tracks":
            some = rng.sample(w.tracks, 3)
            made["tracks"] = tuple(t.id for t in some)
            keys_ = {f"t:{t.id}" for t in some}
        elif kind == "artists":
            name = rng.choice(("Artist 1", "Guest"))
            made["artists"] = (db.scalar(select(Artist.id).where(Artist.name == name)),)
            keys_ = {k for k, names in by_name.items() if name.lower() in names}
        elif kind == "albums":
            made["albums"] = (w.tracks[2].album_id,)
            keys_ = {f"t:{t.id}" for t in w.tracks if t.album_id == w.tracks[2].album_id}
        else:
            keys_ = set(rng.sample(sorted({e.key for e in w.events}), 4))
            made["recordings"] = tuple(sorted(keys_))
        tests.append(lambda e: e.key in keys_)
    if rng.random() < 0.35:
        chosen = set(
            rng.sample(sorted({e.client for e in w.events if e.client}), 2)
        )  # what lists of devices show
        made["devices"] = tuple(sorted(chosen))
        tests.append(lambda e: e.client in chosen)
    elif rng.random() < 0.25:
        made["clients"] = ("web",)
        tests.append(lambda e: e.play.client == "web")
    if rng.random() < 0.3 or not tests:
        sources = {rng.choice(("native", "imported", str(w.sources[0].id)))}
        made["sources"] = tuple(sources)
        tests.append(lambda e: e.source in sources)
    return Selection(**made), lambda e: all(t(e) for t in tests)


def _left(events: list[Counted], gone: Callable[[Counted], bool], sealed: date = date.min) -> list[Counted]:
    """What is still there. A play of which one part went is judged by the other, unless one of them is summarized."""
    kept = [e for e in events if not gone(e)]
    went = [e for e in events if gone(e) and e.day >= sealed]
    second_gone = {e.play.event_id for e in went if e.play.event_id}
    first_gone = {e.play.continued_by for e in went if e.play.continued_by}
    out = []
    for e in kept:
        p = e.play
        enough = (p.played_ms or 0) >= 30_000
        heard = p.covered_ms if p.covered_ms is not None else p.played_ms or 0
        alone = {"continued_by": None, "detail": None, "counted": enough, "skipped": not enough,
                 "completed": enough and heard >= 180_000}  # fmt: skip
        if e.day >= sealed and p.continued_by in second_gone:
            e = replace(e, play=replace(p, **alone), continued=False)
        elif e.day >= sealed and p.event_id in first_gone:
            e = replace(e, play=replace(p, **alone))
        out.append(e)
    return out


def _scope(db: Session, w: World) -> history.HistoryScope:
    db.expire_all()
    return history.statistics_scope(db, w.user, ensure=False, now=NOW)


def _link(db: Session, w: World) -> None:
    """Plays that went on as players report them and Sonara judges them: the second part says which one it goes on from and
    counts by the time of both, the first is no play of its own."""
    db.execute(text("""UPDATE listening_events n SET detail = n.detail || jsonb_build_object('continues', f.client_event_id),
  counted = n.counted OR f.counted, skipped = n.skipped AND NOT f.counted
FROM listening_events f WHERE f.user_id = n.user_id AND f.continued_by = n.client_event_id"""))  # fmt: skip
    db.execute(text("""UPDATE listening_events SET counted = false, completed = false, skipped = false
WHERE continued_by IS NOT NULL"""))  # fmt: skip
    db.commit()
    firsts = {e.play.continued_by: e for e in w.events if e.play.continued_by}
    for i, e in enumerate(w.events):
        if e.play.event_id in firsts:
            counted = e.play.counted or firsts[e.play.event_id].play.counted
            w.events[i] = replace(e, play=replace(e.play, counted=counted, skipped=not counted, completed=e.play.completed and counted))  # fmt: skip
            firsts[e.play.event_id].continued = counted
    for e in firsts.values():  # nobody calls a part of a play skipped
        e.play.skipped = False


@pytest.mark.parametrize("seed", range(20, 44))
def test_what_is_left_is_what_wasnt_chosen(db: Session, seed: int) -> None:
    """Every number of the reader afterwards is the plain count of the plays that weren't chosen, from the rollups and from
    the plays; the preview said how many would go."""
    w = world(db, seed, events=260)
    _link(db, w)
    privacy.rebuild_track_statistics(db, w.user.id)
    if seed % 3:
        rebuild_now(db, w.user, now=NOW)
    wanted, test = _draw(db, w)
    victims = [e for e in w.events if test(e)]

    before = insights_privacy.preview(db, w.user, wanted)
    assert (before.events, before.plays, before.listened_ms, before.recordings) == (
        len(victims), sum(e.is_play for e in victims), sum(e.play.played_ms or 0 for e in victims),
        len({e.key for e in victims}),
    )  # fmt: skip
    assert db.scalar(select(func.count()).select_from(ListeningEvent)) == len(w.events)  # nothing went yet

    _covers(db, w, wanted, test)
    done = insights_privacy.delete(db, w.user, wanted, confirm=before.events)
    db.commit()
    assert (done.events, done.plays, done.listened_ms) == (before.events, before.plays, before.listened_ms)
    left = _left(w.events, test)
    same(answers(db, _scope(db, w)), expected(left), "deleted")
    rebuild_now(db, w.user, now=NOW)
    same(answers(db, _scope(db, w)), expected(left), "counted again")
    assert _plays(db, w) == _expected_plays(left)
    assert insights_privacy.preview(db, w.user, wanted).events == 0


def _covers(db: Session, w: World, wanted: Selection, test: Callable[[Counted], bool]) -> None:
    """The choice as a record tells it: it says the same of every play, also after being written down and read back."""
    chosen = selections.resolve(db, w.user, wanted)
    subject = chosen.subject(
        before=datetime(2100, 1, 1, tzinfo=UTC), sealed_before=None, ids=[], complete=False
    )
    again = selections.from_subject(subject)
    assert again is not None and replace(again, before=None, artists=chosen.artists) == chosen
    for e in w.events:
        device = selections.device_key(w.user.id, e.play.device_id, e.play.device_label, e.play.client)
        said = [c.covers(e.start, recording=e.key, device=device, client=e.play.client, source=e.source,
                         day_only=e.day_only) for c in (chosen, again)]  # fmt: skip
        assert said == [test(e), test(e)], e


def _plays(db: Session, w: World) -> dict[uuid.UUID, int]:
    rows = db.execute(text("SELECT track_id, play_count FROM user_track_statistics WHERE user_id = :u AND play_count > 0"),
                      {"u": w.user.id})  # fmt: skip
    return {r[0]: r[1] for r in rows}


def _expected_plays(events: list[Counted]) -> dict[uuid.UUID, int]:
    out: dict[uuid.UUID, int] = {}
    for e in events:
        if e.is_play and isinstance(e.play.track, Track):
            out[e.play.track.id] = out.get(e.play.track.id, 0) + 1
    return out


def _seal(db: Session, w: World) -> None:
    while (month := sealing.first_open_month(db, w.user.id, BORDER)) is not None:
        assert sealing.seal(db, w.user, month).status == "sealed"
        db.commit()


def _but_hours(found: dict[Any, Any]) -> dict[Any, Any]:
    """Of a summarized day only a part of which goes, the hours aren't known any more: its plays count as known to the
    day."""
    return {k: {n: c for n, c in v.items() if n != "day_precision"} if isinstance(v, dict) else v for k, v in found.items()}  # fmt: skip


@pytest.mark.parametrize("seed", range(50, 66))
def test_summarized_months_give_whole_days(db: Session, seed: int) -> None:
    """With everything before 2026 summarized: of those months whole days go, recordings and sources, and nothing that was
    chosen by what it was played on. The rest counts on as before."""
    w = world(db, seed, events=260)
    _link(db, w)
    rebuild_now(db, w.user, now=NOW)
    privacy.rebuild_track_statistics(db, w.user.id)
    _seal(db, w)
    wanted, test = _draw(db, w)
    zone = ZoneInfo(w.tz)
    chosen = selections.resolve(db, w.user, wanted)
    by_player = bool(wanted.devices or wanted.clients)

    def whole(day: date) -> bool:
        start, end = (datetime.combine(d, time.min, tzinfo=zone) for d in (day, day + timedelta(days=1)))
        return (chosen.since is None or start >= chosen.since) and (
            chosen.until is None or end <= chosen.until
        )

    def music_and_source(e: Counted) -> bool:
        return (chosen.recordings is None or e.key in chosen.recordings) and (
            chosen.sources is None or e.source in chosen.sources
        )

    def goes(e: Counted) -> bool:
        if e.day >= BORDER:
            return test(e)
        return not by_player and whole(e.day) and music_and_source(e)

    victims = [e for e in w.events if goes(e)]
    before = insights_privacy.preview(db, w.user, wanted)
    assert before.events == len(victims) and before.plays == sum(e.is_play for e in victims)
    assert before.summarized == sum(e.day < BORDER for e in victims)
    left_out = (
        [e for e in w.events if e.day < BORDER and whole(e.day) and music_and_source(e)] if by_player else []
    )
    said = {n["code"]: n["count"] for n in before.notes}
    assert said.get("summarized_stay") == (len(left_out) or None)

    insights_privacy.delete(db, w.user, wanted, confirm=before.events)
    db.commit()
    left = _left(w.events, goes, BORDER)
    for how in ("deleted", "counted again"):
        got, want = answers(db, _scope(db, w)), expected(left)
        for name in want:
            if name[0] in ("days", "played on"):
                assert _but_hours(got[name]) == _but_hours(want[name]), (how, name)
            elif name[0] == "totals":
                assert got[name][1:] == want[name][1:], (how, name)
                assert (got[name][0]["plays"], got[name][0]["listened_ms"]) == (
                    want[name][0]["plays"], want[name][0]["listened_ms"])  # fmt: skip
        rebuild_now(db, w.user, now=NOW)
    assert _plays(db, w) == _expected_plays(left)
    assert insights_privacy.preview(db, w.user, wanted).events == 0


# --- small histories, counted by hand --------------------------------------------------------------------------------


def _at(day: int, hour: int = 12, month: int = 5) -> datetime:
    return datetime(2026, month, day, hour, tzinfo=UTC)


def test_a_session_goes_whole_and_alone(db: Session) -> None:
    """Three songs on the desktop and two on the phone at the same time: choosing the desktop's session leaves the phone's,
    and the desktop's next one of the evening."""
    user = make_user(db, "listener", tz="UTC")
    song = [make_track(db, f"Song {n}") for n in range(6)]
    ids = seed_events(db, user, [
        Play(_at(1, 12), song[0], client="desktop"), Play(_at(1, 12) + timedelta(minutes=4), song[1], client="desktop"),
        Play(_at(1, 12) + timedelta(minutes=8), song[2], client="desktop"),
        Play(_at(1, 12) + timedelta(minutes=1), song[3], client="web"), Play(_at(1, 12) + timedelta(minutes=5), song[4], client="web"),
        Play(_at(1, 20), song[5], client="desktop"),
    ])  # fmt: skip
    wanted = Selection(sessions=(ids[0],))
    found = insights_privacy.preview(db, user, wanted)
    assert (found.events, found.plays, found.first_day, found.last_day) == (
        3,
        3,
        date(2026, 5, 1),
        date(2026, 5, 1),
    )
    insights_privacy.delete(db, user, wanted)
    assert set(db.scalars(select(ListeningEvent.id))) == {ids[3], ids[4], ids[5]}
    with pytest.raises(NotFound):
        insights_privacy.preview(db, user, wanted)  # it is gone
    with pytest.raises(NotFound):
        insights_privacy.preview(db, make_user(db, "other"), Selection(sessions=(ids[3],)))


def test_imported_play_counts_go_with_all_plays_of_a_song_or_a_source_only(db: Session) -> None:
    """An import said "Song was played 50 times" without dates. Deleting May 2026 can't touch that number; deleting the
    song, or everything from that import, takes it."""
    user = make_user(db, "listener", tz="UTC")
    song, other = make_track(db, "Song"), make_track(db, "Other")
    source, second = make_source(db, user, "Spotify"), make_source(db, user, "Last.fm", "lastfm")
    seed_events(db, user, [Play(_at(1), song), Play(_at(2), other)])
    for track, where, plays in ((song, source, 50), (other, source, 20), (other, second, 30)):
        seed_aggregate(db, user, where, plays=plays, track=track)

    def totals() -> list[int]:
        return sorted(db.scalars(text("SELECT play_count FROM imported_play_statistics")))

    month = insights_privacy.preview(
        db, user, Selection(first_day=date(2026, 5, 1), last_day=date(2026, 5, 31))
    )
    assert (month.events, month.imported_totals) == (2, 0)
    assert {"code": "totals_stay", "count": 3,
            "text": "3 imported play counts stay: they say how often something was played, not when or on what."} in month.notes  # fmt: skip
    insights_privacy.delete(db, user, Selection(tracks=(song.id,)))
    assert totals() == [20, 30]
    done = insights_privacy.delete(db, user, Selection(sources=(str(source.id),)))
    assert (done.events, done.imported_totals, totals()) == (0, 1, [30])
    plays = dict(db.execute(text("SELECT track_id, play_count FROM user_track_statistics")).all())
    assert plays == {other.id: 30}  # one native play beside 30 that were counted elsewhere: never a sum
    insights_privacy.delete(db, user, Selection())
    assert totals() == [] and db.scalar(select(func.count()).select_from(ListeningEvent)) == 0


def test_more_than_the_preview_said_is_refused(db: Session) -> None:
    user = make_user(db, "listener", tz="UTC")
    song = make_track(db, "Song")
    seed_events(db, user, [Play(_at(1), song), Play(_at(2), song)])
    wanted = Selection(tracks=(song.id,))
    assert insights_privacy.preview(db, user, wanted).events == 2
    seed_events(db, user, [Play(_at(3), song)])
    with pytest.raises(Conflict) as refused:
        insights_privacy.delete(db, user, wanted, confirm=2)
    assert refused.value.details == {"reason": "changed", "events": 3}
    db.rollback()
    assert db.scalar(select(func.count()).select_from(ListeningEvent)) == 3
    assert db.scalar(select(func.count()).select_from(VaultDeletionRecord)) == 0
    assert insights_privacy.delete(db, user, wanted, confirm=3).events == 3


def test_what_cannot_be_read_is_refused(db: Session) -> None:
    user = make_user(db, "listener", tz="UTC")
    for wrong, name in (
        (Selection(recordings=("q:1",)), "recordings"), (Selection(devices=("Phone",)), "devices"),
        (Selection(sources=("Spotify",)), "sources"), (Selection(since=_at(2), until=_at(1)), "until"),
        (Selection(first_day=date(2026, 5, 2), last_day=date(2026, 5, 1)), "until"),
        (Selection(clients=tuple(str(n) for n in range(201))), "clients"),
        (Selection(sessions=tuple(uuid.uuid4() for _ in range(51))), "sessions"),
    ):  # fmt: skip
        with pytest.raises(ValidationFailed) as refused:
            insights_privacy.preview(db, user, wrong)
        assert list((refused.value.details or {})["fields"]) == [name]


def test_someone_without_a_history(db: Session) -> None:
    user = make_user(db, "newcomer", tz="UTC")
    for wanted in (Selection(), Selection(since=_at(1)), Selection(clients=("web",))):
        found = insights_privacy.preview(db, user, wanted)
        assert (found.events, found.plays, found.recordings, found.first_day) == (0, 0, 0, None)
        assert insights_privacy.delete(db, user, wanted).events == 0


def test_only_ones_own_plays(db: Session) -> None:
    """The same song, the same import id, the same device name: nothing of anybody else is counted or goes."""
    one, two = make_user(db, "one", tz="UTC"), make_user(db, "two", tz="UTC")
    song = make_track(db, "Song", artist="Somebody")
    lost = make_external(db, "Lost", ["Somebody"])
    for user, plays in ((one, 2), (two, 5)):
        seed_events(
            db, user, [Play(_at(n + 1), song, device_label="Phone", client="web") for n in range(plays)]
        )
        seed_events(
            db, user, [Play(_at(20), source="imported", external=lost, title="Lost", artist="Somebody")]
        )
    artist = db.scalar(select(Artist.id).where(Artist.name == "Somebody"))
    for wanted, count in ((Selection(tracks=(song.id,)), 2), (Selection(devices=("l:Phone",)), 2),
                          (Selection(artists=(artist,)), 3), (Selection(sources=("imported",)), 1)):  # fmt: skip
        assert insights_privacy.preview(db, one, wanted).events == count
    insights_privacy.delete(db, one, Selection(artists=(artist,)))
    left = db.scalars(select(ListeningEvent.user_id)).all()
    assert list(left) == [two.id] * 6


def test_a_records_subject_names_nobody_and_no_device(db: Session) -> None:
    user = make_user(db, "listener", tz="UTC")
    song = make_track(db, "Song")
    seed_events(db, user, [Play(_at(1), song, device_label="Zora's phone", client="web"), Play(_at(2), song)])
    insights_privacy.delete(db, user, Selection(devices=("l:Zora's phone",)))
    record = db.scalars(select(VaultDeletionRecord)).one()
    assert record.kind == "listening_selection" and "Zora" not in str(record.subject)
    assert set(record.subject) == {"user_id", "before", "tz", "since", "until", "ids", "complete", "devices",
                                   "plays"}  # fmt: skip
    chosen = selections.from_subject(record.subject)
    assert chosen is not None and chosen.complete and len(chosen.ids) == 1
    assert chosen.same_play(_at(1), f"t:{song.id}", within=0) and not chosen.same_play(
        _at(2), f"t:{song.id}", within=60
    )


def test_a_subject_that_cant_be_read_deletes_nothing() -> None:
    good = Chosen(user_id=uuid.uuid4(), recordings=frozenset({f"t:{uuid.uuid4()}"}))
    subject = good.subject(before=_at(1), sealed_before=BORDER, ids=[uuid.uuid4()], complete=True)
    assert selections.from_subject(subject) is not None
    for broken in ({"tz": "Nowhere/Town"}, {"before": None}, {"since": "yesterday"}, {"recordings": ["q:1"]},
                   {"user_id": "me"}, {"sessions": [["native"]]}, {"sealed_before": "soon"}):  # fmt: skip
        assert selections.from_subject({**subject, **broken}) is None, broken


def test_a_large_selection_is_quick_and_complete(db: Session) -> None:
    """60,000 plays of 600 songs, 30,000 of them deleted: the record names 20,000 and the rest by what was chosen."""
    user = make_user(db, "listener", tz="UTC")
    songs = [make_track(db, f"Song {n}", artist=f"Artist {n % 20}") for n in range(100)]
    db.execute(text("""INSERT INTO listening_events (id, user_id, track_id, client_event_id, started_at, ended_at, played_ms,
  duration_ms, counted, completed, client)
SELECT gen_random_uuid(), :u, (CAST(:ids AS uuid[]))[1 + n % 100], 'n-' || n, timestamptz '2024-01-01' + n * interval '20 minutes',
  timestamptz '2024-01-01' + n * interval '20 minutes' + interval '3 minutes', 180000, 200000, true, true,
  CASE WHEN n % 2 = 0 THEN 'web' ELSE 'desktop' END FROM generate_series(1, 60000) n"""),
               {"u": user.id, "ids": [s.id for s in songs]})  # fmt: skip
    db.commit()
    rebuild_now(db, user, now=NOW)
    started = datetime.now(UTC)
    found = insights_privacy.preview(db, user, Selection(clients=("web",)))
    previewed = datetime.now(UTC)
    assert found.events == 30_000 and found.recordings == 50
    insights_privacy.delete(db, user, Selection(clients=("web",)), confirm=30_000)
    deleted = datetime.now(UTC)
    db.commit()
    assert (previewed - started).total_seconds() < 5 and (deleted - previewed).total_seconds() < 20
    subject = db.scalars(select(VaultDeletionRecord.subject)).one()
    chosen = selections.from_subject(subject)
    assert chosen is not None and not chosen.complete and len(chosen.ids) == selections.MAX_IDS
    assert db.scalar(select(func.count()).select_from(ListeningEvent)) == 30_000


def test_rollups_of_changed_months_go_at_once(db: Session) -> None:
    """Until the job has counted again, no sum still holds what was deleted."""
    user = make_user(db, "listener", tz="UTC")
    song, other = make_track(db, "Song"), make_track(db, "Other")
    seed_events(db, user, [Play(_at(1, month=3), song), Play(_at(1, month=4), other)])
    rebuild_now(db, user, now=NOW)
    insights_privacy.delete(db, user, Selection(tracks=(song.id,)))
    months = set(db.scalars(text("SELECT DISTINCT month FROM timemachine_months")))
    assert date(2026, 3, 1) not in months and date(2026, 4, 1) in months
    assert not db.scalar(text("SELECT count(*) FROM listening_hours WHERE day = '2026-03-01'"))
    assert aggregates.ROLLUPS and split([], 30) == []
