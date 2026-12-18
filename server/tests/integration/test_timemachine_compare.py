"""Sonara Time Machine taste evolution and nostalgia recommendations (Phase 41, BE): comparing periods (values per
covered day and as shares, coverage per period, measured/estimated differences, inferred trends, the cache keyed with
the data version, validation, ``now``, another person's era, the share snapshot) and the five recommendation modes
(only played recordings are memories; suggestions carry reasons; release-date limits with undated candidates left
out; owned-then approximated from when files were added; later releases from the library and Watch as references;
versions and related artists, never collapsed; hidden recommendations and exclusions respected)."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.models import (
    DiscoveryCandidate,
    ExternalRecording,
    ListeningEvent,
    RecommendationHide,
    RecommendationOffer,
    RecordingRelationship,
    ReleaseGroup,
    TimeMachineComparison,
    Track,
    TrackLanguage,
    User,
)
from sonara.services.discovery import library_index
from sonara.services.timemachine import aggregates, compare, history, periods, recommend, shares
from tests.helpers import ApiClient, complete_setup, login
from tests.timemachine_eras_helpers import add_plays, library, make_genre, monthly, seed_two_eras, tag
from tests.timemachine_helpers import (
    PASSWORD,
    Play,
    forget_rollups,
    make_album,
    make_artist,
    make_track,
    make_user,
    rebuild_now,
    seed_events,
)

pytestmark = pytest.mark.integration

API = "/api/v1"
TM = f"{API}/timemachine"
ALL = ["artists", "genres", "albums", "recordings", "version_types", "frequency", "artist_diversity", "discovery_rate",
       "decades", "languages", "moods", "audio_features", "quality"]  # fmt: skip


@pytest.fixture
def people(client: TestClient, db: Session) -> dict[str, Any]:
    admin = complete_setup(client)
    owner = db.scalar(select(User).where(User.username == "admin"))
    assert owner is not None
    assert admin.put(f"{API}/me/preferences", json={"timezone": "UTC"}).status_code == 200
    lib = library(db)
    seed_two_eras(db, owner, lib)
    rebuild_now(db, owner)
    make_user(db, "other", tz="UTC")
    other = login(TestClient(client.app, base_url="http://testserver"), "other", PASSWORD)
    return {"admin": admin, "owner": owner, "other": other, "lib": lib}


# --- taste evolution --------------------------------------------------------------------------------------------------


def test_comparing_two_years(people: dict[str, Any], db: Session) -> None:
    admin: ApiClient = people["admin"]
    r = admin.post(f"{TM}/compare", json={"periods": ["year:2022", "year:2025"], "dimensions": ALL})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["cached"] is False and body["tz"] == "UTC" and set(body["basis_labels"]) == {"measured", "estimated",
                                                                                               "inferred"}  # fmt: skip
    first, second = body["periods"]
    assert (first["label"], first["coverage"]["state"], first["totals"]["plays"]) == (
        "2022",
        "sufficient",
        144,
    )
    # 2025's history ends on 16 December: rates are per covered day, and the coverage says so
    assert (second["coverage"]["state"], second["coverage"]["covered_days"], second["totals"]["plays"]) == (
        "partial", 350, 192)  # fmt: skip
    assert {w["code"] for w in second["coverage"]["warnings"]} >= {"ends_after_history"}
    assert first["scalars"]["plays_per_day"] == pytest.approx(144 / 365, abs=1e-4)
    assert second["scalars"]["plays_per_day"] == pytest.approx(192 / 350, abs=1e-4)
    dims = body["dimensions"]
    assert set(dims) == set(ALL)
    genres = dims["genres"]
    assert genres["basis"] == "measured" and genres["kind"] == "distribution"
    shares_by_label = {i["label"]: [v["share"] for v in i["values"]] for i in genres["items"]}
    assert shares_by_label == {"Rock": [1.0, 0.0], "Synthwave": [0.0, 1.0]}
    rock = next(i for i in genres["items"] if i["label"] == "Rock")
    assert rock["values"][0]["per_day"] == pytest.approx(144 / 365, abs=1e-4)
    assert genres["differences"][0]["distance"] == 1.0 and genres["differences"][0]["basis"] == "measured"
    assert genres["trends"] == []  # two periods: no trend
    assert [i["label"] for i in dims["decades"]["items"]] == ["1970s", "2010s"]
    assert dims["moods"]["basis"] == "estimated" and dims["audio_features"]["basis"] == "estimated"
    assert all(d["basis"] == "estimated" for d in dims["audio_features"]["differences"])
    assert dims["frequency"]["basis"] == "measured" and dims["frequency"]["differences"][0]["change"] > 0
    assert len(dims["recordings"]["items"]) == 12 and all(i["track"] for i in dims["recordings"]["items"])
    assert [v["plays"] for v in dims["quality"]["values"]] == [
        0,
        0,
    ]  # delivered quality is known from 1.8.0 on
    assert dims["discovery_rate"]["values"][0]["discoveries"] == 6
    assert {w["code"] for w in body["warnings"]} >= {"estimated_features", "ends_after_history"}

    again = admin.post(
        f"{TM}/compare", json={"periods": ["year:2022", "year:2025"], "dimensions": ALL}
    ).json()
    assert again["cached"] is True and again["id"] == body["id"] and again["dimensions"] == dims
    # new plays change the history's data version: the cached answer isn't used any more
    add_plays(db, people["owner"], [Play(datetime(2025, 12, 20, 20, tzinfo=UTC), people["lib"]["synth"][0])])
    rebuild_now(db, people["owner"])
    fresh = admin.post(
        f"{TM}/compare", json={"periods": ["year:2022", "year:2025"], "dimensions": ALL}
    ).json()
    assert fresh["cached"] is False and fresh["periods"][1]["totals"]["plays"] == 193


def test_a_cached_comparison_isnt_used_once_history_changes_before_the_next_build(
    people: dict[str, Any], db: Session
) -> None:
    admin: ApiClient = people["admin"]
    owner: User = people["owner"]
    body = {"periods": ["year:2022", "year:2025"], "dimensions": ["artists", "frequency"]}
    first = admin.post(f"{TM}/compare", json=body).json()
    assert first["cached"] is False and first["periods"][1]["totals"]["plays"] == 192
    assert admin.post(f"{TM}/compare", json=body).json()["cached"] is True
    # an import marks the month for the next build; until that build runs the answer is read from the plays
    add_plays(db, owner, [Play(datetime(2025, 12, 20, 20, tzinfo=UTC), people["lib"]["synth"][0])])
    fresh = admin.post(f"{TM}/compare", json=body).json()
    assert fresh["cached"] is False and fresh["periods"][1]["totals"]["plays"] == 193
    stored = db.scalar(
        select(TimeMachineComparison).where(TimeMachineComparison.id == uuid.UUID(fresh["id"]))
    )
    assert stored is not None and stored.expires_at - stored.created_at == compare.LIVE_TTL
    # a full recount drops the watermark: a cached answer isn't used either
    rebuild_now(db, owner)
    built = admin.post(f"{TM}/compare", json=body).json()
    assert built["cached"] is False and built["periods"][1]["totals"]["plays"] == 193
    aggregates.invalidate(db, owner.id, everything=True, queue_job=False)
    db.commit()
    again = admin.post(f"{TM}/compare", json=body).json()
    assert again["cached"] is False and again["periods"][1]["totals"]["plays"] == 193


def test_before_the_first_count_new_plays_miss_a_cached_comparison(
    people: dict[str, Any], db: Session
) -> None:
    admin: ApiClient = people["admin"]
    owner: User = people["owner"]
    forget_rollups(db, owner)  # nothing counted yet: an import has no month to mark
    body = {"periods": ["year:2022", "year:2025"], "dimensions": ["artists", "frequency"]}
    first = admin.post(f"{TM}/compare", json=body).json()
    assert first["cached"] is False and first["periods"][1]["totals"]["plays"] == 192
    assert admin.post(f"{TM}/compare", json=body).json()["cached"] is True
    assert history.scope(db, owner, ensure=False).complete_through is None
    seed_events(db, owner, [Play(datetime(2025, 12, 20, 20, tzinfo=UTC), people["lib"]["synth"][0])])
    db.commit()
    fresh = admin.post(f"{TM}/compare", json=body).json()
    assert fresh["cached"] is False and fresh["periods"][1]["totals"]["plays"] == 193


def test_trends_now_and_validation(people: dict[str, Any], db: Session) -> None:
    admin: ApiClient = people["admin"]
    other: ApiClient = people["other"]
    three = admin.post(f"{TM}/compare", json={"periods": ["year:2023", "year:2024", "year:2025"],
                                              "dimensions": ["frequency", "genres"]}).json()  # fmt: skip
    assert three["dimensions"]["frequency"]["trends"] == [
        {"key": "plays_per_day", "direction": "rising", "basis": "inferred"}]  # fmt: skip
    assert {(t["direction"], t["basis"]) for t in three["dimensions"]["genres"]["trends"]} <= {
        ("rising", "inferred"), ("falling", "inferred")}  # fmt: skip
    now = admin.post(f"{TM}/compare", json={"periods": ["year:2022", "now"], "dimensions": ["genres"]})
    assert now.status_code == 200, now.text
    assert now.json()["periods"][1]["label"] == "The last 12 months"
    for bad in ({"periods": ["year:2022"]}, {"periods": ["year:2022"] * 7},
                {"periods": ["year:2022", "year:2023"], "dimensions": ["zodiac"]},
                {"periods": ["year:2022", "nonsense"]}):  # fmt: skip
        assert admin.post(f"{TM}/compare", json=bad).status_code == 422, bad
    made = admin.post(
        f"{TM}/eras", json={"title": "Mine", "start_day": "2022-01-01", "end_day": "2022-06-30"}
    )
    era_id = made.json()["id"]
    assert admin.post(f"{TM}/compare", json={"periods": [f"era:{era_id}", "year:2025"]}).status_code == 200
    assert other.post(f"{TM}/compare", json={"periods": [f"era:{era_id}", "year:2025"]}).status_code == 404


def test_known_languages_and_delivered_quality(people: dict[str, Any], db: Session) -> None:
    admin: ApiClient = people["admin"]
    owner: User = people["owner"]
    lib = people["lib"]
    for t in lib["rock"]:
        db.add(TrackLanguage(track_id=t.id, language="en", source="tags", status="known"))
    db.add(TrackLanguage(track_id=lib["synth"][0].id, language="fr", source="tags", status="known"))
    db.add(TrackLanguage(track_id=lib["synth"][1].id, language="de", source="guess", status="inferred"))
    db.commit()
    # plays since 1.8.0 record what was delivered: three original lossless, two converted, one unknown
    ids = seed_events(db, owner, [Play(datetime(2026, 12, 6 + i, 20, tzinfo=UTC), lib["synth"][i % 2])
                                  for i in range(6)])  # fmt: skip
    for event_ids, delivered in ((ids[:3], {"quality": "original", "lossless": True}),
                                 (ids[3:5], {"quality": "high", "lossless": False})):  # fmt: skip
        db.execute(update(ListeningEvent).where(ListeningEvent.id.in_(event_ids)).values(delivered=delivered))
    db.commit()
    body = admin.post(f"{TM}/compare", json={"periods": ["year:2022", "month:2026-12"],
                                             "dimensions": ["languages", "quality"]}).json()  # fmt: skip
    languages = body["dimensions"]["languages"]
    assert [(v["plays"], v["known"]) for v in languages["values"]] == [
        (144, 144),
        (6, 3),
    ]  # inferred never counts
    assert {i["label"]: [v["share"] for v in i["values"]] for i in languages["items"]} == {
        "English": [1.0, 0.0], "French": [0.0, 1.0]}  # fmt: skip
    quality = body["dimensions"]["quality"]
    assert [(v["plays"], v["known"]) for v in quality["values"]] == [(0, 0), (6, 5)]
    assert {i["label"]: i["values"][1]["plays"] for i in quality["items"]} == {"Original file, lossless": 3,
                                                                               "Converted (high)": 2}  # fmt: skip


def test_a_comparison_share_snapshot_is_redacted(people: dict[str, Any], db: Session) -> None:
    admin: ApiClient = people["admin"]
    owner: User = people["owner"]
    body = admin.post(f"{TM}/compare", json={"periods": ["year:2022", "year:2025"],
                                             "dimensions": ["genres", "frequency", "recordings"]}).json()  # fmt: skip
    build = shares.subject("comparison")
    assert build is not None
    snap = build(db, owner, uuid.UUID(body["id"]), dict.fromkeys(shares.REDACTIONS, True))
    assert snap["kind"] == "comparison" and [p["label"] for p in snap["periods"]] == ["2022", "2025"]
    assert all(
        "listened_ms" not in p["totals"] and "minutes_per_day" not in p["scalars"] for p in snap["periods"]
    )
    assert all(p["coverage"]["sources"] is None for p in snap["periods"])
    assert all("minutes_per_day" not in v for v in snap["dimensions"]["frequency"]["values"])
    assert {i["title"] for i in snap["dimensions"]["recordings"]["items"]} >= {"Rock 0", "Synth 0"}
    shown = build(db, owner, uuid.UUID(body["id"]), dict.fromkeys(shares.REDACTIONS, False))
    assert shown["periods"][0]["coverage"]["sources"] == ["Played in Sonara"]
    assert "listened_ms" in shown["periods"][0]["totals"]
    with pytest.raises(NotFound):
        build(db, make_user(db, "stranger", tz="UTC"), uuid.UUID(body["id"]), {})
    with pytest.raises(NotFound):
        compare.get_comparison(db, owner, uuid.uuid4())


def test_a_shared_comparison_leaves_out_a_chapters_name(people: dict[str, Any]) -> None:
    admin: ApiClient = people["admin"]
    made = admin.post(f"{TM}/chapters", json={"title": "Secret job", "start": "2022", "end": "2022"})
    assert made.status_code == 201, made.text
    body = admin.post(f"{TM}/compare", json={"periods": [f"chapter:{made.json()['id']}", "year:2025"],
                                             "dimensions": ["genres"]}).json()  # fmt: skip
    hidden = admin.post(f"{TM}/shares/preview", json={"subject_kind": "comparison", "subject_id": body["id"]})
    assert hidden.status_code == 200, hidden.text
    assert [p["label"] for p in hidden.json()["snapshot"]["periods"]] == ["A life chapter", "2025"]
    assert "Secret job" not in hidden.text
    shown = admin.post(f"{TM}/shares/preview", json={"subject_kind": "comparison", "subject_id": body["id"],
                                                    "redactions": {"chapter_names": False}}).json()  # fmt: skip
    assert [p["label"] for p in shown["snapshot"]["periods"]] == ["Secret job", "2025"]


def test_compare_needs_two_to_six_periods(db: Session) -> None:
    user = make_user(db, "solo", tz="UTC")
    sc = history.scope(db, user)
    one = periods.resolve(db, sc, "year:2022")
    with pytest.raises(ValidationFailed):
        compare.compare(db, user, [one])
    with pytest.raises(ValidationFailed):
        compare.compare(db, user, [one] * 7)


# --- nostalgia recommendations ----------------------------------------------------------------------------------------


def set_added(db: Session, tracks: list[Track], when: datetime) -> None:
    db.execute(update(Track).where(Track.id.in_([t.id for t in tracks])).values(added_at=when))
    db.commit()


@pytest.fixture
def nostalgia(db: Session) -> dict[str, Any]:
    """The two-era history plus: Gravel Lane's rock tracks (a 1990 one never played, one played only in 2024, one
    played before 2022, one with no release year, one from 2024, one hidden from recommendations), Stone Road's
    later album (2024) and Watch releases, a sped-up edit of "Rock 0" and outside candidates with and without
    dates."""
    lib = library(db)
    user = make_user(db, "nora", tz="UTC")
    rock = lib["rock_genre"]
    gravel = make_artist(db, "Gravel Lane")

    def album(title: str, artist: Any, year: int | None) -> Any:
        row = make_album(db, title, artist)
        row.release_year = year
        db.commit()
        return row

    old = make_track(db, "Old Rock", artist=gravel, album=album("Gravel", gravel, 1990))
    later_played = make_track(db, "Later Played Rock", artist=gravel, album=album("Gravel Two", gravel, 1985))
    early_played = make_track(
        db, "Early Played Rock", artist=gravel, album=album("Gravel Three", gravel, 1984)
    )
    undated = make_track(db, "Undated Rock", artist=gravel, album=album("Gravel Undated", gravel, None))
    future = make_track(db, "Future Rock", artist=gravel, album=album("Gravel Future", gravel, 2024))
    hidden = make_track(db, "Hidden Rock", artist=gravel, album=album("Gravel Hidden", gravel, 1988))
    tag(db, [old, later_played, early_played, undated, future, hidden], rock)
    comeback = make_track(db, "Comeback", artist=lib["stone"], album=album("Return", lib["stone"], 2024))
    same_year = make_track(
        db, "Same Year", artist=lib["stone"], album=album("Twenty Two", lib["stone"], 2022)
    )
    tag(db, [comeback, same_year], rock)
    sped = make_track(db, "Rock 0 (Sped Up)", artist="Edit Crew")
    db.add(RecordingRelationship(track_id=sped.id, kind="derived_from", related_track_id=lib["rock"][0].id,
                                 status="confirmed", origin="user", confidence=1.0))  # fmt: skip
    db.add(RecommendationHide(user_id=user.id, entity_type="track", entity_id=hidden.id))
    for title, date_text, lifecycle in (("Road Again", "2025-03-01", "released"), ("Road Then", "2022", "released"),
                                        ("Road Soon", "2027-01-01", "announced")):  # fmt: skip
        db.add(ReleaseGroup(title=title, title_key=title.lower(), artist_id=lib["stone"].id, artist_name="Stone Road",
                            first_release_date=date_text, first_release_year=int(date_text[:4]),
                            date_precision="day" if len(date_text) == 10 else "year", lifecycle=lifecycle))  # fmt: skip
    outside = {}
    for title, release_date, year in (("Outside Rock", "2010-05-01", 2010), ("Undated Outside", None, None),
                                      ("Late Outside", "2023-02-01", 2023)):  # fmt: skip
        ext = ExternalRecording(title=title, artists=["Someone Else"], title_key=title.lower(),
                                artist_key="someone else", genres=["rock"], release_date=release_date,
                                release_year=year)  # fmt: skip
        db.add(ext)
        db.flush()
        db.add(DiscoveryCandidate(user_id=user.id, recording_id=ext.id, section="for_you", score=0.8))
        outside[title] = ext
    db.commit()
    seed_two_eras(db, user, lib)
    seed_events(db, user, [Play(datetime(2024, 3, 1, 9, tzinfo=UTC), later_played),
                           Play(datetime(2021, 12, 30, 9, tzinfo=UTC), early_played)])  # fmt: skip
    # owned then: the rock album and Old Rock were added before 2022, the rest later
    set_added(db, lib["rock"] + [old], datetime(2021, 6, 1, tzinfo=UTC))
    set_added(db, lib["synth"] + [future, comeback, sped], datetime(2023, 6, 1, tzinfo=UTC))
    rebuild_now(db, user)
    library_index.clear_cache()
    return {"user": user, "lib": lib, "old": old, "later_played": later_played, "early_played": early_played,
            "undated": undated, "future": future, "hidden": hidden, "comeback": comeback, "same_year": same_year,
            "sped": sped, "gravel": gravel, "outside": outside}  # fmt: skip


def run(db: Session, user: User, spec: str, mode: str) -> dict[str, Any]:
    sc = history.scope(db, user)
    return recommend.recommendations(db, user, periods.resolve(db, sc, spec), mode, limit=50)


def title_of(item: dict[str, Any]) -> str:
    return str((item["track"] or {}).get("title") or (item["reference"] or {}).get("title"))


def test_authentic_memories_are_only_what_was_played(nostalgia: dict[str, Any], db: Session) -> None:
    out = run(db, nostalgia["user"], "year:2022", "authentic")
    assert out["verified"] is True and out["mode_label"] == "Authentic memories"
    assert {title_of(i) for i in out["items"]} == {f"Rock {i}" for i in range(6)}
    assert all(i["kind"] == "memory" and i["evidence"]["kinds"] == ["played"] for i in out["items"])
    assert sum(i["evidence"]["plays"] for i in out["items"]) == 144
    assert out["coverage"]["state"] == "sufficient"
    rows = recommend.for_period(db, nostalgia["user"], periods.resolve(db, history.scope(db, nostalgia["user"]),
                                                                       "year:2022"), limit=2)  # fmt: skip
    assert len(rows) == 2 and all(r.kind == "memory" for r in rows)


def test_era_discovery_respects_release_dates(nostalgia: dict[str, Any], db: Session) -> None:
    out = run(db, nostalgia["user"], "year:2022", "era_discovery")
    assert out["verified"] is False and {n["code"] for n in out["notes"]} == {"release_dates"}
    titles = [title_of(i) for i in out["items"]]
    # released by the end of 2022, matching its rock, never played by then (a 2024 play doesn't count)
    assert {"Old Rock", "Later Played Rock", "Outside Rock"} <= set(titles)
    for absent in ("Undated Rock", "Future Rock", "Early Played Rock", "Hidden Rock", "Same Year", "Undated Outside",
                   "Late Outside", *(f"Rock {i}" for i in range(6))):  # fmt: skip
        assert absent not in titles, absent
    assert all(
        i["kind"] == "recommendation" and i["evidence"]["kinds"] == ["recommended"] for i in out["items"]
    )
    old = next(i for i in out["items"] if title_of(i) == "Old Rock")
    assert (
        old["evidence"]["reason"] == "Released in 1990, like your 2022 favorites" and old["playable"] is True
    )
    outside = next(i for i in out["items"] if title_of(i) == "Outside Rock")
    assert outside["playable"] is False and outside["reference"]["reason"] == "not_imported"
    assert outside["evidence"]["release_date"] == "2010-05-01" and outside["evidence"]["external"] is True
    # library suggestions come before outside ones
    assert titles.index("Outside Rock") > titles.index("Old Rock")


def test_then_and_now_offers_later_releases_never_as_listened(nostalgia: dict[str, Any], db: Session) -> None:
    out = run(db, nostalgia["user"], "year:2022", "then_and_now")
    titles = [title_of(i) for i in out["items"]]
    assert "Comeback" in titles and "Road Again" in titles
    for absent in ("Same Year", "Road Then", "Road Soon", "Rock 0"):
        assert absent not in titles, absent
    comeback = next(i for i in out["items"] if title_of(i) == "Comeback")
    assert comeback["evidence"]["reason"] == "Released in 2024 by Stone Road, after your 2022 listening"
    watch = next(i for i in out["items"] if title_of(i) == "Road Again")
    assert watch["playable"] is False and watch["kind"] == "recommendation"
    assert watch["evidence"]["kinds"] == ["recommended"] and watch["evidence"]["source"] == "watch"
    assert (watch["evidence"]["release_date"], watch["evidence"]["date_precision"]) == ("2025-03-01", "day")
    assert "plays" not in watch["evidence"] and "played" not in watch["evidence"]["kinds"]


def test_an_artist_journey_then_and_now_adds_their_later_releases(
    nostalgia: dict[str, Any], db: Session
) -> None:
    """BR's journey ``then_and_now`` mode: the artist's most played recordings, then what they released after your
    span with them (these recommendations, the artist's only)."""
    from sonara.services.timemachine import artists

    stone = nostalgia["lib"]["stone"]
    modes = artists.journey(db, nostalgia["user"], stone.id)["modes"]
    then = modes["history"][:10]
    assert modes["then_and_now"][: len(then)] == then
    later = modes["then_and_now"][len(then) :]
    assert f"t:{nostalgia['comeback'].id}" in later  # released after your last listen, never played
    assert not set(later) & set(modes["history"])


def test_an_artist_journey_soundtrack_then_and_now_without_periods(
    nostalgia: dict[str, Any], db: Session
) -> None:
    """Without periods, an artist journey soundtrack's ``then_and_now`` reads your earliest year with the artist and
    the last 90 days, then suggests what they released after it."""
    from sonara.models import TimeMachineMixEntry, TimeMachineMixSnapshot
    from sonara.services.timemachine import mixes

    user, stone = nostalgia["user"], nostalgia["lib"]["stone"]
    made = mixes.generate(db, user, {"strategy": "artist_journey", "artist_id": str(stone.id),
                                     "journey": "then_and_now", "max_tracks": 20})  # fmt: skip
    assert isinstance(made, TimeMachineMixSnapshot)
    today = history.scope(db, user).today
    recent = f"range:{(today - timedelta(days=89)).isoformat()}..{today.isoformat()}"
    resolved = made.config["resolved_periods"]
    assert [p["spec"] for p in resolved] == ["year:2022", recent]
    assert resolved[1]["label"] == "The last 90 days"
    rows = list(db.scalars(select(TimeMachineMixEntry).where(TimeMachineMixEntry.snapshot_id == made.id)))
    played = {r.recording_key for r in rows if r.kind == "memory"}
    assert played and played <= {f"t:{t.id}" for t in nostalgia["lib"]["rock"]}
    comeback = next(r for r in rows if r.recording_key == f"t:{nostalgia['comeback'].id}")
    assert comeback.kind == "recommendation"  # released after your 2022 listening, never played
    # an artist you haven't played: no periods made up, nothing to read
    unheard = make_artist(db, "Never Played")
    make_track(db, "Unheard", artist=unheard)
    db.commit()
    quiet = mixes.generate(db, user, {"strategy": "artist_journey", "artist_id": str(unheard.id),
                                      "journey": "then_and_now"})  # fmt: skip
    assert isinstance(quiet, TimeMachineMixSnapshot) and quiet.config["resolved_periods"] == []


@pytest.mark.parametrize("mode", ["era_discovery", "then_and_now", "historical_library", "extended"])
def test_soundtracks_mix_in_the_real_recommendations(
    mode: str, nostalgia: dict[str, Any], db: Session
) -> None:
    """BM's ``include_recommendations`` with every recommendation mode of this area: the suggestions are mixed in as
    ``recommendation`` (or ``owned_then``) entries with the reason these recommendations give, never as memories."""
    from sonara.models import TimeMachineMixEntry, TimeMachineMixSnapshot
    from sonara.services.timemachine import mixes

    user = nostalgia["user"]
    suggested = {
        row.key: row
        for row in recommend.for_period(
            db, user, periods.resolve(db, history.scope(db, user), "year:2022"), mode
        )
        if row.kind != "memory"
    }
    assert suggested and all(r.evidence.get("reason") for r in suggested.values())
    made = mixes.generate(db, user, {"strategy": "most_played", "periods": ["year:2022"], "max_tracks": 20,
                                     "include_recommendations": True, "recommendation_mode": mode})  # fmt: skip
    assert isinstance(made, TimeMachineMixSnapshot)
    rows = list(db.scalars(select(TimeMachineMixEntry).where(TimeMachineMixEntry.snapshot_id == made.id)))
    mixed = [r for r in rows if r.evidence.get("mixed_in") == "recommendations"]
    assert mixed and made.counts["recommendations"] + made.counts["owned_then"] == len(mixed)
    for row in mixed:
        assert row.recording_key in suggested and row.kind == suggested[row.recording_key].kind
        assert row.kind in ("recommendation", "owned_then")
        assert row.evidence["reason_label"] == suggested[row.recording_key].evidence["reason"]


def test_extended_memories_keep_versions_apart(nostalgia: dict[str, Any], db: Session) -> None:
    out = run(db, nostalgia["user"], "year:2022", "extended")
    by_title = {title_of(i): i for i in out["items"]}
    assert by_title["Rock 0 (Sped Up)"]["evidence"]["reason"] == "An edit of Rock 0, which you played in 2022"
    related = [i for t, i in by_title.items() if t in {"Old Rock", "Later Played Rock", "Early Played Rock",
                                                       "Undated Rock", "Future Rock"}]  # fmt: skip
    assert related and all(i["evidence"]["reason"] == "By an artist related to Stone Road, from your 2022 listening"
                           for i in related)  # fmt: skip
    assert "Hidden Rock" not in by_title and not any(t.startswith("Rock ") and "(" not in t for t in by_title)
    assert not any(t.startswith("Synth") for t in by_title)  # not related (another genre)


def test_historical_library_is_approximate_and_labeled_owned(nostalgia: dict[str, Any], db: Session) -> None:
    out = run(db, nostalgia["user"], "year:2022", "historical_library")
    assert [n["code"] for n in out["notes"]] == ["approximate"]
    played = [i for i in out["items"] if "played" in i["evidence"]["kinds"]]
    assert {title_of(i) for i in played} == {f"Rock {i}" for i in range(6)}
    assert all(i["kind"] == "owned_then" and i["evidence"]["kinds"] == ["owned", "played"] for i in played)
    suggested = [i for i in out["items"] if "played" not in i["evidence"]["kinds"]]
    assert {title_of(i) for i in suggested} == {"Old Rock"}
    assert (
        suggested[0]["evidence"]["kinds"] == ["owned", "recommended"]
        and suggested[0]["evidence"]["approximate"]
    )


def test_recommendation_route(nostalgia: dict[str, Any], client: TestClient, db: Session) -> None:
    complete_setup(client)
    user: User = nostalgia["user"]
    api = login(TestClient(client.app, base_url="http://testserver"), user.username, PASSWORD)
    r = api.get(f"{TM}/recommendations", params={"period": "year:2022", "mode": "era_discovery", "limit": 3})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["mode"] == "era_discovery" and body["period"]["label"] == "2022" and len(body["items"]) <= 3
    # Phase 43: what was suggested is remembered for Insights, what they played then isn't a recommendation
    offered = db.scalars(select(RecommendationOffer)).all()
    assert {(o.surface, o.algorithm, o.recording_key) for o in offered} == {
        ("time_machine", "era_discovery", i["key"]) for i in body["items"]
    }
    owned = api.get(
        f"{TM}/recommendations", params={"period": "year:2022", "mode": "historical_library"}
    ).json()
    played = {i["key"] for i in owned["items"] if "played" in i["evidence"]["kinds"]}
    remembered = {
        o.recording_key
        for o in db.scalars(select(RecommendationOffer))
        if o.algorithm == "historical_library"
    }
    assert played and remembered == {i["key"] for i in owned["items"]} - played
    assert api.get(f"{TM}/recommendations", params={"period": "year:2022"}).json()["verified"] is True
    assert {o.algorithm for o in db.scalars(select(RecommendationOffer))} == {
        "era_discovery",
        "historical_library",
    }
    assert api.get(f"{TM}/recommendations", params={"period": "year:2022", "mode": "best"}).status_code == 422
    assert api.get(f"{TM}/recommendations", params={"period": "nonsense"}).status_code == 422
    with pytest.raises(ValidationFailed):
        recommend.build(db, user, periods.resolve(db, history.scope(db, user), "year:2022"), "best")


def test_a_period_without_plays_has_nothing_to_suggest(nostalgia: dict[str, Any], db: Session) -> None:
    out = run(db, nostalgia["user"], "year:2019", "era_discovery")
    assert out["items"] == [] and "no_plays" in {n["code"] for n in out["notes"]}
    assert date.fromisoformat(out["period"]["end_day"]) == date(2019, 12, 31)


def test_restricted_tracks_are_counted_never_named(db: Session) -> None:
    lib = library(db)
    user = make_user(db, "rae", tz="UTC", hide_explicit=True)
    loud = make_track(db, "Loud Rock", artist="Stone Road", explicit=True)
    tag(db, [loud], make_genre(db, "Rock"))
    seed_two_eras(db, user, lib)
    seed_events(db, user, monthly([loud], [(2022, 3)], 5))
    rebuild_now(db, user)
    out = run(db, user, "year:2022", "authentic")
    assert "Loud Rock" not in {title_of(i) for i in out["items"]} and out["hidden"] >= 1
    assert "restricted_hidden" in {w["code"] for w in out["warnings"]}
