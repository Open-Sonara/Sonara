"""Two people who listened to the same music, except that one of them also played what nobody else may know of (Phase 43,
sharing). Whatever others see of the two must be equal: that is how the tests look for numbers that give something away.

``world(db)`` makes it: ``ana`` hides the artist "Secret", explicit tracks and a playlist; she had private sessions, plays
recordings that aren't in the library, and imported a history. ``twin`` has only the plays others may see. Both played, in
January to March 2026 (``NOW`` is 18 March, the server's zone is UTC):

========= ===== ======================= ==================================================================================
Alpha 1     30   January 5 to February 3 one a day at 18:00, 3 minutes each (of 200 s)
Beta 1      20   February 1 to 20        one a day at 09:00, 3 minutes each
Gamma 1     10   March 1 to 10           one a day at 21:00, 3 minutes each
Alpha 2      1   March 17                yesterday: a page with a delay of two days doesn't have it
========= ===== ======================= ==================================================================================

So 61 plays and 183 minutes, 50 of them of tracks with a known genre.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from sonara.models import Playlist, Track, User
from sonara.services import now_playing
from tests.insights_helpers import (
    NOW,
    Library,
    Listen,
    genre,
    listen,
    make_album,
    make_artist,
    make_source,
    make_user,
    private_session,
    rebuild_now,
    set_settings,
    small_library,
    song,
)

__all__ = ["NOW", "World", "allow", "at", "common", "hidden_plays", "hide", "world"]


def at(month: int, day: int, hour: int = 12, minute: int = 0) -> datetime:
    return datetime(2026, month, day, hour, minute, tzinfo=UTC)


def common(lib: Library) -> list[Listen]:
    """What both of them played."""
    return [
        *(Listen(lib["Alpha 1"], at(1, 5, 18) + timedelta(days=n)) for n in range(30)),
        *(Listen(lib["Beta 1"], at(2, 1, 9) + timedelta(days=n)) for n in range(20)),
        *(Listen(lib["Gamma 1"], at(3, 1, 21) + timedelta(days=n)) for n in range(10)),
        Listen(lib["Alpha 2"], at(3, 17, 10)),
    ]


@dataclass
class World:
    lib: Library
    secret: dict[str, Track]
    playlist: Playlist
    ana: User
    twin: User


def hidden_plays(db: Session, w: World) -> list[Listen]:
    """What only Ana played. Every one of them is left out for another reason."""
    source = make_source(db, w.ana)
    favorite = w.lib["Beta 2"]
    return [
        *(Listen(w.secret["own"], at(1, 10, 7) + timedelta(days=n)) for n in range(40)),  # hidden artist
        *(Listen(w.secret["featured"], at(2, 3, 23)) for _ in range(3)),  # ... as a guest
        *(Listen(w.secret["album"], at(2, 4, 23)) for _ in range(3)),  # ... as the album's artist
        *(Listen(w.lib["Delta 3"], at(2, 5, 23)) for _ in range(4)),  # explicit
        *(Listen(favorite, at(2, 10, 20, n)) for n in range(5)),  # in a private session
        Listen(favorite, at(2, 12), more={"context_type": "playlist", "context_id": w.playlist.id}),
        Listen(favorite, at(1, 12), more={"source_kind": "playlist", "source_ref": str(w.playlist.id)}),
        Listen(
            None, at(1, 20), title="Somewhere", artist="Secret", duration_ms=200_000
        ),  # not in the library
        Listen(w.lib["Alpha 1"], at(1, 2), source=source),  # imported
        Listen(favorite, at(3, 18, 11, 30)),  # in the private session that is running
    ]


def world(db: Session, *, hiding: bool = True, plays: bool = True, rebuild: bool = True,
          extra: Iterable[Listen] = ()) -> World:  # fmt: skip
    """``hiding=False``: Ana played all of it but hides nothing yet. ``extra``: plays of both. ``rebuild``: with rollups."""
    lib = small_library(db)
    hidden_genre = genre(db, "Secret wave")
    secret = {
        "own": song(db, "Secret own", artist="Secret", genres=[hidden_genre], year=1977, file=True),
        "featured": song(db, "Together", artist="Other", featured=["Secret"], genres=[hidden_genre]),
        "album": song(db, "Produced", artist="Another", genres=[hidden_genre],
                      album=make_album(db, "Secret presents", make_artist(db, "Secret"))),
    }  # fmt: skip
    ana, twin = make_user(db, "ana"), make_user(db, "twin")
    playlist = Playlist(owner_id=ana.id, name="Hidden list", position="a0")
    db.add(playlist)
    db.commit()
    w = World(lib, secret, playlist, ana, twin)
    if plays:
        both = [*common(lib), *extra]
        listen(db, ana, *both, *hidden_plays(db, w))
        listen(db, twin, *both)
        private_session(db, ana, at(2, 10, 19, 30), at(2, 10, 21))
        private_session(db, ana, at(3, 18, 11), at(3, 18, 13))  # it runs at NOW
    if hiding:
        hide(db, w)
    if rebuild:
        for user in (ana, twin):
            rebuild_now(db, user, now=NOW)
    return w


def hide(db: Session, w: World) -> None:
    """Ana hides the artist, the playlist and explicit tracks; the twin has the same settings but nothing to hide."""
    for user in (w.ana, w.twin):
        row = now_playing.profile(db, user.id)
        row.hide_explicit = True
    row = now_playing.profile(db, w.ana.id)
    row.hidden_artist_ids = [w.secret["own"].artist_links[0].artist_id]
    row.hidden_playlist_ids = [w.playlist.id]
    db.commit()


def allow(db: Session, **values: object) -> None:
    """The server lets people share without an account."""
    set_settings(db, public_sharing=True, **values)
