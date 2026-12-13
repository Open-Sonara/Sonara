"""Sonara Time Machine (Phase 41) historical soundtracks: every strategy, determinism (same seed and data → the same
entries; another seed → another order), the selection rules (restrictions, unavailable recordings, owned only,
explicit, recent plays, caps, length), mix-ins (discoveries, forgotten favorites, suggestions through a fake of
``recommend.for_period``), coverage and warnings per snapshot, inline generation versus the ``mix`` job, events,
saving as a playlist (order, repeats, unmatched slots, skipped references, one ``playlist.created``), dynamic
playlists (refresh through the playlist service with a Vault revision; a saved playlist never changes) and the ten
presets.
"""

from __future__ import annotations

import itertools
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.models import (
    Favorite,
    Playlist,
    PlaylistActivity,
    PlaylistEntry,
    TimeMachineEra,
    TimeMachineForgotten,
    TimeMachineJob,
    TimeMachineMix,
    TimeMachineMixEntry,
    TimeMachineMixSnapshot,
    Track,
    User,
    UserRating,
    VaultRevision,
)
from sonara.services import hooks
from sonara.services.timemachine import (
    events,
    forgotten,
    items,
    mixes,
    presets,
    recommend,
    rediscovery,
    strategies,
)
from tests.timemachine_helpers import (
    Play,
    forget_rollups,
    make_album,
    make_artist,
    make_external,
    make_source,
    make_track,
    make_user,
    rebuild_now,
    run_jobs_inline,
    seed_events,
)

pytestmark = pytest.mark.integration


def at(y: int, m: int, d: int, h: int = 12, minute: int = 0) -> datetime:
    return datetime(y, m, d, h, minute, tzinfo=UTC)


@pytest.fixture
def lib(db: Session) -> dict[str, Any]:
    """30 recordings by 5 artists on 6 albums played in 2020: Song 00 thirty times, Song 29 once."""
    user = make_user(db, "ana", tz="UTC")
    artists = [make_artist(db, f"Artist {n}") for n in range(5)]
    albums = [make_album(db, f"Album {n}", artists[n % 5]) for n in range(6)]
    tracks = [make_track(db, f"Song {i:02d}", artist=artists[i % 5], album=albums[i % 6], duration_ms=200_000)
              for i in range(30)]  # fmt: skip
    plays = [Play(at(2020, 1 + (n % 12), 1 + (i % 27), 8 + (n % 10), i), t)
             for i, t in enumerate(tracks) for n in range(30 - i)]  # fmt: skip
    seed_events(db, user, plays)
    rebuild_now(db, user)
    return {"user": user, "tracks": tracks, "artists": artists, "albums": albums}


def snap_of(result: Any) -> TimeMachineMixSnapshot:
    assert isinstance(result, TimeMachineMixSnapshot), result
    return result


def keys_of(db: Session, snap: TimeMachineMixSnapshot) -> list[str]:
    return list(db.scalars(select(TimeMachineMixEntry.recording_key).where(
        TimeMachineMixEntry.snapshot_id == snap.id).order_by(TimeMachineMixEntry.position)))  # fmt: skip


def entries_of(db: Session, snap: TimeMachineMixSnapshot) -> list[TimeMachineMixEntry]:
    return list(db.scalars(select(TimeMachineMixEntry).where(TimeMachineMixEntry.snapshot_id == snap.id)
                           .order_by(TimeMachineMixEntry.position)))  # fmt: skip


def t(track: Track) -> str:
    return f"t:{track.id}"


# --- configuration --------------------------------------------------------------------------------------------------


