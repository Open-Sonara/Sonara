"""Sonara Blend (Phase 42): what tastes have in common and where they meet (decisions §6.6): the analysis for one person,
bridges, artists like others and which recording of a song suits a group."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import (
    Blend,
    BlendJob,
    CompositionGenre,
    Playlist,
    RecordingArtistCredit,
    RecordingRelationship,
    Track,
    User,
    UserTrackStatistics,
)
from sonara.services.blend.taste import analysis, bridging, gate
from sonara.services.blend.taste.document import GuestArtist, GuestInput, MemberTaste, TasteProfile
from tests import blend_helpers as h
from tests.blend_taste_helpers import Dispatched, compare, current, key, people_are_read_again


@pytest.fixture(autouse=True)
def _read_again(monkeypatch: pytest.MonkeyPatch) -> None:
    people_are_read_again(monkeypatch)


def _titles(section: dict[str, Any]) -> list[str]:
    return [r["item"]["track"]["title"] for r in section["items"]]


def _names(section: dict[str, Any]) -> list[str]:
    return [r["name"] for r in section["items"]]


def _who(row: dict[str, Any]) -> list[str]:
    return [p["name"] for p in row["people"]]


def _look(db: Session, blend: Blend, user: User) -> dict[str, Any]:
    """What this person sees once the job has prepared it."""
    db.expire_all()
    analysis.prepare(db, blend)
    return analysis.shared(db, blend, user)


def _tastes(**profiles: TasteProfile) -> dict[uuid.UUID, MemberTaste]:
    """Tastes of people who share everything, without a Blend."""
    from sonara.services.blend import registry

    return {
        uuid.uuid5(uuid.NAMESPACE_DNS, name): MemberTaste(
            uuid.uuid5(uuid.NAMESPACE_DNS, name), None, "user", "participant", profile, frozenset(registry.SWITCHES),
            named=True, confidence=profile.confidence,
        )
        for name, profile in profiles.items()
    }  # fmt: skip


def _id(name: str) -> uuid.UUID:
    return uuid.uuid5(uuid.NAMESPACE_DNS, name)


# --- what they have in common ---------------------------------------------------------------------------------------


@pytest.fixture
def trio(db: Session, dispatched: Dispatched) -> dict[str, Any]:
    """Ana, Ben and Cleo. Everyone likes "Everyone"; Ana and Ben also "Two"; each has something of their own."""
    ana, ben, cleo = (h.make_user(db, n) for n in ("ana", "ben", "cleo"))
    for person in (ana, ben, cleo):
        person.display_name = person.username.title()
    ada, bo = h.make_artist(db, "Ada"), h.make_artist(db, "Bo")
    album = h.make_album(db, "First album", ada)
    rock, metal = h.genre(db, "Rock"), h.genre(db, "Metal")
    songs = {
        "everyone": h.song(db, "Everyone", artist=ada, album=album, genres=[rock], year=1994),
        "two": h.song(db, "Two", artist=ada, album=album, genres=[rock]),
        "anas": h.song(db, "Only Ana", artist=bo, genres=[rock]),
        "bens": h.song(db, "Only Ben", artist=ada, genres=[metal]),
    }
    e, t, a, b = (songs[n] for n in ("everyone", "two", "anas", "bens"))
    common = {"genres": {rock: 0.9, metal: 0.1}, "artists": {ada: 0.7, bo: 0.3}}
    h.store_profile(db, ana, h.make_profile(tracks={e: 0.9, t: 0.8, a: 0.7}, albums={album: 1}, **common))
    h.store_profile(db, ben, h.make_profile(tracks={e: 0.6, t: 0.7, b: 0.5}, albums={album: 1}, **common))
    h.store_profile(
        db, cleo, h.make_profile(tracks={e: 0.5}, likes=[album], genres={rock: 1}, artists={bo: 1})
    )
    blend = h.make_blend(db, ana, ben, cleo)
    return {"blend": blend, "ana": ana, "ben": ben, "cleo": cleo, "album": album, "rock": rock, "metal": metal,
            "ada": ada, "bo": bo, **songs}  # fmt: skip


def test_what_everyone_likes_comes_first_with_who_likes_it(db: Session, trio: dict[str, Any]) -> None:
    found = _look(db, trio["blend"], trio["ana"])
    assert found["reason"] is None and found["counted"] == found["participants"] == 3 and not found["waiting"]
    sections = found["sections"]
    assert tuple(sections) == analysis.SECTIONS
    tracks = sections["tracks"]
    assert _titles(tracks) == ["Everyone", "Two"] and tracks["of"] == 3
    first, second = tracks["items"]
    assert first["everyone"] and _who(first) == ["You", "Ben", "Cleo"] and first["others"] == 0
    assert not second["everyone"] and _who(second) == ["You", "Ben"]
    assert first["item"]["key"] == key(trio["everyone"]) and first["item"]["playable"]
    assert _names(sections["albums"]) == ["First album"] and sections["albums"]["items"][0]["everyone"]
    assert "share" not in sections["albums"]["items"][0]["people"][0]
    assert _names(sections["artists"])[0] == "Bo"  # all three
    assert _names(sections["genres"]) == ["Rock", "Metal"]
    rock = sections["genres"]["items"][0]
    assert {p["name"]: p["share"] for p in rock["people"]} == {"You": 0.9, "Ben": 0.9, "Cleo": 1.0}


def test_known_to_one_and_new_to_others(db: Session, trio: dict[str, Any]) -> None:
    sections = _look(db, trio["blend"], trio["ana"])["sections"]
    rows = {r["item"]["track"]["title"]: r for r in sections["known"]["items"]}
    assert set(rows) == {"Only Ana", "Only Ben"}
    assert _who(rows["Only Ana"]) == ["You"] and _who(rows["Only Ana"]["new_to"]) == ["Ben", "Cleo"]
    assert _who(rows["Only Ben"]) == ["Ben"] and _who(rows["Only Ben"]["new_to"]) == ["You", "Cleo"]
    # "Only Ana" is rock by Bo: that fits everyone
    found = {r["item"]["track"]["title"]: r for r in sections["discoveries"]["items"]}
    assert "Only Ana" in found
    fits = found["Only Ana"]
    assert [a["name"] for a in fits["fits"]["artists"]] == ["Bo"]
    assert [g["name"] for g in fits["fits"]["genres"]] == ["Rock"] and "Cleo" in _who(fits["for"])


def test_new_is_only_said_about_people_who_share_all_their_listening(
    db: Session, trio: dict[str, Any]
) -> None:
    from sonara.core.timeutil import utcnow

    blend, ana, ben, cleo = (trio[k] for k in ("blend", "ana", "ben", "cleo"))
    h.share(db, blend, ben, historical=False)  # he may have played it years ago
    day = utcnow().date()
    h.member(db, blend, cleo).history_from = day
    db.commit()
    profile = h.make_profile(tracks={trio["everyone"]: 0.5})
    h.store_profile(db, cleo, profile, since=day)
    rows = _look(db, blend, ana)["sections"]["known"]["items"]
    assert [r["item"]["track"]["title"] for r in rows] == ["Only Ben"]
    assert _who(rows[0]["new_to"]) == ["You"]


def test_another_recording_of_a_song_someone_knows_is_not_new(db: Session, trio: dict[str, Any]) -> None:
    blend, ana, ben, cleo = (trio[k] for k in ("blend", "ana", "ben", "cleo"))
    live = h.song(db, "Only Ana (live)", artist="Bo", versions=["live"])
    song = h.work(db, "Only Ana", trio["anas"], live)
    mine = h.make_profile(tracks={trio["anas"]: 0.7})
    mine.affinities[0].work_id = song.id
    theirs = h.make_profile(tracks={live: 0.6})
    theirs.affinities[0].work_id = song.id
    h.store_profile(db, ana, mine)
    h.store_profile(db, ben, theirs)
    sections = _look(db, blend, cleo)["sections"]
    rows = {r["item"]["track"]["title"]: _who(r["new_to"]) for r in sections["known"]["items"]}
    assert rows["Only Ana"] == rows["Only Ana (live)"] == ["You"]
    (versions,) = sections["versions"]["items"]
    by = {
        tuple(_who(v)): (v["item"]["track"]["title"], [t["id"] for t in v["types"]])
        for v in versions["versions"]
    }
    assert by == {("Ana",): ("Only Ana", []), ("Ben",): ("Only Ana (live)", ["live"])}


def test_a_full_profile_is_checked_against_what_was_played(
    db: Session, trio: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Someone with thousands of recordings has only the strongest in their profile: "new to them" needs a look."""
    ben, anas = trio["ben"], trio["anas"]
    monkeypatch.setattr(analysis, "MAX_AFFINITIES", 3)
    db.add(UserTrackStatistics(user_id=ben.id, track_id=anas.id, play_count=1))
    db.commit()
    rows = {
        r["item"]["track"]["title"]: r
        for r in _look(db, trio["blend"], trio["ana"])["sections"]["known"]["items"]
    }
    assert _who(rows["Only Ana"]["new_to"]) == ["Cleo"]


