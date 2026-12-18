"""Sonara Time Machine (Phase 41), the rediscovery area: Forgotten Favorites (the spec's example, uncertainty, states,
scores and evidence, quiet runs and events, rediscovery), milestones (stored kinds, dates moving earlier on an older
import while the id stays, events for the last two days only), first known listens, missing recordings (every
reason, actions by permission, ignoring, the wishlist, the run's event) and artist journeys (restrictions, Watch
releases after the last listen, the share snapshot). Nothing here contacts the internet.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound
from sonara.core.timeutil import utcnow
from sonara.models import (
    Composition,
    Favorite,
    Genre,
    ListeningEvent,
    MigrationJob,
    Playlist,
    RecordingRelationship,
    TimeMachineComparison,
    TimeMachineExclusion,
    TimeMachineForgotten,
    TimeMachineMilestone,
    TimeMachineRun,
    TrackGenre,
    User,
    UserRating,
    WishlistItem,
)
from sonara.schemas.collections import RequirementItemIn
from sonara.services import hooks
from sonara.services.collections import requirements
from sonara.services.collections import service as collections_service
from sonara.services.timemachine import (
    artists,
    coverage,
    forgotten,
    history,
    milestones,
    missing,
    periods,
    rediscovery,
    shares,
)
from tests.timemachine_helpers import (
    Play,
    make_album,
    make_external,
    make_source,
    make_track,
    make_user,
    rebuild_now,
    seed_events,
    set_prefs,
)

pytestmark = pytest.mark.integration


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    """Hook events as they would leave the server (``events.emit`` cleans them first)."""
    out: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(hooks, "emit", lambda db, name, payload, **kw: out.append((name, payload)))
    return out


def at(y: int, m: int, d: int, h: int = 12) -> datetime:
    return datetime(y, m, d, h, tzinfo=UTC)


def ago(days: int, hour: int = 12) -> datetime:
    now = utcnow()
    return datetime(now.year, now.month, now.day, hour, tzinfo=UTC) - timedelta(days=days)


def names(found: list[tuple[str, dict[str, Any]]], event: str) -> list[dict[str, Any]]:
    return [p for n, p in found if n == event]


def imported(db: Session, user: User, plays: list[Play]) -> list[uuid.UUID]:
    """Plays imported by a Migration job (an import since the previous run makes the next run quiet)."""
    source = make_source(db, user)
    job = MigrationJob(owner_id=user.id, source_id=source.id, kind="import", state="completed",
                       finished_at=utcnow())  # fmt: skip
    db.add(job)
    db.commit()
    for p in plays:
        p.source = source
    ids = seed_events(db, user, plays)
    db.execute(
        ListeningEvent.__table__.update().where(ListeningEvent.id.in_(ids)).values(migration_job_id=job.id)
    )
    db.commit()
    return ids


# --- forgotten favorites --------------------------------------------------------------------------------------------


def test_the_spec_example_is_a_candidate_and_uncertain_while_history_is_off(
    db: Session, sent: list[tuple[str, dict[str, Any]]]
) -> None:
    user = make_user(db, "fan")
    old = make_track(db, "Old Love", artist="Alpha", album="Then")
    now_song = make_track(db, "Now Song", artist="Beta")
    seed_events(db, user, [Play(at(2017, 1 + i % 12, 1 + i % 28), old) for i in range(80)]
                + [Play(ago(d), now_song) for d in (3, 10, 40)])  # fmt: skip
    summary = forgotten.compute(db, user)
    db.commit()
    rows = forgotten.candidates(db, user)
    assert [r.recording_key for r in rows] == [f"t:{old.id}"]
    row = rows[0]
    assert row.state == "candidate" and not row.uncertain and row.uncertain_reason is None
    ev = row.evidence
    assert ev["plays"] == 80 and ev["peak"] == {"start": "2017-01", "end": "2017-12", "plays": 80}
    assert ev["last_played_on"].startswith("2017-12") and ev["days_since"] > 5 * 365
    assert ev["kinds"] == ["played"] and ev["recent_plays"] == 0 and ev["first_played_month"] == "2017-01"
    # the most played artist is someone else: affinity is Alpha's plays against Alpha's (the top artist)
    assert ev["affinity"] == 1.0 and ev["artist_id"] is not None and row.score > 0
    # the first computation is quiet (no per-item events)
    assert summary["quiet"] and names(sent, "timemachine.forgotten_favorite_discovered") == []
    # history collection off: the recent plays may be missing, so it's uncertain (and never announced)
    user.history_enabled = False
    db.commit()
    forgotten.compute(db, user)
    db.commit()
    row = forgotten.candidates(db, user)[0]
    assert row.uncertain and row.uncertain_reason == "history_off"
    assert names(sent, "timemachine.forgotten_favorite_discovered") == []


def test_uncertain_when_a_pause_reaches_the_recent_window_or_nothing_recent_is_known(db: Session) -> None:
    user = make_user(db, "pauser")
    old = make_track(db, "Gone", artist="Gamma")
    seed_events(db, user, [Play(at(2018, 3, 1 + i), old) for i in range(12)])
    forgotten.compute(db, user)
    assert forgotten.candidates(db, user)[0].uncertain_reason == "recent_history_incomplete"
    other = make_track(db, "Fresh", artist="Delta")
    seed_events(db, user, [Play(ago(5), other)])
    coverage.record_pause(db, user.id, enabled=False, at=ago(300))
    coverage.record_pause(db, user.id, enabled=True, at=ago(60))
    db.commit()
    forgotten.compute(db, user)
    assert forgotten.candidates(db, user)[0].uncertain_reason == "history_paused"


def test_thresholds_boosts_and_states(db: Session, sent: list[tuple[str, dict[str, Any]]]) -> None:
    user = make_user(db, "states")
    loved = make_track(db, "Loved", artist="Echo")
    plain = make_track(db, "Plain", artist="Echo")
    few = make_track(db, "Few", artist="Echo")
    recent = make_track(db, "Recent", artist="Echo")
    seed_events(db, user, [Play(at(2019, 5, 1 + i), loved) for i in range(20)]
                + [Play(at(2019, 6, 1 + i), plain) for i in range(20)]
                + [Play(at(2019, 7, 1 + i), few) for i in range(5)]  # below min_plays
                + [Play(at(2019, 8, 1 + i), recent) for i in range(20)] + [Play(ago(2), recent)])  # fmt: skip
    db.add(Favorite(user_id=user.id, entity_type="track", entity_id=loved.id, created_at=at(2019, 5, 2)))
    db.add(UserRating(user_id=user.id, track_id=loved.id, rating=5))
    db.add(Favorite(user_id=user.id, entity_type="track", entity_id=plain.id, created_at=at(2020, 1, 1),
                    date_known=False))  # fmt: skip
    db.commit()
    forgotten.compute(db, user)
    db.commit()
    rows = forgotten.candidates(db, user)
    assert [r.recording_key for r in rows] == [f"t:{loved.id}", f"t:{plain.id}"]
    assert rows[0].evidence["kinds"] == ["played", "favorite", "rating"]
    assert rows[0].evidence["rating_label"] == "Your rating today" and rows[0].evidence["favorite_since"]
    assert rows[1].evidence["kinds"] == ["played"]  # a favorite whose date isn't known is no evidence
    assert rows[0].score > rows[1].score
    # dismissed survives recomputation; restored comes back; surfaced is kept
    forgotten.dismiss(db, user, f"t:{loved.id}")
    forgotten.surface(db, [rows[1]])
    db.commit()
    forgotten.compute(db, user)
    db.commit()
    assert [r.state for r in forgotten.candidates(db, user)] == ["surfaced"]
    assert [r.recording_key for r in forgotten.candidates(db, user, state="dismissed")] == [f"t:{loved.id}"]
    assert forgotten.restore(db, user, f"t:{loved.id}").state == "candidate"
    # thresholds: more plays needed now, so the active candidates go (none qualifies)
    set_prefs(db, user, forgotten={"min_plays": 50, "min_days_since": 365, "max_recent_plays": 0,
                                   "recent_days": 180, "min_affinity": 0.0, "periods": []})  # fmt: skip
    forgotten.compute(db, user)
    db.commit()
    assert forgotten.candidates(db, user) == []
    # someone else's key: 404
    with pytest.raises(NotFound):
        forgotten.dismiss(db, make_user(db, "stranger"), f"t:{plain.id}")


def test_events_after_the_first_run_and_none_after_an_import(
    db: Session, sent: list[tuple[str, dict[str, Any]]]
) -> None:
    user = make_user(db, "events")
    first = make_track(db, "First", artist="Foxtrot")
    seed_events(db, user, [Play(at(2016, 1, 1 + i), first) for i in range(15)] + [Play(ago(1), first)])
    forgotten.compute(db, user)  # first run: quiet (the recent play keeps it from qualifying anyway)
    db.commit()
    tracks = [make_track(db, f"Song {n}", artist="Foxtrot") for n in range(5)]
    seed_events(db, user, [Play(at(2016, 2 + n, 1 + i), t) for n, t in enumerate(tracks) for i in range(12)])
    summary = forgotten.compute(db, user)
    db.commit()
    found = names(sent, "timemachine.forgotten_favorite_discovered")
    assert summary["new"] == 5 and len(found) == 3  # at most three per run
    assert set(found[0]) == {"forgotten_id", "track_id", "recording_key", "plays", "last_played_on"}
    assert found[0]["plays"] == 12 and len(found[0]["last_played_on"]) == 10
    announced = {p["recording_key"] for p in found}
    assert {r.recording_key for r in forgotten.candidates(db, user, state="surfaced")} == announced
    # an import since the previous run: quiet
    more = make_track(db, "Imported", artist="Foxtrot")
    imported(db, user, [Play(at(2015, 3, 1 + i), more) for i in range(12)])
    summary = forgotten.compute(db, user)
    db.commit()
    assert (
        summary["quiet"]
        and summary["new"] == 1
        and len(names(sent, "timemachine.forgotten_favorite_discovered")) == 3
    )


def test_playing_a_surfaced_favorite_again_is_a_rediscovery_once(
    db: Session, sent: list[tuple[str, dict[str, Any]]], dispatched: list[tuple[str, dict[str, Any]]]
) -> None:
    user = make_user(db, "again")
    song = make_track(db, "Again", artist="Golf")
    seed_events(db, user, [Play(at(2015, 4, 1 + i), song) for i in range(12)])
    forgotten.compute(db, user)
    row = forgotten.candidates(db, user)[0]
    forgotten.surface(db, [row], now=ago(3))
    db.commit()
    assert forgotten.detect_rediscovered(db, user) == 0
    seed_events(db, user, [Play(ago(1), song)])
    assert forgotten.detect_rediscovered(db, user) == 1
    db.commit()
    assert forgotten.candidates(db, user, state="rediscovered")[0].rediscovered_at is not None
    found = names(sent, "timemachine.memory_rediscovered")
    assert found == [{"forgotten_id": str(row.id), "track_id": str(song.id), "recording_key": f"t:{song.id}",
                      "date": (utcnow() - timedelta(days=1)).date().isoformat()}]  # fmt: skip
    assert forgotten.detect_rediscovered(db, user) == 0  # once
    assert len(names(sent, "timemachine.memory_rediscovered")) == 1
    # the daily run also queues the rediscovery computations that are due (here: milestones, missing, forgotten)
    db.commit()
    assert set(rediscovery.queue_due(db, user)) == {"milestones", "missing"}  # forgotten favorites are fresh


def test_rediscovery_in_imported_history_only_sends_no_event(
    db: Session, sent: list[tuple[str, dict[str, Any]]]
) -> None:
    user = make_user(db, "importer")
    song = make_track(db, "Elsewhere", artist="Hotel")
    seed_events(db, user, [Play(at(2014, 4, 1 + i), song) for i in range(12)])
    forgotten.compute(db, user)
    forgotten.surface(db, forgotten.candidates(db, user), now=ago(5))
    db.commit()
    imported(db, user, [Play(ago(2), song)])
    assert forgotten.detect_rediscovered(db, user) == 1
    assert names(sent, "timemachine.memory_rediscovered") == []


def test_excluding_keeps_the_recording_out_of_time_machine(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara.services.timemachine import events

    changed: list[uuid.UUID] = []
    monkeypatch.setattr(events, "coverage_updated", lambda db_, user_id, **_: changed.append(user_id))
    user = make_user(db, "excluder")
    song = make_track(db, "Out", artist="India")
    seed_events(db, user, [Play(at(2013, 4, 1 + i), song) for i in range(12)])
    forgotten.compute(db, user)
    rebuild_now(db, user)
    db.add(
        TimeMachineComparison(
            user_id=user.id, cache_key="k", result={}, expires_at=utcnow() + timedelta(days=1)
        )
    )
    db.flush()
    changed.clear()  # the rebuild's own
    row = forgotten.exclude(db, user, f"t:{song.id}")
    db.commit()
    # through the exclusions API: labelled, the stored comparisons cleared, the coverage refetched
    assert (row.kind, row.reason, row.ref_key, row.label) == (
        "recording",
        "excluded",
        f"t:{song.id}",
        "Out — India",
    )
    assert db.scalar(select(TimeMachineComparison).where(TimeMachineComparison.user_id == user.id)) is None
    assert changed == [user.id]
    # ignoring it in Missing recordings later keeps it excluded (one row)
    assert rediscovery.add_exclusion(db, user, f"t:{song.id}", "missing_ignored").id == row.id
    assert row.reason == "excluded"
    assert db.scalars(select(TimeMachineExclusion).where(TimeMachineExclusion.user_id == user.id)).all() == [
        row
    ]
    assert forgotten.candidates(db, user) == []
    sc = history.scope(db, user, ensure=False)
    assert history.recordings(db, sc, date(2013, 1, 1), date(2013, 12, 31)) == []


def test_restricted_candidates_are_hidden(db: Session) -> None:
    user = make_user(db, "restricted", hide_explicit=True)
    song = make_track(db, "Rude", artist="Juliet", explicit=True)
    seed_events(db, user, [Play(at(2013, 4, 1 + i), song) for i in range(12)])
    summary = forgotten.compute(db, user)
    assert summary["hidden"] == 1 and forgotten.candidates(db, user) == []


def test_the_overview_block_features_one_certain_candidate(db: Session) -> None:
    from sonara.services.timemachine import overview

    user = make_user(db, "viewer")
    song = make_track(db, "Feature", artist="Kilo")
    other = make_track(db, "Now", artist="Lima")
    seed_events(db, user, [Play(at(2012, 4, 1 + i), song) for i in range(12)] + [Play(ago(3), other)])
    sc = history.scope(db, user)
    assert all(b["name"] != "rediscovered" for b in overview.build(db, user, sc)["blocks"])
    forgotten.compute(db, user)
    block = next(b for b in overview.build(db, user, sc)["blocks"] if b["name"] == "rediscovered")
    featured = block["data"]["featured"]
    assert featured["key"] == f"t:{song.id}" and featured["forgotten"]["state"] == "surfaced"


# --- milestones -----------------------------------------------------------------------------------------------------


def _genre(db: Session, name: str, parent: Genre | None = None) -> Genre:
    row = Genre(
        name=name, slug=f"{name.lower()}-{uuid.uuid4().hex[:6]}", parent_id=parent.id if parent else None
    )
    db.add(row)
    db.flush()
    return row


def test_milestones_are_stored_with_provenance_and_move_earlier_keeping_their_id(
    db: Session, sent: list[tuple[str, dict[str, Any]]]
) -> None:
    user = make_user(db, "counter")
    rock = _genre(db, "Rockish")
    punk = _genre(db, "Punkish", rock)
    a = make_track(db, "A", artist="Mike")
    b = make_track(db, "B", artist="November", featured=["Oscar"])
    db.add(TrackGenre(track_id=b.id, genre_id=punk.id, source="user"))
    db.add(Favorite(user_id=user.id, entity_type="track", entity_id=a.id, created_at=at(2021, 2, 1)))
    db.add(Playlist(owner_id=user.id, name="Mine", kind="custom", position="a0"))
    db.commit()
    plays = [Play(at(2020, 1, 1, 8), a)] + [Play(at(2020, 1, 2) + timedelta(minutes=i), b) for i in range(60)]
    plays += [Play(date(2020, 2, 1), a, precision="day") for _ in range(30)]  # day precision
    plays += [Play(at(2020, 3, 1) + timedelta(minutes=i), a) for i in range(20)]
    seed_events(db, user, plays)
    summary = milestones.compute(db, user)
    db.commit()
    rows = {(m.kind, m.subject_key): m for m in milestones.list_milestones(db, user)}
    first = rows[("first_event", "total")]
    assert first.occurred_at == at(2020, 1, 1, 8) and first.subject_id == a.id and first.precision == "second"
    hundred = rows[("plays_100", "total")]
    # the 100th play is the 9th of March's plays (1 + 60 + 30 before it)
    assert hundred.occurred_at == at(2020, 3, 1) + timedelta(minutes=8) and hundred.evidence["count"] == 100
    top = rows[("top_day", "total")]
    assert top.precision == "day"
    assert top.evidence == {"day": "2020-01-02", "plays": 60, "listened_ms": 60 * 180_000}
    artists_first = {m.label: m for (k, _), m in rows.items() if k == "first_artist"}
    assert set(artists_first) == {"Mike", "November", "Oscar"} and artists_first["Oscar"].occurred_at == at(
        2020, 1, 2
    )
    genre = rows[("first_genre", str(rock.id))]  # the top-level genre
    assert genre.label == "Rockish" and genre.occurred_at == at(2020, 1, 2)
    assert rows[("first_favorite", "total")].subject_id == a.id
    assert rows[("first_playlist", "total")].label == "Mine"
    # the longest reconstructed session: January 2nd's 60 plays, three minutes each, a minute apart
    longest = rows[("longest_session", "total")]
    assert (
        longest.occurred_at == at(2020, 1, 2)
        and longest.precision == "second"
        and longest.source_key == "native"
    )
    assert (
        longest.evidence["minutes"] == 62.0
        and longest.evidence["plays"] == 60
        and summary["sessions_through"]
    )
    assert summary["quiet"] and names(sent, "timemachine.milestone_discovered") == []
    # copy and day precision on the way out
    out = milestones.out(rows[("first_event", "total")], "UTC")
    assert out["first_known"] and out["title"] == "First known listen" and out["day"] == "2020-01-01"
    assert milestones.out(top, "UTC")["occurred_at"] is None
    # an older import moves the first listen earlier: same id, new date, no events (quiet)
    old_id = first.id
    imported(db, user, [Play(date(2018, 5, 5), a, precision="day")])
    milestones.compute(db, user)
    db.commit()
    moved = db.scalar(select(TimeMachineMilestone).where(TimeMachineMilestone.user_id == user.id,
                                                         TimeMachineMilestone.kind == "first_event"))  # fmt: skip
    assert moved is not None and moved.id == old_id and moved.occurred_at == at(2018, 5, 5, 0)
    assert moved.precision == "day" and milestones.out(moved, "UTC")["imported"] is True
    assert names(sent, "timemachine.milestone_discovered") == []
    # filters
    assert [m.kind for m in milestones.list_milestones(db, user, kinds=["plays_100"])] == ["plays_100"]
    in_jan = milestones.list_milestones(db, user, first=date(2020, 1, 1), last=date(2020, 1, 31))
    assert {m.kind for m in in_jan} == {"first_artist", "first_genre", "top_day", "longest_session"}


def test_milestone_events_only_for_plays_of_the_last_two_days(
    db: Session, sent: list[tuple[str, dict[str, Any]]]
) -> None:
    user = make_user(db, "recent")
    song = make_track(db, "Hundred", artist="Papa")
    seed_events(db, user, [Play(ago(30) + timedelta(minutes=i), song) for i in range(95)])
    milestones.compute(db, user)  # first run: quiet
    db.commit()
    newcomer = make_track(db, "New", artist="Quebec")
    seed_events(db, user, [Play(ago(1) + timedelta(minutes=i), newcomer) for i in range(10)])
    milestones.compute(db, user)
    db.commit()
    found = names(sent, "timemachine.milestone_discovered")
    kinds = [p["kind"] for p in found]
    assert kinds[0] == "plays_100" and len(found) <= 3 and "first_artist" in kinds
    assert set(found[0]) == {"milestone_id", "kind", "subject_id", "date"} and found[0]["subject_id"] is None
    assert found[0]["date"] == (utcnow() - timedelta(days=1)).date().isoformat()
    # nothing new: nothing sent again
    milestones.compute(db, user)
    assert len(names(sent, "timemachine.milestone_discovered")) == len(found)


def test_longest_session_from_bm_sessions(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    from sonara.services.timemachine import sessions

    user = make_user(db, "sessions")
    song = make_track(db, "Long", artist="Romeo")
    ids = seed_events(db, user, [Play(at(2022, 1, 1), song), Play(at(2022, 6, 1), song)])
    native = [{"key": "native", "name": "Played in Sonara"}]

    def fake(
        db: Session, sc: Any, first: date, last: date, *, gap_min: int | None = None
    ) -> list[dict[str, Any]]:
        # the shape of ``sessions.list_sessions`` (times in ISO text, sources as {key, name}), longer than two
        # plays could make
        out = []
        if first <= date(2022, 1, 1) <= last:
            out.append({"id": str(ids[0]), "day": "2022-01-01", "start": at(2022, 1, 1).isoformat(),
                        "end": at(2022, 1, 1, 15).isoformat(), "approximate": False, "plays": 40,
                        "sources": native})  # fmt: skip
        if first <= date(2022, 6, 1) <= last:
            out.append({"id": str(ids[1]), "day": "2022-06-01", "start": at(2022, 6, 1).isoformat(),
                        "end": at(2022, 6, 1, 13).isoformat(), "approximate": False, "plays": 10,
                        "sources": native})  # fmt: skip
        return out

    monkeypatch.setattr(sessions, "list_sessions", fake)
    milestones.compute(db, user)
    longest = milestones.list_milestones(db, user, kinds=["longest_session"])
    assert [(m.subject_id, m.evidence["minutes"], m.source_key) for m in longest] == [
        (ids[0], 180.0, "native")
    ]
    run = db.get(TimeMachineRun, (user.id, "milestones"))
    assert run is not None and run.summary["sessions_through"]


def test_first_known_listens_of_tracks_albums_and_artists(db: Session) -> None:
    user = make_user(db, "firsts")
    known_album = make_album(db, "Known", "Sierra")
    old = make_track(db, "Old", artist="Sierra", album=known_album)
    new = make_track(db, "New", artist="Tango", album="Fresh")
    sibling = make_track(db, "Sibling", artist="Sierra", album=known_album)
    seed_events(db, user, [Play(at(2020, 5, 1), old), Play(at(2021, 3, 2), new), Play(at(2021, 3, 1), old),
                           Play(at(2021, 3, 3), sibling),
                           Play(at(2021, 3, 4), title="Unmatched", artist="Nobody", source="imported")])  # fmt: skip
    sc = history.scope(db, user)
    period = periods.resolve(db, sc, "month:2021-03")
    tracks = milestones.first_listens(db, user, sc, period, kind="tracks")
    assert [i["track"]["id"] if i["track"] else None for i in tracks["items"]] == [
        str(new.id),
        str(sibling.id),
        None,
    ]
    assert tracks["unmatched"] == 1 and tracks["items"][0]["first_known"]["day"] == date(2021, 3, 2)
    albums = milestones.first_listens(db, user, sc, period, kind="albums")
    assert [a["title"] for a in albums["items"]] == ["Fresh"]  # "Known" was played before March
    found = milestones.first_listens(db, user, sc, period, kind="artists")
    assert [a["name"] for a in found["items"]] == ["Tango"]
    known = milestones.first_known(db, sc, recording_keys=[f"t:{old.id}"], album_ids=[old.album_id])
    assert known[f"t:{old.id}"]["day"] == date(2020, 5, 1) and known[str(old.album_id)]["day"] == date(
        2020, 5, 1
    )


def test_rewind_milestones_card_lists_the_stored_milestones_of_the_period(db: Session) -> None:
    from zoneinfo import ZoneInfo

    from sonara.services.rewind import report

    user = make_user(db, "rewinder")
    song = make_track(db, "Card", artist="Uniform")
    seed_events(db, user, [Play(at(2023, 4, 1) + timedelta(minutes=i), song) for i in range(110)])
    kind, p = report.parse(db, user, "2023", ZoneInfo("UTC"))
    assert not any(c["type"] == "milestones" for c in report.build(db, user, kind, p)["cards"])
    milestones.compute(db, user)
    card = next(c for c in report.build(db, user, kind, p)["cards"] if c["type"] == "milestones")
    assert sorted(i["kind"] for i in card["items"]) == [
        "first_event",
        "longest_session",
        "plays_100",
        "top_day",
    ]
    assert card["first_artists"] == 1
    first = next(i for i in card["items"] if i["kind"] == "first_event")
    assert first["occurred_at"] == "2023-04-01T12:00:00Z" and first["track_id"] == str(song.id)
    # one milestones card, stored as JSON: the year's finished Rewind and a historical Rewind saved from Time Machine
    from sonara.services.timemachine import rewind as tm_rewind

    stored = report.get(db, user, "2023")
    assert stored["stored"] is True and [c["type"] for c in stored["cards"]].count("milestones") == 1
    saved = tm_rewind.save(db, user, periods.resolve(db, history.scope(db, user), "year:2023"), "Card year")
    db.flush()
    db.expire_all()
    assert [c["type"] for c in saved.data["cards"]].count("milestones") == 1


# --- missing recordings ---------------------------------------------------------------------------------------------


def test_missing_recordings_reasons_actions_ignore_and_wishlist(
    db: Session, sent: list[tuple[str, dict[str, Any]]]
) -> None:
    user = make_user(db, "collector", role="admin")
    fine = make_track(db, "Fine", artist="Victor")
    trashed = make_track(db, "Trashed", artist="Victor")
    lost = make_track(db, "Lost", artist="Victor")
    cover_gone = make_track(db, "Cover Gone", artist="Whiskey")
    original = make_track(db, "Original", artist="Whiskey")
    ref = make_external(db, "Reference", ["Xray"], album="Refs")
    seed_events(db, user, [Play(at(2020, 1, 1), t) for t in (fine, trashed, lost, cover_gone, cover_gone)]
                + [Play(at(2020, 1, 2), external=ref, title="Reference", artist="Xray", source="imported"),
                   Play(at(2020, 1, 3), title="Only Text", artist="Yankee", source="imported")])  # fmt: skip
    trashed.deleted_at = utcnow()
    lost.available = False
    cover_gone.available = False
    comp = Composition(title="Song", title_normalized="song")
    db.add(comp)
    db.flush()
    for t in (cover_gone, original):
        db.add(
            RecordingRelationship(
                track_id=t.id, kind="recording_of", composition_id=comp.id, status="confirmed"
            )
        )
    db.commit()
    result = missing.list_missing(db, user)
    by_key = {i["key"]: i for i in result["items"]}
    reasons = {k: i["missing"]["reason"] for k, i in by_key.items()}
    assert reasons == {f"t:{trashed.id}": "deleted", f"t:{lost.id}": "file_missing",
                       f"t:{cover_gone.id}": "version_missing", f"x:{ref.id}": "unmatched_reference",
                       next(k for k in by_key if k.startswith("s:")): "not_imported"}  # fmt: skip
    assert result["items"][0]["key"] == f"t:{cover_gone.id}"  # most played first
    assert by_key[f"t:{cover_gone.id}"]["missing"]["alternatives"] == [str(original.id)]
    assert all(
        not i["playable"] and i["reference"]["reason"] == i["missing"]["reason"] for i in result["items"]
    )
    actions = {a["action"] for a in by_key[f"t:{cover_gone.id}"]["actions"]}
    assert {"search", "approve_alternative", "wishlist", "ignore"} <= actions
    assert "recycle_bin" not in {a["action"] for a in by_key[f"t:{trashed.id}"]["actions"]}  # not in the bin
    # a collection requirement names the recording by id, the body the collections route takes; never title alone
    bodies = {
        k: a["body"]
        for k, i in by_key.items()
        for a in i["actions"]
        if a["action"] == "collection_requirement"
    }
    text_key = next(k for k in by_key if k.startswith("s:"))
    assert text_key not in bodies
    assert bodies[f"t:{trashed.id}"] == {"items": [{"track_id": str(trashed.id)}]}
    assert bodies[f"x:{ref.id}"] == {"items": [{"external_recording_id": str(ref.id), "title": "Reference",
                                                "artist": "Xray"}]}  # fmt: skip
    shelf = collections_service.create(db, user, kind="recording_set", name="Shelf")
    added = [r for body in bodies.values() for r in requirements.add(db, user, shelf, [
        RequirementItemIn.model_validate(i).model_dump() for i in body["items"]])]  # fmt: skip
    assert len(added) == len(bodies) == 4
    # a plain listener sees fewer actions
    listener = make_user(db, "listener")
    seed_events(db, listener, [Play(at(2020, 1, 1), lost)])
    mine = missing.list_missing(db, listener)["items"][0]
    assert {a["action"] for a in mine["actions"]} == {
        "search",
        "wishlist",
        "collection_requirement",
        "ignore",
    }
    assert all(a["path"].startswith("/") for a in mine["actions"])
    # the first computation stored the list quietly
    assert names(sent, "timemachine.historical_recording_missing") == []
    # ignoring leaves it out of the list, not out of the history
    missing.ignore(db, user, f"t:{lost.id}")
    db.commit()
    assert f"t:{lost.id}" not in {i["key"] for i in missing.list_missing(db, user)["items"]}
    sc = history.scope(db, user, ensure=False)
    assert f"t:{lost.id}" in {r.key for r in history.recordings(db, sc, date(2020, 1, 1), date(2020, 1, 31))}
    # the wishlist: by reference recording when known, else by title and artist; nothing acquired
    item = missing.add_to_wishlist(db, user, f"x:{ref.id}")
    assert item.recording_id == ref.id and item.origin == "timemachine" and item.download_job_id is None
    item = missing.add_to_wishlist(db, user, text_key)
    assert (item.title, item.artists) == ("Only Text", ["Yankee"])
    db.commit()
    entry = next(i for i in missing.list_missing(db, user)["items"] if i["key"] == text_key)
    assert "find_source" in {a["action"] for a in entry["actions"]}
    assert db.scalar(
        select(WishlistItem).where(WishlistItem.user_id == user.id, WishlistItem.title == "Only Text")
    )
    # playable recordings and unknown keys aren't missing ones
    with pytest.raises(NotFound):
        missing.ignore(db, user, f"t:{fine.id}")
    with pytest.raises(NotFound):
        missing.ignore(db, user, "nonsense")


def test_missing_event_once_per_run_for_newly_missing(
    db: Session, sent: list[tuple[str, dict[str, Any]]]
) -> None:
    user = make_user(db, "watcher")
    tracks = [make_track(db, f"T{n}", artist="Zulu") for n in range(3)]
    seed_events(db, user, [Play(at(2020, 1, 1), t) for t in tracks])
    missing.compute(db, user)
    assert names(sent, "timemachine.historical_recording_missing") == []  # first run
    for t in tracks[:2]:
        t.available = False
    db.commit()
    missing.compute(db, user)
    db.commit()
    found = names(sent, "timemachine.historical_recording_missing")
    assert len(found) == 1 and found[0]["count"] == 2
    assert sorted(found[0]["track_ids"]) == sorted(str(t.id) for t in tracks[:2])
    missing.compute(db, user)
    assert len(names(sent, "timemachine.historical_recording_missing")) == 1


def test_a_purged_track_known_by_name_is_deleted(db: Session) -> None:
    user = make_user(db, "purged")
    seed_events(db, user, [Play(at(2020, 1, 1), title="Purged", artist="Alpha")])  # native, no track any more
    item = missing.list_missing(db, user, period=periods.resolve(db, history.scope(db, user), "year:2020"))
    assert [i["missing"]["reason"] for i in item["items"]] == ["deleted"]


# --- artists --------------------------------------------------------------------------------------------------------


def test_artist_journey(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    from sonara.services.watch import releases

    user = make_user(db, "journeyer")
    a1 = make_track(db, "One", artist="Bravo", album="Debut")
    a2 = make_track(db, "Two", artist="Bravo", album="Second")
    other = make_track(db, "Other", artist="Charlie")
    seed_events(db, user, [Play(at(2019, 2, 1 + i), a1) for i in range(6)] + [Play(at(2020, 7, 1), a2)]
                + [Play(at(2020, 7, 2), other), Play(at(2020, 7, 3), title="Odd", artist="Bravo",
                                                     source="imported")])  # fmt: skip
    seen: dict[str, Any] = {}

    def fake(db: Session, user: User, filters: Any, *, limit: int = 50, cursor: str | None = None) -> Any:
        seen["filters"] = filters
        return type("Page", (), {"items": []})()

    monkeypatch.setattr(releases, "list_releases", fake)
    from sonara.models import TrackArtist

    bravo = db.scalar(select(TrackArtist.artist_id).where(TrackArtist.track_id == a1.id))
    data = artists.journey(db, user, bravo)
    assert data["plays"] == 7 and data["first_known_listen"]["day"] == date(2019, 2, 1)
    assert data["last_known_listen"]["day"] == date(2020, 7, 1)
    assert data["timeline"][0] == {
        "month": "2019-02",
        "plays": 6,
        "listened_ms": 6 * 180_000,
        "recordings": 1,
    }
    assert len(data["timeline"]) == 18 and data["peak_quarter"]["label"] == "2019 Q1"
    assert [r["track"]["id"] for r in data["top_recordings"]] == [str(a1.id), str(a2.id)]
    assert [a["title"] for a in data["top_albums"]] == ["Debut", "Second"]
    assert [a["title"] for a in data["discovery_chronology"]] == ["Debut", "Second"]
    assert data["modes"]["introduction"] == [f"t:{a1.id}", f"t:{a2.id}"]
    assert seen["filters"].artist_id == bravo and seen["filters"].date_from == date(2020, 7, 2)
    assert [y["year"] for y in data["years"]] == [2019, 2020] and data["years"][1]["change"] == "less"
    with pytest.raises(NotFound):
        artists.journey(db, user, uuid.uuid4())
    top = artists.top_artists(db, user, history.scope(db, user), None)
    assert [i["name"] for i in top["items"]] == ["Bravo", "Charlie"] and top["unmatched_plays"] == 1
    snap = shares.subject("artist_journey")
    assert snap is not None
    frozen = snap(db, user, bravo, {"exact_timestamps": True, "durations": True})
    assert frozen["kind"] == "artist_journey" and frozen["first_known_listen"] == {"month": "2019-02"}
    assert "listened_ms" not in frozen and all("listened_ms" not in m for m in frozen["timeline"])
    assert frozen["top_recordings"][0]["title"] == "One"


def test_an_artist_hidden_by_restrictions_is_not_found(db: Session) -> None:
    user = make_user(db, "careful", hide_explicit=True)
    rude = make_track(db, "Rude", artist="Explicit Only", explicit=True)
    seed_events(db, user, [Play(at(2020, 1, 1), rude)])
    from sonara.models import TrackArtist

    artist_id = db.scalar(select(TrackArtist.artist_id).where(TrackArtist.track_id == rude.id))
    assert artist_id is not None
    with pytest.raises(NotFound):
        artists.journey(db, user, artist_id)


def test_rollup_rebuilds_requeue_only_stored_results(
    db: Session, dispatched: list[tuple[str, dict[str, Any]]]
) -> None:
    user = make_user(db, "rebuilder")
    song = make_track(db, "Rolled", artist="Delta")
    seed_events(db, user, [Play(at(2020, 1, 1), song)])
    rebuild_now(db, user)
    from sonara.models import TimeMachineJob

    kinds = set(db.scalars(select(TimeMachineJob.kind).where(TimeMachineJob.user_id == user.id)))
    assert not kinds & {"forgotten", "milestones", "missing"}
    milestones.compute(db, user)
    db.commit()
    rebuild_now(db, user)
    kinds = set(db.scalars(select(TimeMachineJob.kind).where(TimeMachineJob.user_id == user.id)))
    assert "milestones" in kinds and "forgotten" not in kinds


def test_exclusions_from_ignoring_missing_recordings_are_not_read_as_exclusions(db: Session) -> None:
    from sonara.services.timemachine import exclusions

    user = make_user(db, "ignorer")
    db.add(TimeMachineExclusion(user_id=user.id, kind="recording", ref_key=f"t:{uuid.uuid4()}",
                                reason="missing_ignored"))  # fmt: skip
    db.commit()
    assert exclusions.list_for(db, user).empty
    assert db.scalar(select(TimeMachineForgotten).where(TimeMachineForgotten.user_id == user.id)) is None
