"""Sonara Blend (Phase 42): the consent gate. Nothing about a person reaches a Blend beyond their own switches, whatever
is stored and whoever asks (decisions §6.4, §8.3)."""

from __future__ import annotations

import itertools
from datetime import date, timedelta
from typing import Any

import pytest
from sqlalchemy.orm import Session

from sonara.models import Blend, BlendTasteProfile, User
from sonara.services.blend import config, registry, taste
from sonara.services.blend.taste import gate
from sonara.services.blend.taste.document import (
    DIMENSIONS,
    WINDOWS,
    GuestArtist,
    GuestInput,
    Habits,
    TasteProfile,
    TrackAffinity,
)
from tests import blend_helpers as h

TODAY = date(2027, 6, 1)


@pytest.fixture(autouse=True)
def _foundation_only(monkeypatch: pytest.MonkeyPatch) -> None:
    h.foundation_only(monkeypatch)


def _full(db: Session) -> TasteProfile:
    """A profile with something in every part."""
    track, other = h.song(db, "One", artist="Ada"), h.song(db, "Two", artist="Bo")
    old = h.song(db, "Old", artist="Cy")
    album, artist = h.make_album(db, "Record", "Ada"), h.make_artist(db, "Ada")
    rock = h.genre(db, "Rock")
    profile = h.make_profile(
        tracks={track: 0.9, other: 0.5}, artists={artist: 2, "someone": 1}, albums={album: 1}, genres={rock: 1},
        subgenres={"indie": 1}, decades={"1990": 1}, languages={"en": 1}, moods={"calm": 1}, keys={"8A": 1},
        version_types={"live": 1}, sound={"bpm": 120.0}, plays=400, likes=[track, album, artist, rock],
        dislikes=[other, album, artist, rock], discovered=[other], forgotten=[old], explicit="clean",
        habits=Habits(0.9, 0.1, 0.5, 0.2, 0.4, 14.0), today=TODAY,
        warnings=["time_machine_off", "private_plays_unknown"],
    )  # fmt: skip
    profile.affinities[0].liked = True
    profile.affinities.append(TrackAffinity(key=f"t:{old.id}", earlier=0.9, plays=80, first_on=date(2022, 1, 1),
                                            last_on=date(2024, 1, 1)))  # fmt: skip
    return profile


@pytest.fixture
def duo(db: Session) -> tuple[Blend, User, User]:
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    blend = h.make_blend(db, ana, ben)
    h.store_profile(db, ana, _full(db))
    h.store_profile(db, ben, h.make_profile(today=TODAY))
    return blend, ana, ben


def _of(db: Session, blend: Blend, user: User, purpose: str = "generation") -> Any:
    return taste.for_blend(db, blend, purpose=purpose, today=TODAY).get(h.member(db, blend, user).id)


# What must be gone when a switch is off: checked on the whole profile, so nothing can slip in under another name.
def _nothing_of(profile: TasteProfile, switch: str) -> None:
    windows = [*profile.windows.values(), profile.chosen]
    for dimension, owner in DIMENSIONS.items():
        if owner == switch:
            assert not any(w.of(dimension) or dimension in w.known for w in windows), dimension
    if switch == "artists":
        assert not profile.likes.artists and not profile.dislikes.artists
    if switch == "tracks":
        assert not profile.affinities and not profile.discovered and not profile.forgotten
        assert (
            not profile.likes.tracks
            + profile.likes.albums
            + profile.dislikes.tracks
            + profile.dislikes.albums
        )
    if switch == "genres":
        assert not any(w.sound or w.sound_known for w in windows)
        assert not profile.likes.genres and not profile.dislikes.genres
    if switch == "history":
        assert all(w.empty and not w.plays and not w.listened_ms for w in profile.windows.values())
        assert all(a.played == 0 and not a.plays and not a.plays_year and a.first_on is None and a.last_on is None
                   and a.completion is None for a in profile.affinities)  # fmt: skip
        assert profile.habits == Habits() and not profile.discovered and not profile.forgotten
        assert not profile.basis.plays and not profile.basis.plays_year and profile.basis.last_on is None
        assert profile.basis.source == "chosen" and not profile.basis.imported and not profile.basis.warnings
    if switch in ("history", "historical"):
        year = TODAY - timedelta(days=365)
        assert (
            profile.window("earlier").empty and not profile.window("earlier").plays and not profile.forgotten
        )
        assert all(a.earlier == 0 for a in profile.affinities)
        assert all(d is None or d >= year for a in profile.affinities for d in (a.first_on, a.last_on))
        assert profile.basis.first_on is None or profile.basis.first_on >= year
        assert profile.basis.plays == profile.basis.plays_year
    if switch == "statistics":
        assert all(w.plays is None and w.listened_ms is None and w.recordings is None for w in windows)
        assert all(a.plays is None and a.plays_year is None for a in profile.affinities)
        assert all(f.plays is None for f in profile.forgotten) and profile.habits.plays_per_day is None
        assert (profile.basis.plays, profile.basis.plays_year, profile.basis.likes) == (None, None, None)
    if switch == "explicit_preference":
        assert profile.versions.explicit is None