def test_configuration_is_validated_per_field_with_defaults(db: Session, lib: dict[str, Any]) -> None:
    user = lib["user"]
    with pytest.raises(ValidationFailed) as bad:
        mixes.generate(db, user, {"strategy": "most_played", "max_tracks": 0, "colour": "red"})
    assert set(bad.value.details["fields"]) == {"max_tracks", "colour"}
    with pytest.raises(ValidationFailed) as journey:
        mixes.generate(db, user, {"strategy": "artist_journey"})
    assert "artist_id" in journey.value.details["fields"]
    with pytest.raises(ValidationFailed) as period:
        mixes.generate(db, user, {"strategy": "most_played", "periods": ["month:2020-13"]})
    assert period.value.details["fields"] == {"periods": ["months look like 2017-06"]}
    with pytest.raises(ValidationFailed) as order:
        mixes.generate(db, user, {"strategy": "chronological", "shuffle": "shuffle"})
    assert "shuffle" in order.value.details["fields"]
    snap = snap_of(mixes.generate(db, user, {"strategy": "most_played", "periods": ["year:2020"]}))
    cfg = snap.config
    assert cfg["max_tracks"] == 50 and cfg["substitution"] == {
        "mode": "equivalent",
        "unavailable": "reference",
    }
    assert cfg["include_unavailable"] is True and cfg["resolved_periods"][0]["start_day"] == "2020-01-01"
    mix = db.get(TimeMachineMix, snap.mix_id)
    assert mix is not None and mix.name == "Most played: 2020" and mix.origin == "user" and not mix.dynamic


# --- strategies -----------------------------------------------------------------------------------------------------


def test_most_played_ranks_by_plays_with_caps_and_length(db: Session, lib: dict[str, Any]) -> None:
    user, tracks = lib["user"], lib["tracks"]
    snap = snap_of(
        mixes.generate(db, user, {"strategy": "most_played", "periods": ["year:2020"], "max_tracks": 5})
    )
    assert keys_of(db, snap) == [t(x) for x in tracks[:5]]
    first = entries_of(db, snap)[0]
    assert first.kind == "memory" and first.title == "Song 00" and first.artist == "Artist 0"
    assert first.evidence["plays"] == 30 and first.evidence["reason"] == "most_played"
    assert first.substitution == {"mode": "equivalent", "track_id": str(tracks[0].id),
                                  "reason": "Same recording, any available file"}  # fmt: skip
    assert snap.counts["entries"] == 5 and snap.coverage["state"] in ("sufficient", "partial")
    capped = snap_of(mixes.generate(db, user, {"strategy": "most_played", "periods": ["year:2020"], "max_tracks": 6,
                                               "artist_max": 1}))  # fmt: skip
    assert keys_of(db, capped) == [t(x) for x in tracks[:5]]  # one per artist; five artists
    assert capped.counts["filtered"] >= 1
    timed = snap_of(mixes.generate(db, user, {"strategy": "most_played", "periods": ["year:2020"],
                                              "target_minutes": 10}))  # fmt: skip
    assert len(keys_of(db, timed)) == 3  # 3 tracks of 200 s reach 10 minutes
    few = snap_of(
        mixes.generate(db, user, {"strategy": "most_played", "periods": ["year:2020"], "min_plays": 28})
    )
    assert keys_of(db, few) == [t(x) for x in tracks[:3]]


def test_representative_and_shuffles_are_deterministic_per_seed(db: Session, lib: dict[str, Any]) -> None:
    user = lib["user"]
    base = {"strategy": "representative", "periods": ["year:2020"], "max_tracks": 12}
    one = keys_of(db, snap_of(mixes.generate(db, user, {**base, "seed": 7})))
    again = keys_of(db, snap_of(mixes.generate(db, user, {**base, "seed": 7})))
    other = keys_of(db, snap_of(mixes.generate(db, user, {**base, "seed": 8})))
    assert one == again and one != other and len(one) == 12 == len(set(one))
    # representative caps artists by default (max_tracks / 8, at least 2), relaxed rather than coming up short:
    # five artists give the first ten, the last two go over the cap
    snap = snap_of(mixes.generate(db, user, {**base, "seed": 7}))
    assert snap.config["artist_max"] == 2 and snap.counts["entries"] == 12
    firsts = [e.artist for e in entries_of(db, snap)][:10]
    assert all(firsts.count(a) == 2 for a in set(firsts))
    capped = snap_of(mixes.generate(db, user, {**base, "seed": 7, "artist_max": 2}))
    assert capped.counts["entries"] == 10
    shuffled = {"strategy": "most_played", "periods": ["year:2020"], "max_tracks": 10, "shuffle": "shuffle"}
    s1 = keys_of(db, snap_of(mixes.generate(db, user, {**shuffled, "seed": 1})))
    s2 = keys_of(db, snap_of(mixes.generate(db, user, {**shuffled, "seed": 1})))
    s3 = keys_of(db, snap_of(mixes.generate(db, user, {**shuffled, "seed": 2})))
    assert s1 == s2 and s1 != s3 and sorted(s1) == sorted(s3)
    spread = snap_of(mixes.generate(db, user, {**shuffled, "shuffle": "spread_artists", "seed": 3}))
    artists = [e.artist for e in entries_of(db, spread)]
    assert all(a != b for a, b in itertools.pairwise(artists))


