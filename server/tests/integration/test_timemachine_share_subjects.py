"""Sonara Time Machine (Phase 41) share subjects end to end: every subject (a soundtrack snapshot, On This Day, an
artist journey, a listening era, a comparison, a saved historical Rewind, a memory) names library tracks with
``track_id``, albums with ``album_id`` and artists with ``artist_id`` (or a nested object with an ``id``), so a
recipient whose restrictions hide a track, its album and its artist sees none of their names, through the real
preview, share and shared-with-me routes.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import Composition, RecordingRelationship, User
from sonara.services.timemachine import aggregates, compare, eras, history, memories, mixes, periods, rewind
from tests.helpers import ApiClient, complete_setup, login
from tests.timemachine_helpers import PASSWORD, Play, make_track, make_user, rebuild_now, seed_events

pytestmark = pytest.mark.integration

API = "/api/v1"
TM = f"{API}/timemachine"
HIDDEN_NAMES = ("Secret Song", "Hidden Artist", "Hidden Album")
SUBJECTS = ("mix_snapshot", "on_this_day", "artist_journey", "era", "comparison", "rewind", "memory")


def at(y: int, m: int, d: int, h: int = 12) -> datetime:
    return datetime(y, m, d, h, tzinfo=UTC)


@pytest.fixture
def library(client: TestClient, db: Session) -> dict[str, Any]:
    """The owner's history: an explicit track (hidden from the kid with its album and artist) and an open one,
    played in 2018 and 2019 and on today's date four years ago."""
    admin = complete_setup(client)
    owner = db.scalar(select(User).where(User.username == "admin"))
    assert owner is not None
    assert admin.put(f"{API}/me/preferences", json={"timezone": "UTC"}).status_code == 200
    secret = make_track(db, "Secret Song", artist="Hidden Artist", album="Hidden Album", explicit=True)
    open_song = make_track(db, "Open Song", artist="Open Artist", album="Open Album")
    today = datetime.now(UTC).date()
    then = today.replace(year=today.year - 4)
    plays = [Play(at(year, month, 3) + timedelta(minutes=5 * n), song)
             for year in (2018, 2019) for month in (3, 6, 9)
             for n, song in enumerate([secret] * (6 if year == 2019 else 2) + [open_song] * 3)]  # fmt: skip
    plays += [Play(at(then.year, then.month, then.day) + timedelta(minutes=5 * n), secret) for n in range(3)]
    seed_events(db, owner, plays)
    db.commit()
    rebuild_now(db, owner)
    make_user(db, "kid", tz="UTC", hide_explicit=True)
    kid = login(TestClient(client.app, base_url="http://testserver"), "kid", PASSWORD)
    return {"admin": admin, "owner": owner, "kid": kid, "secret": secret}


def subject_id(db: Session, owner: User, kind: str, secret: Any) -> str | None:
    """Make the owner's subject of ``kind`` with the real services; its id (None: today's On This Day)."""
    sc = history.scope(db, owner)
    year = periods.resolve(db, sc, "year:2019")
    made: Any
    if kind == "mix_snapshot":
        made = mixes.generate(db, owner, {"strategy": "most_played", "periods": ["year:2019"], "max_tracks": 10},
                              inline=True)  # fmt: skip
    elif kind == "on_this_day":
        made = None
    elif kind == "artist_journey":
        return str(secret.artist_links[0].artist_id)
    elif kind == "era":
        made = eras.create(
            db, owner, title="Loud year", start_day=date(2019, 1, 1), end_day=date(2019, 12, 31)
        )
    elif kind == "comparison":
        made = compare.compare(db, owner, [periods.resolve(db, sc, "year:2018"), year])
        db.commit()
        return str(made["id"])
    elif kind == "rewind":
        made = rewind.save(db, owner, year, "My 2019")
    else:
        made = memories.create(db, owner, {"title": "That night", "refs": [
            {"kind": "track", "id": str(secret.id)}, {"kind": "album", "id": str(secret.album_id)},
            {"kind": "artist", "id": str(secret.artist_links[0].artist_id)}]})  # fmt: skip
    db.commit()
    return str(made.id) if made is not None else None