def test_what_someone_dislikes_is_not_offered_to_them(db: Session, trio: dict[str, Any]) -> None:
    h.store_profile(db, trio["cleo"], h.make_profile(tracks={trio["everyone"]: 0.5}, genres={trio["rock"]: 1},
                                                     dislikes=[trio["bo"], trio["bens"]]))  # fmt: skip
    sections = _look(db, trio["blend"], trio["ana"])["sections"]
    for section in ("known", "discoveries"):
        for row in sections[section]["items"]:
            assert "Cleo" not in _who(row["new_to" if section == "known" else "for"])


# --- who may read what ----------------------------------------------------------------------------------------------


def test_switches_act_at_once(db: Session, trio: dict[str, Any]) -> None:
    blend, ana, ben = trio["blend"], trio["ana"], trio["ben"]
    assert _titles(_look(db, blend, ana)["sections"]["tracks"]) == ["Everyone", "Two"]
    h.share(db, blend, ben, tracks=False)
    sections = _look(db, blend, ana)["sections"]
    assert _titles(sections["tracks"]) == ["Everyone"] and sections["tracks"]["of"] == 2
    assert _who(sections["tracks"]["items"][0]) == ["You", "Cleo"]
    assert "Only Ben" not in _titles(sections["known"])
    h.share(db, blend, ben, statistics=False, attribution=False)
    rock = _look(db, blend, ana)["sections"]["genres"]["items"][0]
    assert {p["name"]: p["share"] for p in rock["people"]} == {
        "You": 0.9
    }  # (one unnamed person: nobody else is)
    assert rock["others"] is None
    h.leave(db, blend, ben)
    sections = _look(db, blend, ana)["sections"]
    assert "'Ben'" not in str(sections) and _names(sections["genres"]) == ["Rock"]


