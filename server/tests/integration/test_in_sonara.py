"""Settings → Integrations: which listed Spotify and TIDAL playlists a person already imported or monitors."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import ImportBatch, Playlist, SourceSubscription, User
from sonara.services import playlists as playlist_service
from sonara.services.imports import in_sonara
from tests.helpers import complete_setup

pytestmark = pytest.mark.integration

# Spotify playlist ids are 22 base-62 characters.
A, B, C, D, E, F, G, H, J, K = (ch * 22 for ch in "ABCDEFGHJK")
TIDAL_ID = "4c2f1a7e-9b1d-4e2a-8f3c-0d9e8b7a6c5d"


def _people(client: TestClient, db: Session) -> tuple[User, User]:
    admin = complete_setup(client)
    r = admin.post(
        "/api/v1/users", json={"username": "lena", "password": "lena-password-1", "roles": ["user"]}
    )
    assert r.status_code == 201, r.text
    me = db.scalar(select(User).where(User.username == "admin"))
    other = db.scalar(select(User).where(User.username == "lena"))
    assert me is not None and other is not None
    return me, other


def _batch(db: Session, owner: User, ref: str | None, *, state: str = "applied", playlist: Playlist | None = None,
           source_type: str = "spotify_api", name: str = "Imported", minutes_ago: int = 0) -> ImportBatch:  # fmt: skip
    batch = ImportBatch(owner_id=owner.id, source_type=source_type, source_ref=ref, name=name, state=state,
                        playlist_id=playlist.id if playlist else None,
                        created_at=utcnow() - timedelta(minutes=minutes_ago))  # fmt: skip
    db.add(batch)
    db.flush()
    return batch


def _subscription(
    db: Session, owner: User, source_id: str, playlist: Playlist | None, name: str
) -> SourceSubscription:
    sub = SourceSubscription(owner_id=owner.id, name=name, provider="spotify", source_kind="playlist",
                             source_id=source_id, source_url=f"https://open.spotify.com/playlist/{source_id}",
                             playlist_id=playlist.id if playlist else None)  # fmt: skip
    db.add(sub)
    db.flush()
    return sub


def test_imports_and_subscriptions_mark_listed_playlists(client: TestClient, db: Session) -> None:
    me, other = _people(client, db)

    def playlist(owner: User, name: str) -> Playlist:
        return playlist_service.create_playlist(db, owner, name=name)

    # A: imported from a link in another shape (/intl-de/, ?si=…), its playlist kept.
    road = playlist(me, "Road trip")
    a = _batch(db, me, f"https://open.spotify.com/intl-de/playlist/{A}?si=abc", playlist=road)
    # B: imported, then its playlist was deleted: doesn't count.
    deleted = playlist(me, "Deleted later")
    _batch(db, me, f"https://open.spotify.com/playlist/{B}", playlist=deleted)
    # C: imported twice; the newer import's playlist is linked (one written as a spotify: URI).
    first = playlist(me, "First import")
    second = playlist(me, "Second import")
    _batch(db, me, f"https://open.spotify.com/playlist/{C}", playlist=first, minutes_ago=10)
    c = _batch(db, me, f"spotify:playlist:{C}", playlist=second, minutes_ago=1)
    # D: an import waiting for review (no playlist yet), and an older failed one.
    _batch(db, me, f"https://open.spotify.com/playlist/{D}", state="failed", name="Broken", minutes_ago=5)
    d = _batch(db, me, f"http://open.spotify.com/playlist/{D}/", state="ready", name="Waiting")
    # E: imports that failed or were cancelled before making a playlist: don't count.
    _batch(db, me, f"https://open.spotify.com/playlist/{E}", state="failed")
    _batch(db, me, f"https://open.spotify.com/playlist/{E}", state="cancelled")
    # F: only someone else imported and monitors it.
    theirs = playlist(other, "Lena's copy")
    _batch(db, other, f"https://open.spotify.com/playlist/{F}", playlist=theirs)
    _subscription(db, other, F, theirs, "Lena's sync")
    # G: monitored and also imported: monitored wins.
    synced = playlist(me, "Synced mix")
    imported_too = playlist(me, "Imported mix")
    _batch(db, me, f"https://open.spotify.com/playlist/{G}", playlist=imported_too)
    g = _subscription(db, me, G, synced, "Synced mix")
    # H: monitored, its playlist deleted since: still monitored (subscribing again is refused), no playlist.
    gone_sync = playlist(me, "Gone sync")
    h = _subscription(db, me, H, gone_sync, "Old sync")
    # J: a file import (Spotify data export) and a link to an album: no playlist id to match.
    _batch(db, me, "Playlist1.json", source_type="spotify_export", playlist=playlist(me, "From export"))
    _batch(db, me, f"https://open.spotify.com/album/{J}", playlist=playlist(me, "An album"))
    # K: imported from TIDAL with the same id string: another service.
    _batch(
        db, me, f"https://tidal.com/browse/playlist/{K}", source_type="tidal", playlist=playlist(me, "TIDAL")
    )
    playlist_service.delete_playlist(db, deleted)
    playlist_service.delete_playlist(db, gone_sync)
    db.commit()
    db.expire_all()
    assert me.id and other.id  # loaded again before counting

    statements: list[str] = []
    engine = db.get_bind()

    def count(*args: Any) -> None:
        statements.append(str(args[2]))

    event.listen(engine, "before_cursor_execute", count)
    try:
        found = in_sonara.find(db, me, "spotify", [A, B, C, D, E, F, G, H, J, K, "x" * 22])
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert len(statements) == 1, statements  # one query for the whole listing

    assert set(found) == {A, C, D, G, H}
    assert found[A] == in_sonara.InSonara("imported", "Road trip", road.id, import_id=a.id)
    assert found[C] == in_sonara.InSonara("imported", "Second import", second.id, import_id=c.id)
    assert found[D] == in_sonara.InSonara("importing", "Waiting", None, import_id=d.id)
    assert found[G] == in_sonara.InSonara("monitored", "Synced mix", synced.id, subscription_id=g.id)
    assert found[H] == in_sonara.InSonara("monitored", "Old sync", None, subscription_id=h.id)

    # The other person sees only their own.
    theirs_found = in_sonara.find(db, other, "spotify", [A, F])
    assert set(theirs_found) == {F} and theirs_found[F].status == "monitored"
    assert in_sonara.find(db, me, "spotify", []) == {}


def test_tidal_links_match_in_any_shape_and_case(client: TestClient, db: Session) -> None:
    me, _ = _people(client, db)
    mix = playlist_service.create_playlist(db, me, name="Secret Mix")
    batch = _batch(db, me, f"https://listen.tidal.com/playlist/{TIDAL_ID.upper()}?u", source_type="tidal",
                   playlist=mix)  # fmt: skip
    # A Spotify import never marks a TIDAL playlist.
    _batch(
        db,
        me,
        f"https://open.spotify.com/playlist/{A}",
        playlist=playlist_service.create_playlist(db, me, name="S"),
    )
    db.commit()
    found = in_sonara.find(db, me, "tidal", [TIDAL_ID, A])
    assert found == {TIDAL_ID: in_sonara.InSonara("imported", "Secret Mix", mix.id, import_id=batch.id)}