@pytest.mark.parametrize("kind", SUBJECTS)
def test_a_shared_subject_hides_what_the_recipient_cant_access(
    kind: str, library: dict[str, Any], db: Session
) -> None:
    admin: ApiClient = library["admin"]
    kid: ApiClient = library["kid"]
    owner: User = library["owner"]
    target = subject_id(db, owner, kind, library["secret"])
    body = {"subject_kind": kind, "subject_id": target}
    shown = admin.post(f"{TM}/shares/preview", json=body)
    assert shown.status_code == 200, shown.text
    snapshot = json.dumps(shown.json()["snapshot"])
    assert any(name in snapshot for name in HIDDEN_NAMES), snapshot  # the subject shows the hidden music
    kid_id = db.scalar(select(User.id).where(User.username == "kid"))
    made = admin.post(f"{TM}/shares", json={**body, "recipients": [{"user_id": str(kid_id)}]})
    assert made.status_code == 201, made.text
    [share] = made.json()["items"]
    seen = kid.get(f"{TM}/shared-with-me/{share['id']}")
    assert seen.status_code == 200, seen.text
    view = seen.json()
    text = json.dumps(view["snapshot"])
    assert view["hidden"] >= 1 and not [name for name in HIDDEN_NAMES if name in text], text
    assert "Open Song" in text or "Open Artist" in text or kind in ("artist_journey", "memory", "on_this_day")
    assert uuid.UUID(share["id"])


def share_with_kid(admin: ApiClient, db: Session, kind: str, target: str, title: str | None = None) -> str:
    kid_id = db.scalar(select(User.id).where(User.username == "kid"))
    made = admin.post(f"{TM}/shares", json={"subject_kind": kind, "subject_id": target, "title": title,
                                            "recipients": [{"user_id": str(kid_id)}]})  # fmt: skip
    assert made.status_code == 201, made.text
    return str(made.json()["items"][0]["id"])


def test_titles_naming_a_hidden_artist_read_an_artist(library: dict[str, Any], db: Session) -> None:
    """An era Time Machine titled after its top artist, and a Rewind of that era: a recipient who can't see the
    artist reads "an artist's era" in the titles, the period's label and the list of shares, and never gets the
    names. Titles the person typed (the share's, the era's) are their own text and stay."""
    admin: ApiClient = library["admin"]
    kid: ApiClient = library["kid"]
    owner: User = library["owner"]
    era = eras.create(db, owner, title="Loud year", start_day=date(2019, 1, 1), end_day=date(2019, 6, 30))
    titled, _ = eras.split(
        db, owner, era.id, date(2019, 4, 1)
    )  # the parts get the titles Time Machine measures
    db.commit()
    assert titled.title == "Hidden Artist era", titled.title
    period = periods.resolve(db, history.scope(db, owner), f"era:{titled.id}")
    report = rewind.save(db, owner, period, f"Rewind: {titled.title}")
    db.commit()
    artist_id = str(library["secret"].artist_links[0].artist_id)
    for kind, target in (("era", str(titled.id)), ("rewind", str(report.id))):
        shown = admin.post(f"{TM}/shares/preview", json={"subject_kind": kind, "subject_id": target}).json()
        assert shown["snapshot"]["named_artists"] == [
            {"artist_id": artist_id, "name": "Hidden Artist", "title": "Hidden Artist era", "in_title": True}
        ], kind
        share_id = share_with_kid(admin, db, kind, target)
        view = kid.get(f"{TM}/shared-with-me/{share_id}").json()
        text = json.dumps(view)
        assert "Hidden Artist" not in text and "named_artists" not in text, text
        # the share's title: the era's, or the Rewind's (its period's label)
        assert view["title"] == "An artist's era", view
        if kind == "rewind":
            assert view["snapshot"]["name"] == "Rewind: an artist's era"
            assert view["snapshot"]["period"]["label"] == "An artist's era"
        [listed] = [s for s in kid.get(f"{TM}/shared-with-me").json()["items"] if s["id"] == share_id]
        assert listed["title"] == view["title"]
        # the owner's own list keeps the name
        mine = admin.get(f"{TM}/shares").json()["items"]
        assert any(s["id"] == share_id and "Hidden Artist" in s["title"] for s in mine)
    # a title the owner types for the share is theirs: kept, while the era's generated title is still unnamed
    share_id = share_with_kid(admin, db, "era", str(titled.id), title="Hidden Artist era, for you")
    view = kid.get(f"{TM}/shared-with-me/{share_id}").json()
    assert view["title"] == "Hidden Artist era, for you" and view["snapshot"]["title"] == "An artist's era"
    [listed] = [s for s in kid.get(f"{TM}/shared-with-me").json()["items"] if s["id"] == share_id]
    assert listed["title"] == "Hidden Artist era, for you"
    # an era the person named themselves keeps its name, even when it names the artist
    renamed = admin.patch(f"{TM}/eras/{titled.id}", json={"title": "Hidden Artist summer"})
    assert renamed.status_code == 200, renamed.text
    shown = admin.post(
        f"{TM}/shares/preview", json={"subject_kind": "era", "subject_id": str(titled.id)}
    ).json()
    assert "named_artists" not in shown["snapshot"]
    share_id = share_with_kid(admin, db, "era", str(titled.id))
    view = kid.get(f"{TM}/shared-with-me/{share_id}").json()
    assert view["title"] == "Hidden Artist summer" and view["snapshot"]["title"] == "Hidden Artist summer"


