"""How much of the library is used (``services/insights/library/utilization.py``), worked out by hand: for one person, and as
numbers without names for the whole server."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import insert, literal, select, text
from sqlalchemy.orm import Session

from sonara.models import RecommendationHide, Track, User, UserTrackStatistics
from sonara.services import imported_history
from sonara.services.insights import scope
from sonara.services.insights.library import utilization
from sonara.services.insights.library.checks import Reader
from tests import insights_helpers as h
from tests import insights_library_helpers as lib
from tests.blend_helpers import private_session
from tests.insights_helpers import NOW, Listen

pytestmark = pytest.mark.integration

LONG_HERE = datetime(2025, 1, 1, tzinfo=UTC)
LATELY, LONG_AGO = NOW - timedelta(days=3), NOW - timedelta(days=500)
HOUR = timedelta(hours=1)


@pytest.fixture
def library(db: Session) -> h.Library:
    """Twelve tracks that have been here for long, except Gamma's three, which came a week before ``NOW``."""
    library = h.small_library(db)
    for title, track in library.tracks.items():
        track.added_at = NOW - timedelta(days=7) if title.startswith("Gamma") else LONG_HERE
    db.commit()
    return library


def _own(db: Session, user: User) -> dict[str, Any]:
    with scope.as_person(db, user):
        return utilization.own(Reader(db, user, now=NOW))


def _everybody(db: Session) -> dict[str, Any]:
    """Before rounding, to check what is counted."""
    return utilization._exactly(Reader(db, now=NOW))


def _suggested(found: dict[str, Any]) -> dict[str, int]:
    return {s["key"]: s["tracks"] for s in found["suggestions"]}


# --- one person -------------------------------------------------------------------------------------------------------


def test_what_one_person_uses(db: Session, library: h.Library) -> None:
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    lib.played(db, ana, {
        "a1": (library["Alpha 1"], 12, LATELY), "a2": (library["Alpha 2"], 1, LONG_AGO),
        "a3": (library["Alpha 3"], 3, None),  # an import only knew the number
        "d1": (library["Delta 1"], 2, LATELY),
    })  # fmt: skip
    lib.played(db, ben, {"b1": (library["Beta 1"], 50, LATELY)})
    big = lib.set_file(db, library["Beta 1"], size_bytes=80 * 1024**2)  # never played by Ana
    lib.set_file(db, library["Alpha 1"], size_bytes=60 * 1024**2)  # large, and played often
    lib.set_file(db, library["Gamma 1"], size_bytes=70 * 1024**2)  # large, but new
    found = _own(db, ana)
    assert found["tracks"] == {
        "total": 12, "played": 4, "never_played": 8, "played_lately": 2, "not_played_lately": 1, "frequently_played": 1,
        "rarely_played": 2, "new": 3, "new_never_played": 3,
    }  # fmt: skip
    assert found["duration_ms"] == {"total": 2_640_000, "played": 200_000 + 220_000 + 240_000 + 200_000}
    assert found["albums"] == {"total": 4, "opened": 2, "in_full": 1}
    assert found["artists"] == {"total": 4, "heard": 2}
    assert found["large_files"] == {"total": 3, "rarely_played": 1, "bytes": big.size_bytes}
    nobody = _own(db, h.make_user(db, "new"))
    assert nobody["tracks"]["played"] == 0 and nobody["tracks"]["never_played"] == 12
    assert nobody["downloads"]["median_wait_s"] is None and nobody["albums"]["opened"] == 0


def test_tracks_that_are_gone_dont_count(db: Session, library: h.Library) -> None:
    ana = h.make_user(db, "ana")
    lib.played(db, ana, {"a1": (library["Alpha 1"], 5, LATELY)})
    library["Alpha 1"].available = False
    db.commit()
    found = _own(db, ana)
    assert found["tracks"]["total"] == 11 and found["tracks"]["played"] == 0
    assert found["albums"]["opened"] == 0


def test_how_soon_downloads_are_played(db: Session, library: h.Library) -> None:
    """Alpha 1: played after 2 hours. Alpha 2: after 3 days. Alpha 3: never. Beta 1: an import says before it was here.
    Delta 1: came yesterday, not played. Delta 2: Ben's."""
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    source = h.make_source(db, ana)
    came = NOW - timedelta(days=100)
    for title in ("Alpha 1", "Alpha 2", "Alpha 3", "Beta 1"):
        lib.downloaded(db, ana, library[title], came)
    lib.downloaded(db, ana, library["Alpha 1"], came + timedelta(days=50))  # again: the first one counts
    lib.downloaded(db, ana, library["Delta 1"], NOW - timedelta(hours=12))
    lib.downloaded(db, ana, library["Delta 3"], came, state="failed")
    lib.downloaded(db, ben, library["Delta 2"], came)
    h.listen(
        db, ana,
        Listen(library["Alpha 1"], came - HOUR),  # before it came: from another file, or somebody's copy
        Listen(library["Alpha 1"], came + HOUR, 2_000),  # skipped at once: not a play
        Listen(library["Alpha 1"], came + 2 * HOUR), Listen(library["Alpha 2"], came + timedelta(days=3)),
        Listen(library["Beta 1"], came + HOUR, None, source=source),
    )  # fmt: skip
    h.listen(db, ben, Listen(library["Alpha 3"], came + HOUR))
    lib.played(db, ana, {"a1": (library["Alpha 1"], 2, LATELY), "a2": (library["Alpha 2"], 1, LATELY),
                         "b1": (library["Beta 1"], 1, LATELY)})  # fmt: skip
    found = _own(db, ana)["downloads"]
    assert found["total"] == 5 and found["played"] == 3
    assert found["within"] == [
        {"days": 1, "of": 4, "played": 1}, {"days": 7, "of": 4, "played": 2}, {"days": 30, "of": 4, "played": 2},
    ]  # fmt: skip
    assert found["median_wait_s"] == (2 * 3600 + 3 * 86_400) / 2