def test_with_statistics_off_nobody_else_sees_a_share(db: Session, trio: dict[str, Any]) -> None:
    h.share(db, trio["blend"], trio["ben"], statistics=False)
    rock = _look(db, trio["blend"], trio["ana"])["sections"]["genres"]["items"][0]
    assert {p["name"]: p["share"] for p in rock["people"]} == {"You": 0.9, "Ben": None, "Cleo": 1.0}


def test_one_person_without_a_name_guards_everyone(db: Session, trio: dict[str, Any]) -> None:
    blend, ana, ben, cleo = (trio[k] for k in ("blend", "ana", "ben", "cleo"))
    h.share(db, blend, ben, anonymous=True)
    found = _look(db, blend, ana)
    assert "'Ben'" not in str(found) and str(h.member(db, blend, ben).id) not in str(found)
    assert "'Cleo'" not in str(found)  # or the missing name would be Ben's
    row = found["sections"]["tracks"]["items"][0]
    assert _who(row) == ["You"] and row["others"] is None and row["everyone"]
    assert found["sections"]["contrasts"]["items"] == []
    # two people without a name can't be told apart: the others are named again
    h.share(db, blend, cleo, anonymous=True)
    row = _look(db, blend, ana)["sections"]["tracks"]["items"][0]
    assert _who(row) == ["You"] and row["others"] == 2


def test_each_viewer_gets_what_their_restrictions_allow(db: Session, trio: dict[str, Any]) -> None:
    """Whoever looks first doesn't decide what the others see."""
    blend, ana, cleo = trio["blend"], trio["ana"], trio["cleo"]
    trio["two"].explicit = True
    trio["anas"].explicit = True
    cleo.restrictions = {"hide_explicit": True}
    db.commit()
    from sonara.services import restrictions

    with restrictions.scoped(db, cleo):  # as in her request
        seen = _look(db, blend, cleo)["sections"]
    assert _titles(seen["tracks"]) == ["Everyone"] and seen["tracks"]["hidden"] == 1
    assert _titles(seen["known"]) == ["Only Ben"] and seen["known"]["hidden"] == 1
    assert "Bo" not in _names(seen["artists"]) and seen["artists"]["hidden"] == 1  # all his music is explicit
    assert "Two" not in str(seen) and "Bo" not in str(seen)
    assert _titles(_look(db, blend, ana)["sections"]["tracks"]) == ["Everyone", "Two"]