def test_with_everything_on_the_profile_is_whole(db: Session, duo: Any) -> None:
    blend, ana, ben = duo
    seen = _of(db, blend, ana)
    assert seen.profile.to_json() == _stored(db, ana) and seen.named and seen.user_id == ana.id
    assert seen.confidence == seen.profile.confidence > 0.8 and not seen.missing and not seen.stale
    assert seen.sharing == {s for s, on in registry.SWITCH_DEFAULTS.items() if on}
    assert list(taste.for_blend(db, blend, purpose="generation")) == [
        h.member(db, blend, ana).id, h.member(db, blend, ben).id]  # fmt: skip


def _stored(db: Session, user: User) -> dict[str, Any]:
    row = db.query(BlendTasteProfile).filter_by(user_id=user.id).one()
    return row.data


@pytest.mark.parametrize("switch", registry.SWITCHES)
def test_each_switch_alone(db: Session, duo: Any, switch: str) -> None:
    blend, ana, _ = duo
    before = _stored(db, ana)
    h.share(db, blend, ana, **{switch: False})
    seen = _of(db, blend, ana)
    assert seen is not None and switch not in seen.sharing
    _nothing_of(seen.profile, switch)
    if switch in ("artists", "tracks", "genres"):  # the others stay
        for other in {"artists", "tracks", "genres"} - {switch}:
            dimension = next(d for d, owner in DIMENSIONS.items() if owner == other)
            assert seen.profile.window("now").of(dimension)
    if switch == "history":  # what was said stays
        assert seen.profile.likes.count == 4 and seen.profile.chosen.of("artists") and seen.confidence > 0
        assert [a.liked for a in seen.profile.affinities] == [True]  # the others were only played
        assert seen.profile.versions.mode == "include_all" and "time_machine_off" not in seen.warnings
    if switch == "historical":
        assert seen.profile.window("year").of("artists") and len(seen.profile.affinities) == 2
        assert seen.profile.discovered
    if switch == "statistics":
        assert seen.confidence in {i / 10 for i in range(11)}  # doesn't tell the number of plays
        assert seen.profile.habits.skips is not None and seen.profile.affinities[0].score > 0.5
    assert seen.named is (switch != "attribution")
    for purpose, needs in registry.PURPOSES.items():
        assert (_of(db, blend, ana, purpose) is None) is (switch in needs or purpose == "module"), purpose
    assert _stored(db, ana) == before  # nothing is changed in the table


def test_every_combination_of_switches(db: Session) -> None:
    """The rules hold together: whatever else is on or off, each switch that is off leaves nothing of its part."""
    profile = _full(db)
    names = ("artists", "tracks", "genres", "history", "historical", "statistics", "explicit_preference")
    for values in itertools.product((True, False), repeat=len(names)):
        switches = dict(zip(names, values, strict=True))
        sharing = config.Sharing(**{**config.Sharing().model_dump(), **switches})
        seen = gate.filtered(profile, sharing, today=TODAY)
        for name, on in switches.items():
            if not on and not (name == "historical" and not switches["statistics"]):
                _nothing_of(seen, name)
        if not any((switches["artists"], switches["tracks"], switches["genres"])):
            assert seen.empty and seen.likes.count == seen.dislikes.count == 0
        scores = [a.score for a in seen.affinities]
        assert scores == sorted(scores, reverse=True)
        assert set(seen.windows) == set(WINDOWS)
    assert profile.to_json() == _full_again(profile)  # the stored one is never touched


