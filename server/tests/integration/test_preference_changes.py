"""Phase 43: when likes, ratings, playlist contents and "not for me" changed (``preference_changes``)."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import event, select, text
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.db.session import get_engine
from sonara.models import Album, Artist, Playlist, PreferenceChange, User
from sonara.services import playback, preference_changes
from sonara.services import playlists as playlist_service
from tests.helpers import ApiClient
from tests.integration.play_helpers import API, song_of

pytestmark = pytest.mark.integration


def changes(db: Session) -> list[tuple[Any, ...]]:
    db.expire_all()
    rows = db.scalars(select(PreferenceChange).order_by(PreferenceChange.occurred_at, PreferenceChange.id))
    return [(c.kind, str(c.entity_id), c.old, c.new, c.source) for c in rows]


@pytest.fixture
def writes() -> Iterator[list[str]]:
    """The statements that wrote changes."""
    seen: list[str] = []

    def count(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        if statement.startswith("INSERT INTO preference_changes"):
            seen.append(statement)

    event.listen(get_engine(), "before_cursor_execute", count)
    yield seen
    event.remove(get_engine(), "before_cursor_execute", count)


def test_likes_ratings_and_hides(api: ApiClient, db: Session) -> None:
    song = song_of(db)
    artist = Artist(name="Someone", name_normalized="someone", sort_name="Someone")
    db.add(artist)
    db.commit()
    like, rate = f"{API}/me/favorites/track/{song}", f"{API}/me/ratings/track/{song}"
    for _ in range(2):  # saying it twice changes nothing the second time
        assert api.put(like).status_code == 204
        assert api.put(rate, json={"rating": 4}).status_code in (200, 204)
    api.put(rate, json={"rating": 2})
    for _ in range(2):
        api.delete(rate)
        api.delete(like)
    body = {"entity_type": "artist", "entity_id": str(artist.id)}
    for _ in range(2):
        assert api.post(f"{API}/recommendations/hidden", json=body).status_code == 204
    for _ in range(2):
        assert api.delete(f"{API}/recommendations/hidden/artist/{artist.id}").status_code == 204
    assert changes(db) == [
        ("liked", song, None, None, "native"), ("rated", song, None, 4, "native"), ("rated", song, 4, 2, "native"),
        ("unrated", song, 2, None, "native"), ("unliked", song, None, None, "native"),
        ("hidden", str(artist.id), None, None, "native"), ("unhidden", str(artist.id), None, None, "native"),
    ]  # fmt: skip
    first = db.scalars(select(PreferenceChange).order_by(PreferenceChange.id)).first()
    assert first is not None and first.track_id == uuid.UUID(song) and first.date_known


def test_tracks_put_into_playlists_and_taken_out(api: ApiClient, db: Session, writes: list[str]) -> None:
    songs = [song_of(db, f"Song {n}") for n in range(30)]
    made = api.post(f"{API}/playlists", json={"name": "Mine", "track_ids": songs}).json()
    assert len(writes) == 1  # not one per track
    entries = api.get(f"{API}/playlists/{made['id']}/entries").json()["items"]
    r = api.post(
        f"{API}/playlists/{made['id']}/entries/remove", json={"entry_ids": [e["id"] for e in entries[:3]]}
    )
    assert r.status_code in (200, 204), r.text
    assert len(writes) == 2
    found = changes(db)
    assert [c[0] for c in found] == ["playlist_added"] * 30 + ["playlist_removed"] * 3
    assert [c[1] for c in found] == songs + songs[:3]
    assert {str(c.playlist_id) for c in db.scalars(select(PreferenceChange))} == {made["id"]}
    other = api.post(f"{API}/playlists", json={"name": "Other"}).json()
    r = api.post(f"{API}/playlists/{other['id']}/merge", json={"playlist_ids": [made["id"]]})
    assert r.status_code == 200, r.text
    assert len(writes) == 3 and [c[1] for c in changes(db)[33:]] == songs[3:]


def test_nothing_is_kept_while_the_history_is_off(api: ApiClient, db: Session) -> None:
    song = song_of(db)
    api.patch(f"{API}/me", json={"history_enabled": False})
    api.put(f"{API}/me/favorites/track/{song}")
    api.put(f"{API}/me/ratings/track/{song}", json={"rating": 5})
    api.post(f"{API}/playlists", json={"name": "Mine", "track_ids": [song]})
    api.post(f"{API}/recommendations/hidden", json={"entity_type": "track", "entity_id": song})
    assert changes(db) == []


def test_imports_say_when_where_their_source_does(db: Session, me: User, writes: list[str]) -> None:
    a, b = uuid.UUID(song_of(db, "A")), uuid.UUID(song_of(db, "B"))
    liked = utcnow() - timedelta(days=700)
    playback.bulk_set_favorites(db, me.id, [("track", a, liked), ("track", b, None)])
    playback.bulk_set_favorites(db, me.id, [("track", a, liked)])  # there already
    playback.bulk_set_ratings(db, me.id, {a: 3, b: 5})
    playback.bulk_set_ratings(db, me.id, {a: 4, b: 5}, update=[a, b])
    playlist = playlist_service.bulk_create(db, me, name="From there")
    playlist_service.bulk_add_entries(
        db, playlist, [playlist_service.BulkEntry(track_id=a, added_at=liked),
                       playlist_service.BulkEntry(track_id=b), playlist_service.BulkEntry(track_id=None, title="Not here")],
        added_by_id=me.id, change_source="migration")  # fmt: skip
    playlist_service.bulk_add_entries(
        db, playlist, [playlist_service.BulkEntry(track_id=a)], added_by_id=me.id
    )
    db.commit()
    rows = list(db.scalars(select(PreferenceChange)))
    assert len(writes) == 4 and {r.source for r in rows} == {"migration"}
    said = {(r.kind, r.track_id, r.old, r.new): r for r in rows}
    assert len(said) == len(rows) == 7
    for kind in ("liked", "playlist_added"):
        assert said[(kind, a, None, None)].occurred_at == liked and said[(kind, a, None, None)].date_known
        assert not said[(kind, b, None, None)].date_known
    assert (
        not said[("rated", a, None, 3)].date_known
        and ("rated", a, 3, 4) in said
        and ("rated", b, None, 5) in said
    )
    # rolled back: what it wrote goes with it, what the person did since stays
    playback.set_favorite(db, me, "track", a, False)
    preference_changes.migration_undone(db, "liked", user_id=me.id, entity_ids=[a, b])
    preference_changes.migration_undone(db, "playlist_added", playlist_ids=[playlist.id])
    db.commit()
    assert sorted({c[0] for c in changes(db)}) == ["rated", "unliked"]


def test_merges_move_the_changes(db: Session, me: User) -> None:
    from sonara.services.library.duplicates import merge_track_into
    from sonara.services.metadata import editor

    source, target = uuid.UUID(song_of(db, "Song (copy)")), uuid.UUID(song_of(db))
    artist = Artist(name="Someone", name_normalized="someone", sort_name="Someone")
    db.add(artist)
    db.flush()
    old, new = (Album(title=t, title_normalized=t.lower(), album_artist_id=artist.id) for t in ("Old", "New"))
    db.add_all([old, new])
    db.flush()
    playback.set_rating(db, me, source, 3)
    playback.set_favorite(db, me, "album", old.id, True)
    db.flush()
    merge_track_into(db, source, target)
    editor._move_favorites(db, "album", old.id, new.id)
    db.commit()
    rows = {r.kind: r for r in db.scalars(select(PreferenceChange))}
    assert (rows["rated"].entity_id, rows["rated"].track_id) == (target, target)
    assert (rows["liked"].entity_id, rows["liked"].track_id) == (new.id, None)


def test_they_are_exported_and_go_with_the_history(api: ApiClient, db: Session, me: User) -> None:
    song = song_of(db)
    api.put(f"{API}/me/ratings/track/{song}", json={"rating": 4})
    api.put(f"{API}/me/favorites/track/{song}")
    db.execute(
        text("UPDATE preference_changes SET occurred_at = now() - interval '3 days' WHERE kind = 'rated'")
    )
    db.commit()
    body = json.loads(api.get(f"{API}/me/export").text)
    assert [(c["kind"], c["type"], c["id"], c["new"], c["source"]) for c in body["preference_changes"]] == [
        ("rated", "track", song, 4, "native"), ("liked", "track", song, None, "native")]  # fmt: skip
    since = (utcnow() - timedelta(days=1)).isoformat()
    assert api.delete(f"{API}/me/history", params={"since": since}).status_code in (200, 204)
    assert [c[0] for c in changes(db)] == ["rated"]
    assert api.delete(f"{API}/me/history").status_code in (200, 204)
    assert changes(db) == []


def test_a_restored_backup_does_not_bring_them_back(db: Session, me: User) -> None:
    from sonara.services.vault import deletions

    song = uuid.UUID(song_of(db))
    now = utcnow()
    for days, kind in ((5, "liked"), (2, "unliked"), (0, "liked")):
        preference_changes.log(
            db, me, preference_changes.Change(kind, "track", song, occurred_at=now - timedelta(days=days))
        )
    db.commit()
    deletions._apply_history(
        db, {"user_id": str(me.id)}, now - timedelta(days=1), replaced=True
    )  # deleted yesterday, restored today
    db.commit()
    assert [c[0] for c in changes(db)] == ["liked"]


def test_they_go_with_the_account(db: Session, me: User) -> None:
    playlist = Playlist(owner_id=me.id, name="P", position="a")
    db.add(playlist)
    db.flush()
    playlist_service.log_changes(db, me, playlist.id, added=[uuid.UUID(song_of(db))])
    db.commit()
    db.execute(text("DELETE FROM playlists"))
    assert len(changes(db)) == 1  # a deleted playlist leaves what was in it
    db.execute(text("DELETE FROM users WHERE id = :i"), {"i": me.id})
    db.commit()
    assert changes(db) == []