def test_too_little_is_said_instead_of_found(db: Session, dispatched: Dispatched) -> None:
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    blend = h.make_blend(db, ana, ben)
    found = _look(db, blend, ana)
    assert found["reason"]["code"] == "waiting" and found["sections"] == {} and found["waiting"]
    assert found["counted"] == 0
    h.store_profile(db, ana, h.make_profile(plays=3, genres={h.genre(db, "Rock"): 1}))
    h.store_profile(db, ben)
    assert _look(db, blend, ana)["reason"]["code"] == "too_little"
    h.share(db, blend, ben, artists=False, tracks=False, genres=False)
    assert _look(db, blend, ana)["reason"]["code"] == "few_people"


def test_people_with_nothing_in_common_get_empty_lists_and_contrasts(
    db: Session, dispatched: Dispatched
) -> None:
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    ana.display_name, ben.display_name = "Ana", "Ben"
    metal, pop = h.genre(db, "Metal"), h.genre(db, "Pop")
    h.store_profile(db, ana, h.make_profile(genres={metal: 1}, decades={"1980": 1}, languages={"de": 1},
                                            sound={"energy": 0.9, "bpm": 160}))  # fmt: skip
    h.store_profile(db, ben, h.make_profile(genres={pop: 1}, decades={"2010": 1}, languages={"ja": 1},
                                            sound={"energy": 0.4, "bpm": 100}))  # fmt: skip
    blend = h.make_blend(db, ana, ben)
    sections = _look(db, blend, ana)["sections"]
    assert all(
        sections[s]["items"] == [] for s in ("tracks", "artists", "genres", "albums", "versions", "bridges")
    )
    texts = {r["text"] for r in sections["contrasts"]["items"]}
    assert "There's much more Metal in your music than in Ben's music." in texts
    assert "There's much more music from the 1980s in your music than in Ben's music." in texts
    assert "There's much more music in Japanese in Ben's music than in your music." in texts
    assert "Your music is more energetic than Ben's music." in texts
    assert "Your music is faster than Ben's music." in texts
    h.share(db, blend, ben, compatibility=False)  # his music isn't compared with anyone's
    assert _look(db, blend, ana)["sections"]["contrasts"]["items"] == []


def test_missing_tags_are_not_a_contrast(db: Session, dispatched: Dispatched) -> None:
    """Someone whose music has no languages isn't someone who plays little Japanese music."""
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    rock = h.genre(db, "Rock")
    h.store_profile(db, ana, h.make_profile(genres={rock: 1}, languages={"ja": 1}, sound={"energy": 0.9}))
    silent = h.make_profile(genres={rock: 1})
    h.store_profile(db, ben, silent)
    blend = h.make_blend(db, ana, ben)
    assert _look(db, blend, ana)["sections"]["contrasts"]["items"] == []


def test_a_guest_counts_with_what_they_chose(db: Session, trio: dict[str, Any]) -> None:
    blend = trio["blend"]
    rows = [{"key": key(trio["everyone"]), "rating": 5}, {"key": key(trio["two"]), "rating": 5}]
    given = GuestInput.model_validate({
        "artists": [GuestArtist(name="Ada", id=trio["ada"].id).model_dump(mode="json")],
        "genres": [str(trio["rock"].id)], "ratings": rows,
    })  # fmt: skip
    h.guest(db, blend, "Gil", taste=given)
    sections = _look(db, blend, trio["ana"])["sections"]
    (first, *_) = sections["tracks"]["items"]
    assert "Gil" in _who(first) or first["others"] == 0
    for row in sections["known"]["items"]:
        assert "Gil" not in _who(row["new_to"])  # nobody knows what a guest has heard


# --- keeping it -----------------------------------------------------------------------------------------------------


def _open(db: Session, blend: Blend, user: User) -> dict[str, Any]:
    """The page as it is, with nothing prepared first."""
    db.expire_all()
    found = analysis.shared(db, blend, user)
    db.commit()
    return found


def _asked(db: Session, blend: Blend) -> int:
    """Comparisons that are waiting to run."""
    return len(db.scalars(select(BlendJob).where(BlendJob.blend_id == blend.id, BlendJob.kind == "compatibility",
                                                 BlendJob.status == "queued")).all())  # fmt: skip