def _full_again(profile: TasteProfile) -> dict[str, Any]:
    return TasteProfile.from_json(profile.to_json()).to_json()


def test_sharing_nothing_means_not_being_there(db: Session, duo: Any) -> None:
    blend, ana, ben = duo
    h.share(db, blend, ana, artists=False, tracks=False, genres=False)
    for purpose in registry.PURPOSES:
        assert _of(db, blend, ana, purpose) is None
    assert _of(db, blend, ben) is not None
    assert taste.variants_in_use(db, [ana.id, ben.id]) == {ana.id: set(), ben.id: {(None, False)}}


def test_damaged_switches_are_off(db: Session, duo: Any) -> None:
    blend, ana, _ = duo
    row = h.member(db, blend, ana)
    row.sharing = {"artists": "yes", "tracks": 1, "genres": None, "history": True}
    db.commit()
    assert _of(db, blend, ana) is None  # only a stored true counts


def test_anonymous_people_are_not_named(db: Session, duo: Any) -> None:
    blend, ana, _ = duo
    h.share(db, blend, ana, anonymous=True)
    seen = _of(db, blend, ana)
    assert seen.anonymous and not seen.named and seen.profile.affinities  # their taste still counts


def test_modules_get_neither_account_nor_name(db: Session, duo: Any) -> None:
    blend, ana, ben = duo
    h.share(db, blend, ana, modules=True)
    found = taste.for_blend(db, blend, purpose="module", today=TODAY)
    (seen,) = found.values()
    assert seen.user_id is None and not seen.named and seen.role == "participant"
    assert h.member(db, blend, ben).id not in found


def test_history_from_never_falls_back_to_everything(db: Session, duo: Any) -> None:
    blend, ana, _ = duo
    row = h.member(db, blend, ana)
    row.history_from = date(2027, 5, 1)
    db.commit()
    seen = _of(db, blend, ana)
    assert (
        seen.missing and seen.profile.empty and seen.confidence == 0 and seen.warnings == ("stale_profile",)
    )
    assert taste.variants_in_use(db, [ana.id]) == {ana.id: {(date(2027, 5, 1), False)}}
    h.store_profile(
        db, ana, h.make_profile(artists={"new": 1}, plays=10, today=TODAY), since=date(2027, 5, 1)
    )
    seen = _of(db, blend, ana)
    assert not seen.missing and set(seen.profile.window("now").of("artists")) == {"new"}
    assert seen.warnings == ("limited_history",)
    # with history off nothing of any variant's plays is read, and the plain one has everything that was said
    h.share(db, blend, ana, history=False)
    assert _of(db, blend, ana).profile.likes.count == 4
    assert taste.variants_in_use(db, [ana.id]) == {ana.id: {(None, False)}}


def test_private_sessions_choose_the_variant(db: Session, duo: Any) -> None:
    blend, ana, _ = duo
    private = h.make_profile(artists={"guilty pleasure": 1}, today=TODAY)
    h.store_profile(db, ana, private, with_private=True)
    assert "guilty pleasure" not in _of(db, blend, ana).profile.window("now").of("artists")
    h.share(db, blend, ana, private_sessions=True)
    assert "guilty pleasure" in _of(db, blend, ana).profile.window("now").of("artists")
    assert taste.variants_in_use(db, [ana.id]) == {ana.id: {(None, True)}}


def test_a_profile_that_holds_more_than_its_row_says_is_not_used(db: Session, duo: Any) -> None:
    blend, ana, _ = duo
    row = db.query(BlendTasteProfile).filter_by(user_id=ana.id).one()
    row.data = {**row.data, "with_private": True}
    db.commit()
    assert _of(db, blend, ana).missing
    row.data = {**row.data, "with_private": False, "version": 0}
    db.commit()
    assert _of(db, blend, ana).missing  # another shape: built again