def test_most_listened_warns_when_most_durations_are_unknown(db: Session) -> None:
    user = make_user(db, "lee", tz="UTC")
    known = make_track(db, "Known", artist="A")
    unknown = make_track(db, "Unknown", artist="B")
    spotify = make_source(db, user, "Spotify")
    seed_events(db, user, [Play(at(2021, 3, 1), known, played_ms=600_000)] + [
        Play(at(2021, 3, 2, h), unknown, source=spotify, played_ms=None) for h in range(5)])  # fmt: skip
    rebuild_now(db, user)
    snap = snap_of(mixes.generate(db, user, {"strategy": "most_listened", "periods": ["year:2021"]}))
    assert keys_of(db, snap)[0] == t(known)
    codes = [w["code"] for w in snap.coverage["warnings"]]
    assert "unknown_durations" in codes
    assert any(n["code"] == "most_listened_unknown" for n in snap.coverage["notes"])


def test_historical_favorites_use_known_dates_and_todays_ratings(db: Session, lib: dict[str, Any]) -> None:
    user, tracks = lib["user"], lib["tracks"]
    db.add_all([
        Favorite(user_id=user.id, entity_type="track", entity_id=tracks[5].id, created_at=at(2019, 5, 1)),
        Favorite(user_id=user.id, entity_type="track", entity_id=tracks[6].id, created_at=at(2019, 5, 1),
                 date_known=False),
        Favorite(user_id=user.id, entity_type="track", entity_id=tracks[7].id, created_at=at(2022, 5, 1)),
        UserRating(user_id=user.id, track_id=tracks[8].id, rating=5),
        UserRating(user_id=user.id, track_id=tracks[9].id, rating=3),
    ])  # fmt: skip
    unplayed = make_track(db, "Never played", artist="Z")
    db.add(Favorite(user_id=user.id, entity_type="track", entity_id=unplayed.id, created_at=at(2020, 2, 1)))
    db.commit()
    snap = snap_of(mixes.generate(db, user, {"strategy": "historical_favorites", "periods": ["year:2020"]}))
    found = {e.recording_key: e for e in entries_of(db, snap)}
    assert list(found) == [t(tracks[5]), t(tracks[8]), t(unplayed)]
    assert found[t(tracks[5])].evidence["favorite_since"] == "2019-05-01"
    assert found[t(tracks[8])].evidence["rating_today"] == 5
    assert found[t(tracks[8])].evidence["reason_label"] == "Played then; your rating today"
    assert found[t(unplayed)].kind == "owned_then" and "played" not in found[t(unplayed)].evidence["kinds"]


def test_first_discoveries_and_chronological_replays(db: Session) -> None:
    user = make_user(db, "kim", tz="UTC")
    old, new, newer = (make_track(db, n, artist=n) for n in ("Old", "New", "Newer"))
    seed_events(db, user, [Play(at(2019, 6, 1), old), Play(at(2020, 3, 1), new), Play(at(2020, 3, 2), old),
                           Play(at(2020, 3, 3), new), Play(at(2020, 4, 1), newer),
                           Play(at(2020, 4, 2), newer, counted=False)])  # fmt: skip
    rebuild_now(db, user)
    found = snap_of(mixes.generate(db, user, {"strategy": "first_discoveries", "periods": ["year:2020"]}))
    assert keys_of(db, found) == [t(new), t(newer)]
    replay = snap_of(mixes.generate(db, user, {"strategy": "chronological", "periods": ["year:2020"]}))
    rows = entries_of(db, replay)
    assert [r.recording_key for r in rows] == [
        t(new),
        t(old),
        t(new),
        t(newer),
    ]  # repeats kept, uncounted out
    assert rows[0].played_at == at(2020, 3, 1)
    once = snap_of(mixes.generate(db, user, {"strategy": "chronological", "periods": ["range:2020-03-01..2020-04-30"],
                                             "include_repeats": False}))  # fmt: skip
    long = mixes.generate(
        db, user, {"strategy": "chronological", "periods": ["year:2020"], "include_repeats": False}
    )
    assert isinstance(long, TimeMachineJob)  # every play of a year to read: a job
    assert keys_of(db, once) == [t(new), t(old), t(newer)]
    ordered = snap_of(mixes.generate(db, user, {"strategy": "most_played", "periods": ["year:2020"],
                                                "chronological": True}))  # fmt: skip
    assert keys_of(db, ordered) == [t(new), t(old), t(newer)]