def test_a_song_none_of_whose_recordings_the_recipient_sees_is_hidden(
    library: dict[str, Any], db: Session
) -> None:
    """Rewind's composition card names a song and its original artist: hidden as a whole ("A song you can't
    access", its numbers kept) when the recipient can see none of the song's recordings."""
    admin: ApiClient = library["admin"]
    kid: ApiClient = library["kid"]
    owner: User = library["owner"]
    secret = library["secret"]
    live = make_track(db, "Secret Song (Live)", artist="Hidden Artist", explicit=True)
    work = Composition(
        title="Secret Song", title_normalized="secret song", original_artist_name="Hidden Artist"
    )
    db.add(work)
    db.flush()
    for track in (secret, live):
        db.add(RecordingRelationship(track_id=track.id, kind="recording_of", composition_id=work.id,
                                     status="confirmed"))  # fmt: skip
    seed_events(db, owner, [Play(at(2019, 9, 20) + timedelta(minutes=5 * n), live) for n in range(3)])
    aggregates.invalidate_at(
        db, owner.id, [at(2019, 9, 20)], queue_job=False
    )  # that month was counted already
    db.commit()
    rebuild_now(db, owner)
    report = rewind.save(db, owner, periods.resolve(db, history.scope(db, owner), "year:2019"), "Loud songs")
    db.commit()
    shown = admin.post(f"{TM}/shares/preview", json={"subject_kind": "rewind", "subject_id": str(report.id)})
    [card] = [c for c in shown.json()["snapshot"]["cards"] if c["type"] == "top_composition"]
    assert (card["title"], card["original_artist"], card["versions"]) == ("Secret Song", "Hidden Artist", 2)
    share_id = share_with_kid(admin, db, "rewind", str(report.id))
    view = kid.get(f"{TM}/shared-with-me/{share_id}").json()
    [seen] = [c for c in view["snapshot"]["cards"] if c.get("type") == "top_composition"]
    assert seen == {"type": "top_composition", "plays": card["plays"], "versions": 2, "hidden": True,
                    "label": "A song you can't access"}  # fmt: skip
    assert "Secret Song" not in json.dumps(view["snapshot"])