def test_stale_and_thin_profiles_say_so(db: Session, duo: Any) -> None:
    blend, ana, ben = duo
    h.store_profile(db, ana, TasteProfile.from_json(_stored(db, ana)), stale=True)
    seen = _of(db, blend, ana)
    assert seen.stale and not seen.missing and seen.warnings[0] == "stale_profile" and seen.profile.affinities
    h.store_profile(db, ben, h.make_profile(plays=0, today=TODAY))
    assert _of(db, blend, ben).warnings == ("no_history",)


def test_who_is_not_in_the_answer(db: Session, duo: Any) -> None:
    blend, ana, ben = duo
    cleo, dee, eve = h.make_user(db, "cleo"), h.make_user(db, "dee"), h.make_user(db, "eve")
    for person in (cleo, dee, eve):
        h.store_profile(db, person, h.make_profile(today=TODAY))
    viewer = h.join(db, blend, cleo, role="viewer")
    h.join(db, blend, dee)
    left = h.join(db, blend, eve)
    h.leave(db, blend, eve)
    h.deactivate(db, dee)
    found = taste.for_blend(db, blend, purpose="generation", today=TODAY)
    assert {t.user_id for t in found.values()} == {ana.id, ben.id}
    assert viewer.id not in found and left.id not in found
    assert [m.user_id for m in taste.allowing(db, blend, "history", "statistics")] == [ana.id, ben.id]
    h.share(db, blend, ben, statistics=False)
    assert [m.user_id for m in taste.allowing(db, blend, "history", "statistics")] == [ana.id]
    # someone who never confirmed what they share
    h.member(db, blend, ben).consented_at = None
    db.commit()
    assert set(taste.for_blend(db, blend, purpose="generation")) == {h.member(db, blend, ana).id}
    h.deactivate(db, ana)
    assert taste.for_blend(db, blend, purpose="generation") == {}


def test_guests_go_through_the_same_gate(db: Session, duo: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    blend, _, _ = duo
    h.guest_taste(monkeypatch)
    ada = h.make_artist(db, "Ada")
    guest = h.guest(db, blend, "Gwen", taste=GuestInput(artists=[GuestArtist(name="Ada", id=ada.id)]),
                    sharing={"genres": False})  # fmt: skip
    seen = taste.for_blend(db, blend, purpose="generation", today=TODAY)[guest.id]
    assert seen.kind == "guest" and seen.user_id is None and seen.profile.basis.source == "chosen"
    assert seen.profile.chosen.of("artists") == {str(ada.id): 1.0} and "genres" not in seen.sharing
    gone = h.guest(db, blend, "Gil", expires_in=timedelta(seconds=-1))
    assert gone.id not in taste.for_blend(db, blend, purpose="generation", today=TODAY)


def test_variants_in_use_of_several_blends(db: Session, duo: Any) -> None:
    _, ana, ben = duo
    second = h.make_blend(db, ben, ana, name="Second", sharing={"private_sessions": True})
    third = h.make_blend(db, ben, ana, name="Third")
    h.member(db, third, ana).history_from = date(2027, 1, 1)
    db.commit()
    used = taste.variants_in_use(db, [ana.id])[ana.id]
    assert used == {(None, False), (None, True), (date(2027, 1, 1), False)}
    second.status = "archived"  # an archived Blend reads nothing
    db.commit()
    assert taste.variants_in_use(db, [ana.id])[ana.id] == {(None, False), (date(2027, 1, 1), False)}


def test_unknown_names_are_refused(db: Session, duo: Any) -> None:
    blend, _, _ = duo
    with pytest.raises(ValueError, match="purpose"):
        taste.for_blend(db, blend, purpose="curiosity")
    with pytest.raises(ValueError, match="switches"):
        taste.allowing(db, blend, "histroy")


def test_the_gate_reads_at_the_moment_it_is_asked(db: Session, duo: Any) -> None:
    """A switch turned off works for the very next read, in a session that had everything loaded."""
    blend, ana, _ = duo
    assert _of(db, blend, ana).profile.affinities
    with db.no_autoflush:
        h.share(db, blend, ana, tracks=False)
    assert not _of(db, blend, ana).profile.affinities
