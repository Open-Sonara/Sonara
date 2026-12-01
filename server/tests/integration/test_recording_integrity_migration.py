"""Migration 0052 (Phase 33): credit origins, reviewed links, the review trail and duplicate classes on existing
data, and a clean downgrade."""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest
from alembic import command
from sqlalchemy import text

from sonara.db.migrations import alembic_config, upgrade_to_head
from sonara.db.session import get_engine

pytestmark = pytest.mark.integration


def _downgrade() -> None:
    with get_engine().begin() as conn:
        cfg = alembic_config()
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "0051")


@pytest.fixture
def at_0051(migrated_db: str, db_clean: None) -> Iterator[None]:
    _downgrade()
    try:
        yield
    finally:
        upgrade_to_head()


def test_existing_recording_data_is_carried_forward(at_0051: None) -> None:
    engine = get_engine()
    user, tagged, plain, song, link = (uuid.uuid4() for _ in range(5))
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO users (id, username, display_name, password_hash) "
                          "VALUES (:id, 'curator', 'Curator', 'x')"), {"id": user})  # fmt: skip
        conn.execute(text("INSERT INTO tracks (id, title, title_normalized, musicbrainz_recording_id, "
                          "versions_checked_at) VALUES (:a, 'Glass Rain (DJ Pulse Remix)', 'glass rain', :mb, now()), "
                          "(:b, 'Low Tide', 'low tide', NULL, now())"),
                     {"a": tagged, "b": plain, "mb": uuid.uuid4()})  # fmt: skip
        credits = [(tagged, "Ana Composer", "composer"), (tagged, "Pro Ducer", "producer"),
                   (tagged, "DJ Pulse", "remixer"), (tagged, "Mix Master", "remixer"), (plain, "Someone", "remixer"),
                   (plain, "Jane Doe", "cover_artist")]  # fmt: skip
        for track_id, name, role in credits:
            conn.execute(text("INSERT INTO recording_artist_credits (id, track_id, name, role, origin) "
                              "VALUES (:id, :t, :n, :r, 'title')"),
                         {"id": uuid.uuid4(), "t": track_id, "n": name, "r": role})  # fmt: skip
        conn.execute(text("INSERT INTO recording_artist_credits (id, track_id, name, role, origin, verified) "
                          "VALUES (:id, :t, 'Bag Raiders', 'performer', 'user', true)"),
                     {"id": uuid.uuid4(), "t": plain})  # fmt: skip
        conn.execute(text("INSERT INTO compositions (id, title, title_normalized) VALUES (:id, 'Low Tide', 'low tide')"),
                     {"id": song})  # fmt: skip
        conn.execute(text("INSERT INTO recording_relationships (id, track_id, kind, composition_id, status, method, "
                          "reviewed_by_id) VALUES (:id, :t, 'recording_of', :c, 'confirmed', 'title', :u)"),
                     {"id": link, "t": plain, "c": song, "u": user})  # fmt: skip
        conn.execute(text("INSERT INTO recording_relationship_reviews (id, track_id, subject, action) "
                          "VALUES (:id, :t, 'relationship', 'confirm')"), {"id": uuid.uuid4(), "t": plain})  # fmt: skip
        for kind in ("exact", "possible", "identical"):
            conn.execute(text("INSERT INTO duplicate_groups (id, kind, confidence, signature, status) "
                              "VALUES (:id, :k, 1, :k, 'resolved')"), {"id": uuid.uuid4(), "k": kind})  # fmt: skip
    upgrade_to_head()
    with engine.begin() as conn:
        rows = conn.execute(text("SELECT name, origin, confidence FROM recording_artist_credits")).all()
        origins = {r.name: (r.origin, r.confidence) for r in rows}
        # Only MusicBrainz gives composers and producers; a remixer of a MusicBrainz-tagged recording that its title
        # doesn't name came from MusicBrainz (or tags); the title's own remixer stays a title credit.
        assert origins == {"Ana Composer": ("musicbrainz", 0.95), "Pro Ducer": ("musicbrainz", 0.95),
                           "DJ Pulse": ("title", 0.8), "Mix Master": ("musicbrainz", 0.95), "Someone": ("title", 0.8),
                           "Jane Doe": ("title", 0.8), "Bag Raiders": ("user", 1.0)}  # fmt: skip
        # MusicBrainz-tagged recordings are detected again, so a pass with MusicBrainz restores what it says.
        checked = dict(conn.execute(text("SELECT id, versions_checked_at IS NOT NULL FROM tracks")).all())
        assert checked == {tagged: False, plain: True}
        reviewed = conn.execute(text("SELECT reviewed_at FROM recording_relationships WHERE id = :id"),
                                {"id": link}).scalar()  # fmt: skip
        assert reviewed is not None
        assert conn.execute(text("SELECT to_regclass('track_releases')")).scalar() is not None
        classes = dict(conn.execute(text("SELECT kind, duplicate_class FROM duplicate_groups")).all())
        assert classes == {"exact": "identical_files", "possible": "similar_metadata", "identical": None}
        # The review trail outlives its recording; the reviewer's account going keeps the link reviewed.
        conn.execute(text("DELETE FROM users WHERE id = :id"), {"id": user})
        conn.execute(text("DELETE FROM recording_relationships WHERE id = :id"), {"id": link})
        conn.execute(text("DELETE FROM tracks WHERE id = :id"), {"id": plain})
        assert conn.execute(text("SELECT count(*) FROM recording_relationship_reviews")).scalar() == 1
    _downgrade()
    with engine.connect() as conn:
        columns = {r[0] for r in conn.execute(text("SELECT column_name FROM information_schema.columns "
                                                   "WHERE table_name = 'recording_artist_credits'"))}  # fmt: skip
        assert not {"confidence", "evidence"} & columns
        assert conn.execute(text("SELECT to_regclass('track_releases')")).scalar() is None
        assert {r[0] for r in conn.execute(text("SELECT DISTINCT origin FROM recording_artist_credits"))} == {
            "title"
        }
        assert "duplicate_class" not in {r[0] for r in conn.execute(text(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'duplicate_groups'"))}  # fmt: skip