def test_suggestions_leave_out_what_somebody_doesnt_want(db: Session, library: h.Library) -> None:
    ana = h.make_user(db, "ana")
    lib.played(db, ana, {"a1": (library["Alpha 1"], 2, LATELY)})
    before = _suggested(_own(db, ana))
    assert before and all(before.values())
    everything = {k: lib.found(db, k, ana, now=NOW) for k in before}
    hidden = library["Beta 1"]  # and everything with Alpha, also where they are featured
    assert any(hidden.title in titles for titles in everything.values())
    db.add_all([
        RecommendationHide(user_id=ana.id, entity_type="track", entity_id=hidden.id),
        RecommendationHide(user_id=ana.id, entity_type="artist", entity_id=library.artists["Alpha"]),
    ])  # fmt: skip
    db.commit()
    after = _suggested(_own(db, ana))
    for key, titles in everything.items():
        left = {t for t in titles if t != hidden.title and not t.startswith(("Alpha", "Delta"))}
        assert after.get(key, 0) == len(left), key


def test_somebody_with_restrictions_is_counted_within_them(db: Session, library: h.Library) -> None:
    kid = h.make_user(db, "kid", role="restricted", hide_explicit=True)
    lib.played(db, kid, {"a1": (library["Alpha 1"], 2, LATELY), "d3": (library["Delta 3"], 2, LATELY)})
    found = _own(db, kid)
    assert found["tracks"]["total"] == 11 and found["tracks"]["played"] == 1
    assert found["artists"]["heard"] == 1


# --- anybody ----------------------------------------------------------------------------------------------------------


def _people(db: Session, library: h.Library, *names: str) -> list[User]:
    """Each played Alpha 1 and one track of their own."""
    people = []
    for name, title in zip(names, ("Beta 1", "Delta 1", "Delta 2", "Beta 2"), strict=False):
        user = h.make_user(db, name)
        lib.played(db, user, {"all": (library["Alpha 1"], 4, LATELY), "own": (library[title], 1, LONG_AGO)})
        people.append(user)
    return people


def test_what_anybody_uses_takes_three_people(db: Session, library: h.Library) -> None:
    _people(db, library, "ana", "ben")
    h.make_user(db, "never-played")
    assert _everybody(db) == {"enough": False}  # nothing else, so nothing to guess from
    cleo = h.make_user(db, "cleo")
    lib.played(db, cleo, {"d2": (library["Delta 2"], 1, LATELY)})
    lib.downloaded(db, cleo, library["Delta 2"], NOW - timedelta(days=40))
    lib.downloaded(db, cleo, library["Beta 3"], NOW - timedelta(days=40))
    found = _everybody(db)
    assert found["enough"] and found["people"] == 3
    assert (
        found["tracks"]["played"] == 4 and found["tracks"]["never_played"] == 8
    )  # Alpha 1, Beta 1, Delta 1 and 2
    assert found["tracks"]["rarely_played"] == 3  # Alpha 1 has eight plays together
    assert found["artists"] == {"total": 4, "heard": 3}
    assert found["downloads"]["total"] == 2 and found["downloads"]["played"] == 1
    assert "suggestions" not in found and "forgotten_favorites" not in found
    text = str(found)
    assert "cleo" not in text and str(cleo.id) not in text and str(library["Delta 2"].id) not in text


@pytest.mark.parametrize("how", ["history", "insights", "inactive"])
def test_who_opted_out_isnt_counted(db: Session, library: h.Library, how: str) -> None:
    *_, dan = _people(db, library, "ana", "ben", "cleo", "dan")  # Dan alone played Beta 2
    assert _everybody(db)["tracks"]["played"] == 5
    if how == "history":
        dan.history_enabled = False
    elif how == "inactive":
        dan.is_active = False
    else:
        h.set_preferences(db, dan, enabled=False)
    db.commit()
    found = _everybody(db)
    assert found["people"] == 3 and found["tracks"]["played"] == 4