def test_deep_cuts_and_custom_sort(db: Session) -> None:
    user = make_user(db, "max", tz="UTC")
    big = [make_track(db, f"Big {n}", artist="Big Band") for n in range(3)]
    solo = [make_track(db, f"Hit {n}", artist="Solo") for n in range(2)]
    plays = [Play(at(2020, 1, 1 + n), big[0]) for n in range(10)]
    plays += [Play(at(2020, 2, 1 + n), big[1]) for n in range(2)] + [Play(at(2020, 3, 1), big[2])]
    plays += [Play(at(2020, 4, 1 + n), solo[0]) for n in range(6)] + [Play(at(2020, 5, 1 + n), solo[1])
                                                                       for n in range(1)]  # fmt: skip
    seed_events(db, user, plays)
    rebuild_now(db, user)
    # plays 10, 2, 1, 6, 1: the median is 2; Big Band had 3 recordings played, Solo only 2
    cuts = snap_of(mixes.generate(db, user, {"strategy": "deep_cuts", "periods": ["year:2020"]}))
    assert keys_of(db, cuts) == [t(big[2])]
    by_first = snap_of(
        mixes.generate(db, user, {"strategy": "custom", "periods": ["year:2020"], "sort": "first"})
    )
    assert keys_of(db, by_first) == [t(big[0]), t(big[1]), t(big[2]), t(solo[0]), t(solo[1])]


def test_artist_journey_needs_an_existing_artist(db: Session, lib: dict[str, Any]) -> None:
    user, tracks, artists = lib["user"], lib["tracks"], lib["artists"]
    snap = snap_of(mixes.generate(db, user, {"strategy": "artist_journey", "artist_id": str(artists[1].id),
                                             "max_tracks": 3}))  # fmt: skip
    assert keys_of(db, snap) == [t(tracks[1]), t(tracks[6]), t(tracks[11])]
    mix = db.get(TimeMachineMix, snap.mix_id)
    assert mix is not None and mix.name == "Artist journey: Artist 1"
    intro = snap_of(mixes.generate(db, user, {"strategy": "artist_journey", "artist_id": str(artists[1].id),
                                              "journey": "introduction", "max_tracks": 2}))  # fmt: skip
    assert len(keys_of(db, intro)) == 2
    with pytest.raises(NotFound):
        mixes.generate(db, user, {"strategy": "artist_journey", "artist_id": str(uuid.uuid4())})


