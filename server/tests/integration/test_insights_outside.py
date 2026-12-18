"""What other people see of somebody's listening (``services/insights/outside.py`` and what is made of it): as if the hidden
plays had never been. A twin who never played them is the yardstick."""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.orm import Session

from sonara.models import Track
from sonara.services import statistics
from sonara.services.insights import outside, scope
from tests.insights_helpers import forget_rollups, make_user, private_session, rebuild_now
from tests.insights_sharing_helpers import NOW, World, at, hide, world

pytestmark = pytest.mark.integration

TZ = ZoneInfo("UTC")


def title(db: Session, track_id: uuid.UUID) -> str:
    track = db.get(Track, track_id)
    assert track is not None
    return track.title


def seen(db: Session, user: Any, first: date = date(2025, 12, 1), last: date = date(2026, 3, 18), **how: Any
         ) -> dict[str, Any]:  # fmt: skip
    """Everything a page could be made of, through the door."""
    with scope.as_person(db, user):
        r = statistics.Reading(db, user, statistics.days_period("custom", first, last, TZ),
                               sc=outside.scope_for(db, user, now=NOW, ensure=False, **how))  # fmt: skip
        return {
            "totals": r.totals(),
            "days": {day.isoformat(): c.counts() for day, c in r.days.items()},
            "hours": {hour: (c.plays, c.listened_ms) for hour, c in r.hours.items()},
            "tracks": [(title(db, t.track_id), t.plays, t.listening_ms) for t in r.top_tracks()],
            "artists": [(a["artist"].name, a["plays"]) for a in r.top_artists()],
            "genres": [(g["genre"].name, g["plays"], g["share"]) for g in r.top_genres()["items"]],
            "new": sorted(str(a.id) for a in r.new_artists),
            "unmatched": (r.visible.unmatched_plays, r.visible.hidden),
        }  # fmt: skip


def test_hidden_is_like_never_played(db: Session) -> None:
    w = world(db)
    theirs, twins = seen(db, w.ana), seen(db, w.twin)
    assert theirs == twins
    assert theirs["totals"]["plays"] == 61 and theirs["totals"]["listening_ms"] == 61 * 180_000
    assert theirs["tracks"][0] == ("Alpha 1", 30, 5_400_000)
    assert theirs["unmatched"] == (0, 0)


def test_hidden_is_like_never_played_without_rollups(db: Session) -> None:
    w = world(db, rebuild=False)
    for user in (w.ana, w.twin):
        forget_rollups(db, user)
    theirs = seen(db, w.ana)
    assert theirs == seen(db, w.twin)
    assert theirs["totals"]["plays"] == 61


@pytest.mark.parametrize(("first", "last", "plays"), [
    (date(2026, 1, 1), date(2026, 1, 31), 27), (date(2026, 2, 10), date(2026, 2, 12), 3),
    (date(2026, 3, 18), date(2026, 3, 18), 0), (date(2026, 2, 1), date(2026, 2, 28), 23),
])  # fmt: skip
def test_in_every_part_of_the_time(db: Session, first: date, last: date, plays: int) -> None:
    w = world(db)
    theirs = seen(db, w.ana, first, last)
    assert theirs == seen(db, w.twin, first, last)
    assert theirs["totals"]["plays"] == plays


def test_private_plays_are_like_never_played(db: Session) -> None:
    """The one that is running too, and months the rollups have already counted."""
    w = world(db)
    before = seen(db, w.twin)
    private_session(db, w.twin, at(1, 5, 17), at(1, 7, 12))  # January 5 and 6 at 18:00
    after = seen(db, w.twin)
    assert after["totals"]["plays"] == before["totals"]["plays"] - 2
    assert "2026-01-05" not in after["days"] and "2026-01-07" in after["days"]


def test_a_session_ends_with_its_last_moment(db: Session) -> None:
    w = world(db)
    private_session(
        db, w.twin, at(1, 5, 18), at(1, 6, 18)
    )  # a play at its start is private, one at its end isn't
    assert sorted(seen(db, w.twin)["days"])[:2] == ["2026-01-06", "2026-01-07"]


def test_imported_history_only_when_asked_for(db: Session) -> None:
    w = world(db)
    assert "2026-01-02" not in seen(db, w.ana)["days"]
    assert seen(db, w.ana, include_imported=True)["totals"]["plays"] == 62


def test_explicit_is_the_readers_matter_inside_the_server(db: Session) -> None:
    w = world(db)
    assert seen(db, w.ana, explicit=False)["totals"]["plays"] == 65  # four plays of Delta 3


def test_restrictions_of_the_person_count(db: Session) -> None:
    w = world(db, hiding=False)
    everything = seen(db, w.ana, explicit=False)["totals"]["plays"]
    w.ana.restrictions = {"hide_explicit": True}
    db.commit()
    assert seen(db, w.ana, explicit=False)["totals"]["plays"] == everything - 4


def test_the_state_follows_every_change(db: Session) -> None:
    """Every change that changes what others see changes the name it is cached under."""
    w = world(db, hiding=False)
    names = [outside.state(db, w.ana)]

    def changed() -> bool:
        names.append(outside.state(db, w.ana))
        return names[-1] not in names[:-1]

    hide(db, w)
    assert changed()
    private_session(db, w.ana, at(1, 1), at(1, 2))
    assert changed()
    w.ana.restrictions = {"hide_explicit": True}
    db.commit()
    assert changed()
    rebuild_now(db, w.ana, now=NOW + timedelta(days=40))
    assert changed()
    assert outside.state(db, w.ana) == names[-1]
    assert outside.state(db, w.twin) not in names


def test_frozen_content_outlives_only_what_hides_less(db: Session) -> None:
    w = world(db)
    then = outside.hiding(db, w.ana)
    assert outside.still_fine(db, w.ana, then)
    profile_of(db, w).hidden_playlist_ids = []
    db.commit()
    assert outside.still_fine(db, w.ana, then)  # less hidden than then
    profile_of(db, w).hidden_artist_ids = [*profile_of(db, w).hidden_artist_ids, uuid.uuid4()]
    db.commit()
    assert not outside.still_fine(db, w.ana, then)
    assert not outside.still_fine(db, w.ana, None)


def profile_of(db: Session, w: World) -> Any:
    from sonara.services import now_playing

    return now_playing.profile(db, w.ana.id)


def test_a_hidden_artist_stays_hidden_when_merged(db: Session) -> None:
    from sonara.models import Artist
    from sonara.services.insights import merges
    from tests.insights_helpers import make_artist

    w = world(db)
    old = profile_of(db, w).hidden_artist_ids[0]
    new = make_artist(db, "Secret (band)")
    merges.merged(db, "artist", old, new.id)
    db.commit()
    assert profile_of(db, w).hidden_artist_ids == [new.id]
    assert db.get(Artist, old) is not None


def test_nobody_without_a_history(db: Session) -> None:
    quiet = make_user(db, "quiet")
    found = seen(db, quiet)
    assert found["totals"]["plays"] == 0 and found["tracks"] == [] and found["days"] == {}