def test_only_the_job_looks_for_it(
    db: Session, dispatched: Dispatched, trio: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    blend, ana, ben, cleo = (trio[k] for k in ("blend", "ana", "ben", "cleo"))
    current(db, ana, ben, cleo)
    h.run_jobs_inline(dispatched)
    calls: list[int] = []
    real = analysis._found
    monkeypatch.setattr(analysis, "_found", lambda *a: calls.append(1) or real(*a))
    analysis.forget(db, blend_id=blend.id)
    nothing = _open(db, blend, ana)
    assert nothing["reason"]["code"] == "waiting" and nothing["counted"] is None and nothing["sections"] == {}
    assert calls == [] and _asked(db, blend) == 1
    _open(db, blend, cleo)
    assert _asked(db, blend) == 1  # however many look
    assert set(h.run_jobs_inline(dispatched)) == {"completed"} and calls == [1]
    first = _open(db, blend, ana)
    assert first["counted"] == 3 and _open(db, blend, cleo)["counted"] == 3 and calls == [1]
    assert _asked(db, blend) == 0

    analysis.forget(db, user_id=ana.id)
    assert _open(db, blend, ana)["reason"]["code"] == "waiting" and calls == [1]


def test_a_changed_switch_hides_it_until_the_job_is_through(
    db: Session, dispatched: Dispatched, trio: dict[str, Any]
) -> None:
    blend, ana, ben, cleo = (trio[k] for k in ("blend", "ana", "ben", "cleo"))
    current(db, ana, ben, cleo)
    compare(db, dispatched, blend)
    first = _open(db, blend, ana)
    assert "Ben" in str(first["sections"]["genres"])
    h.share(db, blend, ben, genres=False)
    gap = _open(db, blend, ana)
    assert gap["reason"]["code"] == "waiting" and gap["sections"] == {}
    current(db, ana, ben, cleo)
    compare(db, dispatched, blend)
    after = _open(db, blend, ana)
    assert after["sections"] and "Ben" not in str(after["sections"]["genres"])
    h.share(db, blend, ben, genres=True)
    assert _open(db, blend, ana)["sections"] == {}  # what was found before isn't used again either


def test_a_switch_that_changes_while_it_is_prepared(
    db: Session, dispatched: Dispatched, trio: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Found with more than someone shares by now: not kept."""
    blend, ben = trio["blend"], trio["ben"]
    real = analysis._found

    def meanwhile(*args: Any) -> Any:
        found = real(*args)
        h.share(db, blend, ben, genres=False)
        return found

    monkeypatch.setattr(analysis, "_found", meanwhile)
    analysis.prepare(db, blend)
    assert _open(db, blend, trio["ana"])["reason"]["code"] == "waiting"


def test_new_profiles_keep_the_last_findings_until_the_job_is_through(
    db: Session, dispatched: Dispatched, trio: dict[str, Any]
) -> None:
    blend, ana, ben, cleo = (trio[k] for k in ("blend", "ana", "ben", "cleo"))
    current(db, ana, ben, cleo)
    compare(db, dispatched, blend)
    h.store_profile(db, cleo, h.make_profile(tracks={trio["two"]: 0.9}))
    current(db, ana, ben, cleo)
    seen = _open(db, blend, ana)
    assert _titles(seen["sections"]["tracks"])[0] == "Everyone" and _asked(db, blend) == 1
    h.run_jobs_inline(dispatched)
    assert _titles(_open(db, blend, ana)["sections"]["tracks"])[0] == "Two"


def test_a_closed_blend_reads_nobody(db: Session, dispatched: Dispatched, trio: dict[str, Any]) -> None:
    blend, ana = trio["blend"], trio["ana"]
    current(db, ana, trio["ben"], trio["cleo"])
    compare(db, dispatched, blend)
    blend.status = "archived"
    db.commit()
    assert _open(db, blend, ana)["sections"]  # what was found is still there
    analysis.forget(db, blend_id=blend.id)
    found = _open(db, blend, ana)
    assert found["reason"]["code"] == "closed" and not found["waiting"] and _asked(db, blend) == 0


def test_a_failing_analysis_does_not_stop_the_scores(
    db: Session, dispatched: Dispatched, trio: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.blend_taste_helpers import points

    current(db, trio["ana"], trio["ben"], trio["cleo"])

    def broken(*_: Any) -> Any:
        raise RuntimeError("no")

    monkeypatch.setattr(analysis, "_found", broken)
    assert set(compare(db, dispatched, trio["blend"])) == {"completed"}
    assert points(db, trio["blend"])


# --- bridges --------------------------------------------------------------------------------------------------------


@pytest.fixture
def poles(db: Session) -> dict[str, Any]:
    """Ana plays metal, Ben electronic music."""
    metal, electronic = h.genre(db, "Metal"), h.genre(db, "Electronic")
    return {
        "metal": metal,
        "electronic": electronic,
        "iron": h.make_artist(db, "Iron"),
        "volt": h.make_artist(db, "Volt"),
    }


def _poles(p: dict[str, Any], **more: Any) -> dict[uuid.UUID, MemberTaste]:
    return _tastes(
        ana=h.make_profile(genres={p["metal"]: 1}, artists={p["iron"]: 1}, **more.get("ana", {})),
        ben=h.make_profile(genres={p["electronic"]: 1}, artists={p["volt"]: 1}, **more.get("ben", {})),
    )


def test_hybrid_genres_connect_two_tastes(db: Session, poles: dict[str, Any]) -> None:
    hybrid = h.genre(db, "Electronic metal", parent=poles["metal"])  # below metal, named after both
    both = h.song(db, "Machine", artist="Third", genres=[hybrid])
    tagged = h.song(db, "Two tags", artist="Fourth", genres=[poles["metal"], poles["electronic"]])
    h.song(db, "Only metal", artist="Fifth", genres=[poles["metal"]])
    h.song(db, "Gone", artist="Sixth", genres=[hybrid], available=False)
    found = [b for b in bridging.bridges(db, _poles(poles)) if b.kind == "genre"]
    assert {(b.ref_id, b.keys) for b in found} == {(hybrid.id, (key(both),)), (None, (key(tagged),))}
    for b in found:
        assert b.strength > 0
        sides = dict(zip(b.evidence["genres"], (b.side_a, b.side_b), strict=True))
        assert sides == {str(poles["metal"].id): (_id("ana"),), str(poles["electronic"].id): (_id("ben"),)}


def test_what_someone_dislikes_is_no_bridge(db: Session, poles: dict[str, Any]) -> None:
    third = h.make_artist(db, "Third")
    h.song(db, "Machine", artist=third, genres=[poles["metal"], poles["electronic"]])
    assert bridging.bridges(db, _poles(poles))
    assert bridging.bridges(db, _poles(poles, ben={"dislikes": [third]})) == []


def test_an_artist_of_both_genres_and_a_cover(db: Session, poles: dict[str, Any]) -> None:
    across = h.make_artist(db, "Across")
    heavy = [h.song(db, f"Heavy {i}", artist=across, genres=[poles["metal"]]) for i in range(2)]
    light = [h.song(db, f"Light {i}", artist=across, genres=[poles["electronic"]]) for i in range(2)]
    h.song(db, "Compilation", artist="Various Artists", genres=[poles["metal"]])
    original = h.song(db, "Song", artist="Iron", genres=[poles["metal"]])
    cover = h.song(db, "Song (cover)", artist="Volt", genres=[poles["electronic"]], versions=["cover"])
    song = h.work(db, "Song", original, cover)
    found = {b.kind: b for b in bridging.bridges(db, _poles(poles))}
    artist = found["artist"]
    assert artist.ref_id == across.id and set(artist.keys) == {key(t) for t in heavy + light}
    assert set(found["cover"].keys) == {key(original), key(cover)} and found["cover"].evidence[
        "work_id"
    ] == str(song.id)
    assert (found["cover"].keys[0] == key(original)) == (found["cover"].side_a == (_id("ana"),))
    # a suggested link is not a fact
    link = db.query(RecordingRelationship).filter_by(track_id=cover.id).one()
    link.status = "suggested"
    db.commit()
    assert "cover" not in {b.kind for b in bridging.bridges(db, _poles(poles))}


def test_a_recording_in_another_genre_than_its_song(db: Session, poles: dict[str, Any]) -> None:
    remake = h.song(db, "Remake", artist="Someone", genres=[poles["electronic"]])
    song = h.work(db, "Old song", remake)
    db.add(CompositionGenre(composition_id=song.id, genre_id=poles["metal"].id))
    db.commit()
    (found,) = [b for b in bridging.bridges(db, _poles(poles)) if b.kind == "cover"]
    assert found.keys == (key(remake),)


def test_remixes_and_collaborations_between_their_artists(db: Session, poles: dict[str, Any]) -> None:
    iron, volt = poles["iron"], poles["volt"]
    together = h.song(db, "Together", artist=iron, featured=[volt])
    remix = h.song(db, "Song (Volt remix)", artist=iron, versions=["remix"])
    db.add(
        RecordingArtistCredit(
            track_id=remix.id, artist_id=volt.id, name="Volt", role="remixer", origin="title"
        )
    )
    db.commit()
    found = {b.kind: b for b in bridging.bridges(db, _poles(poles))}
    assert found["collaboration"].keys == (key(together),) and found["remix"].keys == (key(remix),)
    assert found["remix"].ref_id == volt.id and found["remix"].evidence["artists"] == [
        str(iron.id),
        str(volt.id),
    ]
    assert (found["remix"].side_a, found["remix"].side_b) == ((_id("ana"),), (_id("ben"),))


def test_the_same_sound_in_another_genre(db: Session, poles: dict[str, Any]) -> None:
    near = [h.song(db, f"Near {i}", artist="Iron", genres=[poles["metal"]], bpm=128, energy=0.8, moods=["energetic"])
            for i in range(2)]  # fmt: skip
    far = h.song(db, "Far", artist="Iron", genres=[poles["metal"]], bpm=70, energy=0.2, moods=["energetic"])
    tastes = _poles(
        poles,
        ana={"tracks": dict.fromkeys((*near, far), 0.9)},
        ben={"sound": {"bpm": 126, "energy": 0.82}, "moods": {"energetic": 1}},
    )
    (found,) = [b for b in bridging.bridges(db, tastes) if b.kind == "sound"]
    assert set(found.keys) == {key(t) for t in near}
    assert found.side_a == (_id("ana"),) and found.side_b == (_id("ben"),)
    assert found.evidence["features"] == ["bpm", "energy"] and found.evidence["moods"] == ["energetic"]
    h.set_settings(db, advanced_analysis=False)
    assert [b for b in bridging.bridges(db, tastes) if b.kind == "sound"] == []


def test_people_with_the_same_taste_or_too_little_need_no_bridge(db: Session, poles: dict[str, Any]) -> None:
    h.song(db, "Machine", artist="Third", genres=[poles["metal"], poles["electronic"]])
    same = h.make_profile(genres={poles["metal"]: 1})
    assert bridging.bridges(db, _tastes(ana=same, ben=same)) == []
    few = h.make_profile(genres={poles["electronic"]: 1}, plays=10)
    assert bridging.bridges(db, _tastes(ana=same, ben=few)) == []


def test_bridges_in_the_answer_name_both_sides(
    db: Session, dispatched: Dispatched, poles: dict[str, Any]
) -> None:
    ana, ben, dan = h.make_user(db, "ana"), h.make_user(db, "ben"), h.make_user(db, "dan")
    ana.display_name, ben.display_name, dan.display_name = "Ana", "Ben", "Dan"
    hybrid = h.genre(db, "Industrial metal")
    third = h.song(db, "Machine", artist="Third", genres=[hybrid, poles["electronic"]], explicit=True)
    h.store_profile(db, ana, h.make_profile(genres={poles["metal"]: 1}))
    h.store_profile(db, ben, h.make_profile(genres={poles["electronic"]: 1}))
    blend = h.make_blend(db, ana, ben)
    (row,) = _look(db, blend, ana)["sections"]["bridges"]["items"]
    assert row["kind"] == "genre" and [t["track"]["title"] for t in row["tracks"]] == [third.title]
    assert {s["genre"]["name"]: _who(s) for s in row["sides"]} == {"Metal": ["You"], "Electronic": ["Ben"]}
    assert "Metal" in row["text"] and "Electronic" in row["text"]
    # nothing is said about what someone may not see
    ben.restrictions = {"hide_explicit": True}
    db.commit()
    section = _look(db, blend, ben)["sections"]["bridges"]
    assert section["items"] == [] and section["hidden"] == 1


# --- artists like others --------------------------------------------------------------------------------------------


def test_similar_artists_come_from_genres_moods_and_credits(db: Session) -> None:
    metal, jazz = h.genre(db, "Metal"), h.genre(db, "Jazz")
    doom = h.genre(db, "Doom thing", parent=metal)
    seed, near, far, friend = (h.make_artist(db, n) for n in ("Seed", "Near", "Far", "Friend"))
    for i in range(3):
        h.song(db, f"S{i}", artist=seed, genres=[doom], moods=["dark"])
        h.song(db, f"N{i}", artist=near, genres=[doom], moods=["dark"])
        h.song(db, f"F{i}", artist=far, genres=[jazz], moods=["happy"])
        h.song(db, f"V{i}", artist="Various Artists", genres=[doom])
    h.song(db, "Friends", artist=seed, featured=[friend], genres=[doom])
    listener = h.make_user(db, "listener")  # plays of both by the same person say nothing
    h.plays(db, listener, h.song(db, "F9", artist=far, genres=[jazz]), 50)
    found = bridging.similar_artists(db, [seed.id])
    assert set(found) == {near.id, friend.id} and all(0 < v <= 1 for v in found.values())
    assert found[near.id] > 0.8
    assert list(bridging.similar_artists(db, [seed.id], limit=1)) == list(found)[:1]
    assert bridging.similar_artists(db, []) == {} and bridging.similar_artists(db, [uuid.uuid4()]) == {}


# --- versions -------------------------------------------------------------------------------------------------------


@pytest.fixture
def song(db: Session) -> tuple[Any, Track, Track, Track]:
    original = h.song(db, "Song", artist="Ada")
    live = h.song(db, "Song (live)", artist="Ada", versions=["live"])
    sped = h.song(db, "Song (nightcore)", artist="Editor", versions=["nightcore"])
    work = h.work(db, "Song", original, live)
    db.add(RecordingRelationship(track_id=sped.id, kind="derived_from", related_track_id=original.id,
                                 status="confirmed", origin="user", confidence=1.0))  # fmt: skip
    db.commit()
    return work, original, live, sped


def test_the_group_gets_the_version_it_prefers(db: Session, song: tuple[Any, Track, Track, Track]) -> None:
    work, original, live, sped = song
    prefers = {"mode": "prefer_types", "preferred_types": ["live"]}
    tastes = _tastes(
        ana=h.make_profile(**prefers), ben=h.make_profile(), cleo=h.make_profile(mode="prefer_original")
    )
    tied = analysis.group_version(db, tastes, work.id)
    assert tied is not None and tied.track_id == original.id and set(tied.ranks) == set(tastes)
    tastes[_id("ana")].weight = 3
    heavy = analysis.group_version(db, tastes, work.id)
    assert (
        heavy is not None and heavy.track_id == live.id and heavy.ranks[_id("cleo")] > heavy.ranks[_id("ana")]
    )
    # an exclusion weighs heavily, and a recording made from the song counts as one of its versions
    tastes = _tastes(
        ana=h.make_profile(excluded_types=["live"], dislikes=[original]), ben=h.make_profile(tracks={live: 1})
    )
    found = analysis.group_version(db, tastes, work.id)
    assert found is not None and found.track_id == sped.id


def test_where_preferences_are_silent_the_version_most_play_wins(
    db: Session, song: tuple[Any, Track, Track, Track]
) -> None:
    work, original, live, _ = song
    tastes = _tastes(ana=h.make_profile(tracks={live: 0.8}), ben=h.make_profile(tracks={live: 0.3, original: 0.1}),
                     cleo=h.make_profile(tracks={original: 0.9}))  # fmt: skip
    found = analysis.group_version(db, tastes, work.id)
    assert found is not None and found.track_id == live.id and found.other is None
    both = analysis.group_version(db, tastes, work.id, allow_two=True)
    assert both is not None and (both.track_id, both.other) == (live.id, original.id)
    same = _tastes(ana=h.make_profile(tracks={live: 0.8}), ben=h.make_profile(tracks={live: 0.8}))
    alone = analysis.group_version(db, same, work.id, allow_two=True)
    assert alone is not None and alone.other is None


def test_clean_and_explicit_recordings(db: Session) -> None:
    dirty, clean = h.song(db, "Word", explicit=True), h.song(db, "Word (clean)", versions=["clean"])
    work = h.work(db, "Word", dirty, clean)
    found = analysis.group_version(
        db, _tastes(ana=h.make_profile(explicit="clean"), ben=h.make_profile()), work.id
    )
    assert found is not None and found.track_id == clean.id
    found = analysis.group_version(db, _tastes(ana=h.make_profile(explicit="explicit")), work.id)
    assert found is not None and found.track_id == dirty.id


def test_no_version_fits_or_none_is_there(db: Session, song: tuple[Any, Track, Track, Track]) -> None:
    work, original, live, sped = song
    nobody = _tastes(ana=h.make_profile(dislikes=[original, live, sped]))
    assert analysis.group_version(db, nobody, work.id) is None
    for track in (original, live, sped):
        track.available = False
    db.commit()
    assert analysis.group_version(db, _tastes(ana=h.make_profile()), work.id) is None
    assert analysis.group_version(db, _tastes(ana=h.make_profile()), uuid.uuid4()) is None


def test_the_gate_decides_what_is_read(
    db: Session, trio: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []
    real = gate.for_blend

    def spy(*args: Any, purpose: str, **kwargs: Any) -> Any:
        asked.append(purpose)
        return real(*args, purpose=purpose, **kwargs)

    monkeypatch.setattr(analysis, "for_blend", spy)
    _look(db, trio["blend"], trio["ana"])
    assert asked == ["analysis"]
    assert db.query(Playlist).count() == 0