def test_forgotten_favorites_use_the_stored_candidates_then_thresholds(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = make_user(db, "fay", tz="UTC")
    loved, liked, recent = (make_track(db, n, artist=n) for n in ("Loved", "Liked", "Recent"))
    today = datetime.now(UTC)
    plays = [Play(at(2018, 1 + n % 12, 1 + n % 27), loved) for n in range(20)]
    plays += [Play(at(2018, 2, 1 + n), liked) for n in range(6)]
    plays += [Play(at(2018, 3, 1 + n), recent) for n in range(12)] + [Play(today - timedelta(days=3), recent)]
    seed_events(db, user, plays)
    rebuild_now(db, user)
    # never computed for a large history: its computation is queued and the thresholds apply meanwhile (min 10
    # plays, a year since the last)
    monkeypatch.setattr(rediscovery, "small_history", lambda db, user_id: False)
    snap = snap_of(mixes.generate(db, user, {"strategy": "forgotten_favorites", "periods": ["year:2018"]}))
    assert keys_of(db, snap) == [t(loved)]
    assert rediscovery.active_job(db, "forgotten", user.id) is not None
    assert rediscovery.last_run(db, user.id, "forgotten") is None
    lower = snap_of(mixes.generate(db, user, {"strategy": "forgotten_favorites", "periods": ["year:2018"],
                                              "forgotten": {"min_plays": 5}}))  # fmt: skip
    assert keys_of(db, lower) == [t(loved), t(liked)]
    again = snap_of(mixes.generate(db, user, {"strategy": "forgotten_favorites", "rediscovered": True,
                                              "forgotten": {"min_plays": 5}}))  # fmt: skip
    assert keys_of(db, again) == [t(recent)]
    assert entries_of(db, again)[0].evidence["reason"] == "rediscovered"
    # once computed, Forgotten Favorites' stored candidates are used: the page and the soundtrack agree
    forgotten.compute(db, user)
    computed = snap_of(
        mixes.generate(db, user, {"strategy": "forgotten_favorites", "periods": ["year:2018"]})
    )
    assert keys_of(db, computed) == [t(loved)] and entries_of(db, computed)[0].evidence["forgotten_id"]
    # computed and none left (dismissed): none, never the thresholds again
    forgotten.dismiss(db, user, t(loved))
    none = mixes.generate(db, user, {"strategy": "forgotten_favorites", "periods": ["year:2018"]})
    assert keys_of(db, snap_of(none)) == []
    # stored candidates by score (dismissed ones never), uncertain ones flagged
    rows = [TimeMachineForgotten(id=uuid.uuid4(), user_id=user.id, recording_key=t(liked), track_id=liked.id,
                                 score=0.9, uncertain=True),
            TimeMachineForgotten(id=uuid.uuid4(), user_id=user.id, recording_key=t(loved), track_id=loved.id,
                                 score=0.5)]  # fmt: skip
    monkeypatch.setattr(forgotten, "candidates", lambda db, user, *, limit=50, state=None: rows)
    stored = snap_of(mixes.generate(db, user, {"strategy": "forgotten_favorites", "periods": ["year:2018"]}))
    assert keys_of(db, stored) == [t(liked), t(loved)]
    assert entries_of(db, stored)[0].evidence["score"] == 0.9
    assert "recent_history_incomplete" in [w["code"] for w in stored.coverage["warnings"]]


def test_recommendations_are_labeled_suggestions_from_the_eras_area(
    db: Session, lib: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    user, tracks = lib["user"], lib["tracks"]
    config = {
        "strategy": "most_played",
        "periods": ["year:2020"],
        "max_tracks": 10,
        "include_recommendations": True,
    }
    suggestion = make_track(db, "Suggested", artist="New Artist")
    seen: list[str] = []

    def fake(
        db: Session, user: User, period: Any, mode: str = "authentic", *, limit: int = 50
    ) -> list[items.Row]:
        seen.append(mode)
        return [
            items.Row(
                t(suggestion),
                kind="recommendation",
                evidence={"kinds": ["recommended"], "reason": "Released in 2020, like your favorites"},
            )
        ]

    monkeypatch.setattr(recommend, "for_period", fake)
    snap = snap_of(mixes.generate(db, user, {**config, "recommendation_mode": "historical_library"}))
    rows = entries_of(db, snap)
    assert seen == ["historical_library"] and snap.counts["recommendations"] == 1 and len(rows) == 10
    rec = next(r for r in rows if r.kind == "recommendation")
    assert rec.recording_key == t(suggestion) and rec.evidence["kinds"] == ["recommended"]
    assert rec.evidence["reason_label"] == "Released in 2020, like your favorites"
    assert rec.evidence["mixed_in"] == "recommendations" and 0 < rec.position < 9
    assert [r.recording_key for r in rows if r.kind == "memory"] == [t(x) for x in tracks[:9]]


def test_selection_rules_restrictions_availability_explicit_and_recent(db: Session) -> None:
    user = make_user(db, "rae", tz="UTC", hide_explicit=True)
    clean = make_track(db, "Clean", artist="A")
    rude = make_track(db, "Rude", artist="B", explicit=True)
    gone = make_track(db, "Gone", artist="C")
    lost = make_track(db, "Lost", artist="D")
    ext = make_external(db, "Elsewhere", ["E"])
    spotify = make_source(db, user)
    seed_events(db, user, [Play(at(2020, 5, d), x) for d in (1, 2) for x in (clean, rude, gone, lost)]
                + [Play(at(2020, 5, 3), None, source=spotify, external=ext, title="Elsewhere", artist="E"),
                   Play(at(2020, 5, 4), None, source=spotify, title="Snapshot only", artist="F"),
                   Play(datetime.now(UTC) - timedelta(days=1), clean)])  # fmt: skip
    gone.deleted_at = datetime.now(UTC)
    lost.available = False
    db.commit()
    rebuild_now(db, user)
    base = {"strategy": "most_played", "periods": ["year:2020"]}
    snap = snap_of(mixes.generate(db, user, base))
    rows = {e.recording_key: e for e in entries_of(db, snap)}
    assert (
        t(rude) not in rows and snap.counts["hidden"] == 1
    )  # hidden by the restriction, counted, never named
    assert rows[t(gone)].kind == "reference" and rows[t(lost)].kind == "reference"
    assert rows[f"x:{ext.id}"].kind == "reference" and rows[f"x:{ext.id}"].title == "Elsewhere"
    assert snap.counts["references"] == 4
    skip = snap_of(mixes.generate(db, user, {**base, "substitution": {"unavailable": "skip"}}))
    assert keys_of(db, skip) == [t(clean)] and skip.counts["skipped"] == 4
    owned = snap_of(mixes.generate(db, user, {**base, "owned_only": True}))
    assert keys_of(db, owned) == [t(clean)]
    recent = snap_of(
        mixes.generate(db, user, {**base, "exclude_recent_days": 30, "include_unavailable": False})
    )
    assert keys_of(db, recent) == []
    user.restrictions = {}
    db.commit()
    clean_only = snap_of(mixes.generate(db, user, {**base, "explicit": "clean_only", "owned_only": True}))
    assert keys_of(db, clean_only) == [t(clean)]
    explicit_ok = snap_of(mixes.generate(db, user, {**base, "owned_only": True}))
    assert sorted(keys_of(db, explicit_ok)) == sorted([t(clean), t(rude)])


# --- inline or a job, events ----------------------------------------------------------------------------------------


def test_large_work_runs_in_a_mix_job_and_events_follow(
    db: Session,
    lib: dict[str, Any],
    dispatched: list[tuple[str, dict[str, Any]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = lib["user"]
    emitted: list[tuple[str, dict[str, Any]]] = []
    published: list[tuple[str, dict[str, Any]]] = []
    real_emit, real_publish = events.emit, events.publish
    monkeypatch.setattr(events, "emit", lambda db, uid, name, payload: (emitted.append((name, payload)),
                                                                        real_emit(db, uid, name, payload)))  # fmt: skip
    monkeypatch.setattr(events, "publish", lambda db, uid, kind, payload: (published.append((kind, payload)),
                                                                           real_publish(db, uid, kind, payload)))  # fmt: skip
    forget_rollups(db, user)
    result = mixes.generate(db, user, {"strategy": "most_played", "periods": ["year:2020"], "max_tracks": 5})
    assert isinstance(result, TimeMachineJob) and result.kind == "mix"
    db.commit()
    assert run_jobs_inline(dispatched)[-1] == "completed"
    job = db.get(TimeMachineJob, result.id, populate_existing=True)
    assert job is not None and job.result["number"] == 1
    snap = db.get(TimeMachineMixSnapshot, uuid.UUID(job.result["snapshot_id"]))
    assert snap is not None and len(keys_of(db, snap)) == 5
    name, payload = emitted[-1]
    assert name == "timemachine.historical_mix_generated"
    assert payload == {"mix_id": snap.mix_id, "snapshot_id": snap.id, "strategy": "most_played", "entries": 5,
                       "references": 0, "origin": "user"}  # fmt: skip
    assert ("timemachine.mix.ready", {"mix_id": snap.mix_id, "snapshot_id": snap.id}) in published


# --- saving and dynamic playlists -----------------------------------------------------------------------------------


def test_saving_keeps_order_repeats_slots_and_never_changes(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = make_user(db, "sam", tz="UTC")
    one, two = make_track(db, "One", artist="A"), make_track(db, "Two", artist="B")
    ext = make_external(db, "Elsewhere", ["E"])
    spotify = make_source(db, user)
    seed_events(db, user, [Play(at(2020, 1, 1), one), Play(at(2020, 1, 2), two), Play(at(2020, 1, 3), one),
                           Play(at(2020, 1, 4), None, source=spotify, external=ext, title="Elsewhere", artist="E"),
                           Play(at(2020, 1, 5), None, source=spotify, title="Snapshot", artist="F")])  # fmt: skip
    rebuild_now(db, user)
    emitted: list[str] = []
    real = hooks.emit
    monkeypatch.setattr(hooks, "emit", lambda db, kind, payload, **kw: (emitted.append(kind),
                                                                        real(db, kind, payload, **kw))[1])  # fmt: skip
    snap = snap_of(mixes.generate(db, user, {"strategy": "chronological", "periods": ["year:2020"]}))
    saved = mixes.save_playlist(db, user, snap.id, name="My 2020")
    assert saved["added"] == 3 and saved["unmatched"] == 1 and saved["hidden"] == 0
    assert [s["title"] for s in saved["skipped"]] == ["Snapshot"]
    assert emitted.count("playlist.created") == 1 and "playlist.updated" not in emitted
    playlist = db.get(Playlist, uuid.UUID(saved["playlist_id"]))
    assert playlist is not None and playlist.name == "My 2020" and playlist.entry_count == 4
    rows = db.execute(select(PlaylistEntry.track_id, PlaylistEntry.external_recording_id).where(
        PlaylistEntry.playlist_id == playlist.id).order_by(PlaylistEntry.position)).all()  # fmt: skip
    assert [tuple(r) for r in rows] == [(one.id, None), (two.id, None), (one.id, None), (None, ext.id)]
    snap = db.get(TimeMachineMixSnapshot, snap.id)
    assert snap is not None and snap.saved_playlist_id == playlist.id
    # regenerating never touches the saved playlist
    seed_events(db, user, [Play(at(2020, 2, 1), two)])
    again = snap_of(mixes.regenerate(db, user, snap.mix_id))
    assert again.number == 2 and len(keys_of(db, again)) == 6
    db.refresh(playlist)
    assert playlist.entry_count == 4
    with pytest.raises(NotFound):
        mixes.save_playlist(db, make_user(db, "eve"), snap.id)


def test_dynamic_playlists_refresh_through_the_playlist_service(db: Session) -> None:
    user = make_user(db, "dan", tz="UTC")
    one, two = make_track(db, "One", artist="A"), make_track(db, "Two", artist="B")
    seed_events(db, user, [Play(at(2020, 1, 1), one), Play(at(2020, 1, 2), one), Play(at(2020, 1, 3), two)])
    rebuild_now(db, user)
    snap = snap_of(mixes.generate(db, user, {"strategy": "most_played", "periods": ["year:2020"]}))
    saved = mixes.save_playlist(db, user, snap.id)
    mix = mixes.update_mix(db, user, snap.mix_id, dynamic=True)
    assert mix.dynamic and mix.refresh == "weekly" and mix.playlist_id is not None
    linked = db.get(Playlist, mix.playlist_id)
    assert (
        linked is not None
        and linked.entry_count == 2
        and linked.description.startswith("Updated by Time Machine")
    )
    static = snap_of(mixes.generate(db, user, {"strategy": "most_played"}))
    with pytest.raises(Conflict):
        mixes.refresh_dynamic(db, user, static.mix_id)
    with pytest.raises(NotFound):
        mixes.refresh_dynamic(db, user, uuid.uuid4())
    # no change: nothing happens to the playlist
    version = linked.version
    mixes.refresh_dynamic(db, user, mix.id)
    db.refresh(linked)
    assert linked.version == version
    seed_events(db, user, [Play(at(2020, 3, d), two) for d in (1, 2, 3)])
    forget_rollups(db, user)  # (new plays mark their month for the next build; these were inserted directly)
    rebuild_now(db, user)
    fresh = mixes.refresh_dynamic(db, user, mix.id)
    db.commit()
    db.refresh(linked)
    order = list(db.scalars(select(PlaylistEntry.track_id).where(PlaylistEntry.playlist_id == linked.id)
                            .order_by(PlaylistEntry.position)))  # fmt: skip
    assert order == [two.id, one.id] and keys_of(db, fresh) == [t(two), t(one)]
    revisions = list(db.scalars(select(VaultRevision).where(VaultRevision.entity_id == str(linked.id))))
    assert len(revisions) == 1 and revisions[0].source == "system"  # the state before, kept once
    assert [e["track_id"] for e in revisions[0].state["entries"]] == [str(one.id), str(two.id)]
    activity = db.scalars(
        select(PlaylistActivity.action).where(PlaylistActivity.playlist_id == linked.id)
    ).all()
    assert "timemachine_updated" in activity
    saved_playlist = db.get(Playlist, uuid.UUID(saved["playlist_id"]))
    assert saved_playlist is not None and saved_playlist.entry_count == 2
    saved_order = list(db.scalars(select(PlaylistEntry.track_id).where(PlaylistEntry.playlist_id == saved_playlist.id)
                                  .order_by(PlaylistEntry.position)))  # fmt: skip
    assert saved_order == [one.id, two.id]
    # frozen: the playlist stays; a deleted linked playlist ends the refreshes
    mixes.update_mix(db, user, mix.id, dynamic=False)
    with pytest.raises(Conflict):
        mixes.refresh_dynamic(db, user, mix.id)
    mixes.update_mix(db, user, mix.id, dynamic=True)
    db.delete(linked)
    db.flush()
    mixes.refresh_dynamic(db, user, mix.id)
    db.refresh(mix)
    assert mix.dynamic is False and mix.playlist_id is None
    assert mixes.due_for_refresh(db, user) == []


def test_due_for_refresh_follows_the_cadence(db: Session, lib: dict[str, Any]) -> None:
    user = lib["user"]
    snap = snap_of(mixes.generate(db, user, {"strategy": "most_played", "periods": ["year:2020"]}))
    mix = mixes.update_mix(db, user, snap.mix_id, dynamic=True, refresh="daily")
    today = datetime.now(UTC).date()
    assert mixes.due_for_refresh(db, user, today=today) == []
    assert mixes.due_for_refresh(db, user, today=today + timedelta(days=1)) == [mix]
    mix.refresh = "weekly"
    assert mixes.due_for_refresh(db, user, today=today + timedelta(days=6)) == []
    assert mixes.due_for_refresh(db, user, today=today + timedelta(days=7)) == [mix]
    mix.refresh = "monthly"
    assert mixes.due_for_refresh(db, user, today=date(today.year + 1, 1, 1)) == [mix]


# --- presets --------------------------------------------------------------------------------------------------------


def test_presets_are_made_on_request_and_only_once(db: Session, lib: dict[str, Any]) -> None:
    user = lib["user"]
    listed = presets.list_presets(db, user)
    assert len(listed) == 10 and all(p["mix_id"] is None for p in listed)
    era = next(p for p in listed if p["key"] == "random_era")
    assert era["available"] is False and era["reason"] == presets.NO_ERAS
    assert db.scalar(select(TimeMachineMix).where(TimeMachineMix.user_id == user.id)) is None
    mix, created = presets.create(db, user, "historical_deep_cuts")
    assert created and mix.dynamic and mix.refresh == "weekly" and mix.playlist_id and mix.origin == "preset"
    again, created_again = presets.create(db, user, "historical_deep_cuts")
    assert again.id == mix.id and not created_again
    with pytest.raises(Conflict):
        presets.create(db, user, "random_era")
    db.add(TimeMachineEra(user_id=user.id, start_day=date(2020, 1, 1), end_day=date(2020, 6, 30), title="Spring",
                          status="accepted"))  # fmt: skip
    db.flush()
    era_mix, _ = presets.create(db, user, "random_era", playlist=False)
    snap = mixes.latest_snapshot(db, era_mix)
    assert snap is not None and snap.config["periods"] == ["range:2020-01-01..2020-06-30"]
    assert not era_mix.dynamic and era_mix.playlist_id is None
    for key in (
        "on_this_day",
        "five_years_ago",
        "first_discoveries",
        "previous_favorite_artists",
        "songs_i_used_to_love",
        "rediscovered_memories",
        "forgotten_favorites",
        "ten_years_ago",
    ):
        made, _ = presets.create(db, user, key)
        assert made.preset == key and made.dynamic
    on_this_day = next(p for p in presets.list_presets(db, user) if p["key"] == "on_this_day")
    assert on_this_day["refresh"] == "daily" and on_this_day["dynamic"] is True
    with pytest.raises(NotFound):
        presets.create(db, user, "nope")


def test_config_seeds_are_stable(db: Session) -> None:
    assert strategies.seed_for(1, "a") == strategies.seed_for(1, "a") != strategies.seed_for(1, "b")