def test_private_sessions_stay_out(db: Session, library: h.Library) -> None:
    """Dan's play of Beta 2 was in a private session, the one of Gamma 1 not."""
    *_, dan = _people(db, library, "ana", "ben", "cleo", "dan")
    private_session(db, dan, LONG_AGO - HOUR, LONG_AGO + HOUR)
    h.listen(db, dan, Listen(library["Beta 2"], LONG_AGO))
    found = _everybody(
        db
    )  # nothing of Dan's is left that may be counted, so Dan isn't one of the people either
    assert found["people"] == 3 and found["tracks"]["played"] == 4
    h.listen(db, dan, Listen(library["Gamma 1"], LATELY))
    found = _everybody(db)
    assert found["people"] == 4 and found["tracks"]["played"] == 5


def test_the_numbers_of_anybody_are_rounded(
    db: Session, library: h.Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whoever writes them down before and after Dan opts out can't tell from them how much only Dan plays."""
    *_, dan = _people(db, library, "ana", "ben", "cleo", "dan")
    reader = Reader(db, now=NOW)
    kept = utilization.everybody(reader)
    assert kept["people"] == 4 and kept["tracks"]["total"] == 12
    assert (
        kept["tracks"]["played"] is None and kept["downloads"] is None
    )  # 12 tracks: too few for a rounded number
    monkeypatch.setattr(utilization, "FEWEST", 10)
    before = utilization.everybody(reader)
    h.set_preferences(db, dan, enabled=False)
    db.commit()
    after = utilization.everybody(reader)
    assert _everybody(db)["tracks"]["played"] == 4  # one less than with Dan
    assert before["tracks"] == after["tracks"] and before["tracks"]["played"] == 5
    assert before["tracks"]["never_played"] == 7


@pytest.mark.parametrize(
    ("value", "of", "shown"),
    [(0, 1000, 0), (24, 1000, 0), (26, 1000, 50), (512, 1000, 500), (1000, 1000, 1000), (19, 24, 20), (24, 24, 24),
     (3, 19, None), (0, 0, None)],
)  # fmt: skip
def test_about(value: int, of: int, shown: int | None) -> None:
    assert utilization.about(value, of) == shown


def test_two_people_and_one_who_only_played_in_private_are_two(db: Session, library: h.Library) -> None:
    _, _, cleo = _people(db, library, "ana", "ben", "cleo")
    assert _everybody(db)["enough"]
    private_session(db, cleo, LONG_AGO - HOUR, LONG_AGO + HOUR)
    h.listen(db, cleo, Listen(library["Delta 2"], LONG_AGO))
    assert _everybody(db) == {"enough": False}


def test_a_play_that_went_on_elsewhere_is_one_play(db: Session, library: h.Library) -> None:
    """Dan began Beta 2 on one device and finished it on another, twice: two plays, not four."""
    *_, dan = _people(db, library, "ana", "ben", "cleo", "dan")
    private_session(db, dan, LONG_AGO - HOUR, LONG_AGO)  # so Dan is counted from single plays
    for n in (1, 2):
        begun = LATELY + n * HOUR
        h.listen(db, dan, Listen(library["Beta 2"], begun, 60_000, more={"continued_by": f"rest-{n}"}),
                 Listen(library["Beta 2"], begun + HOUR / 60, 100_000, more={"client_event_id": f"rest-{n}"}))  # fmt: skip
    reader = Reader(db, now=NOW)
    plays = utilization._Anybody(db).plays
    counted = select(plays.c.plays).where(plays.c.track_id == library["Beta 2"].id)
    assert reader.db.scalar(counted) == 2


def test_imports_somebody_left_out_stay_out(db: Session, library: h.Library) -> None:
    *_, dan = _people(db, library, "ana", "ben", "cleo", "dan")
    source = h.make_source(db, dan)
    h.listen(db, dan, Listen(library["Beta 2"], LONG_AGO, None, source=source),
             Listen(library["Gamma 2"], LATELY))  # fmt: skip
    imported_history.save(db, dan, {"statistics": False})
    db.commit()
    played = _everybody(db)["tracks"]["played"]
    assert played == 5  # Gamma 2 in place of Beta 2


def test_many_tracks(db: Session) -> None:
    """The database makes the sums: the number of questions doesn't grow with the library."""
    ana = h.make_user(db, "ana")
    lib.many_tracks(db, 5_000)
    db.execute(
        insert(UserTrackStatistics).from_select(
            ["user_id", "track_id", "play_count", "last_played_at"],
            select(literal(ana.id), Track.id, Track.track_number, literal(LATELY)).where(
                Track.track_number <= 5
            ),
        )
    )
    # as autovacuum does soon after: planned without it, one of the questions takes minutes at times
    db.execute(text("ANALYZE tracks, track_artists, user_track_statistics"))
    db.commit()
    with lib.questions(db) as asked:
        found = _own(db, ana)
    assert found["tracks"]["total"] == 5_000 and found["tracks"]["played"] == 2_500
    assert found["albums"] == {"total": 500, "opened": 500, "in_full": 0}
    assert len(asked) < 40, len(asked)
