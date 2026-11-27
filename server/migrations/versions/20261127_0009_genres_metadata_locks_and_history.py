"""genres metadata locks and history

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-27 21:05:22.439568+00:00
"""

from __future__ import annotations

import re
import unicodedata
import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "genres",
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("slug", sa.String(length=120), nullable=False),
        sa.Column("parent_id", sa.UUID(), nullable=True),
        sa.Column("is_system", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("auto_created", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("needs_review", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["parent_id"], ["genres.id"], name=op.f("fk_genres_parent_id_genres"), ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_genres")),
        sa.UniqueConstraint("slug", name=op.f("uq_genres_slug")),
    )
    op.create_index("ix_genres_parent_id", "genres", ["parent_id"], unique=False)
    op.create_table(
        "genre_aliases",
        sa.Column("alias", sa.String(length=120), nullable=False),
        sa.Column("genre_id", sa.UUID(), nullable=True),
        sa.Column("source", sa.String(length=16), server_default="user", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["genre_id"], ["genres.id"], name=op.f("fk_genre_aliases_genre_id_genres"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("alias", name=op.f("pk_genre_aliases")),
    )
    op.create_index("ix_genre_aliases_genre_id", "genre_aliases", ["genre_id"], unique=False)
    op.create_table(
        "metadata_change_sets",
        sa.Column("actor_id", sa.UUID(), nullable=True),
        sa.Column("source", sa.String(length=32), server_default="user", nullable=False),
        sa.Column("action", sa.String(length=32), nullable=False),
        sa.Column("entity_type", sa.String(length=16), nullable=False),
        sa.Column("entity_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("summary", sa.String(length=300), server_default="", nullable=False),
        sa.Column("undoable", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("reverts_id", sa.UUID(), nullable=True),
        sa.Column("undone_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.ForeignKeyConstraint(
            ["actor_id"],
            ["users.id"],
            name=op.f("fk_metadata_change_sets_actor_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["reverts_id"],
            ["metadata_change_sets.id"],
            name=op.f("fk_metadata_change_sets_reverts_id_metadata_change_sets"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_metadata_change_sets")),
    )
    op.create_index(
        "ix_metadata_change_sets_created_at", "metadata_change_sets", ["created_at"], unique=False
    )
    op.create_table(
        "metadata_locks",
        sa.Column("entity_type", sa.String(length=16), nullable=False),
        sa.Column("entity_id", sa.UUID(), nullable=False),
        sa.Column("field", sa.String(length=32), nullable=False),
        sa.Column("locked_by_id", sa.UUID(), nullable=True),
        sa.Column("locked_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["locked_by_id"],
            ["users.id"],
            name=op.f("fk_metadata_locks_locked_by_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("entity_type", "entity_id", "field", name=op.f("pk_metadata_locks")),
    )
    op.create_table(
        "artist_aliases",
        sa.Column("name_normalized", sa.String(length=500), nullable=False),
        sa.Column("artist_id", sa.UUID(), nullable=False),
        sa.Column("source", sa.String(length=16), server_default="user", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["artist_id"],
            ["artists.id"],
            name=op.f("fk_artist_aliases_artist_id_artists"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("name_normalized", name=op.f("pk_artist_aliases")),
    )
    op.create_index("ix_artist_aliases_artist_id", "artist_aliases", ["artist_id"], unique=False)
    op.create_table(
        "metadata_history",
        sa.Column("change_set_id", sa.UUID(), nullable=False),
        sa.Column("entity_type", sa.String(length=16), nullable=False),
        sa.Column("entity_id", sa.UUID(), nullable=False),
        sa.Column("field", sa.String(length=32), nullable=False),
        sa.Column("old_value", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("new_value", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("old_locked", sa.Boolean(), nullable=True),
        sa.Column("new_locked", sa.Boolean(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.ForeignKeyConstraint(
            ["change_set_id"],
            ["metadata_change_sets.id"],
            name=op.f("fk_metadata_history_change_set_id_metadata_change_sets"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_metadata_history")),
    )
    op.create_index("ix_metadata_history_change_set_id", "metadata_history", ["change_set_id"], unique=False)
    op.create_index(
        "ix_metadata_history_entity",
        "metadata_history",
        ["entity_type", "entity_id", "created_at"],
        unique=False,
    )
    op.create_table(
        "album_aliases",
        sa.Column("album_artist_id", sa.UUID(), nullable=False),
        sa.Column("title_normalized", sa.String(length=500), nullable=False),
        sa.Column("album_id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["album_artist_id"],
            ["artists.id"],
            name=op.f("fk_album_aliases_album_artist_id_artists"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["album_id"], ["albums.id"], name=op.f("fk_album_aliases_album_id_albums"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("album_artist_id", "title_normalized", name=op.f("pk_album_aliases")),
    )
    op.create_index("ix_album_aliases_album_id", "album_aliases", ["album_id"], unique=False)
    op.create_table(
        "track_genres",
        sa.Column("track_id", sa.UUID(), nullable=False),
        sa.Column("genre_id", sa.UUID(), nullable=False),
        sa.Column("source", sa.String(length=24), nullable=False),
        sa.Column("confidence", sa.Float(), server_default=sa.text("1"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["genre_id"], ["genres.id"], name=op.f("fk_track_genres_genre_id_genres"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["track_id"], ["tracks.id"], name=op.f("fk_track_genres_track_id_tracks"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("track_id", "genre_id", "source", name=op.f("pk_track_genres")),
    )
    op.create_index("ix_track_genres_genre_id", "track_genres", ["genre_id"], unique=False)
    op.create_table(
        "track_sources",
        sa.Column("track_id", sa.UUID(), nullable=False),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("verified", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column(
            "values",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "genre_keys",
            postgresql.ARRAY(sa.String(length=120)),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["track_id"], ["tracks.id"], name=op.f("fk_track_sources_track_id_tracks"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("track_id", "source", name=op.f("pk_track_sources")),
    )
    op.create_index(
        "ix_track_sources_genre_keys", "track_sources", ["genre_keys"], unique=False, postgresql_using="gin"
    )
    op.add_column(
        "tracks",
        sa.Column(
            "field_sources",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )
    seed()


def downgrade() -> None:
    op.drop_column("tracks", "field_sources")
    op.drop_index("ix_track_sources_genre_keys", table_name="track_sources", postgresql_using="gin")
    op.drop_table("track_sources")
    op.drop_index("ix_track_genres_genre_id", table_name="track_genres")
    op.drop_table("track_genres")
    op.drop_index("ix_album_aliases_album_id", table_name="album_aliases")
    op.drop_table("album_aliases")
    op.drop_index("ix_metadata_history_entity", table_name="metadata_history")
    op.drop_index("ix_metadata_history_change_set_id", table_name="metadata_history")
    op.drop_table("metadata_history")
    op.drop_index("ix_artist_aliases_artist_id", table_name="artist_aliases")
    op.drop_table("artist_aliases")
    op.drop_table("metadata_locks")
    op.drop_index("ix_metadata_change_sets_created_at", table_name="metadata_change_sets")
    op.drop_table("metadata_change_sets")
    op.drop_index("ix_genre_aliases_genre_id", table_name="genre_aliases")
    op.drop_table("genre_aliases")
    op.drop_index("ix_genres_parent_id", table_name="genres")
    op.drop_table("genres")


# --- seed taxonomy (frozen copy; later changes go in new migrations) ---------------------------------------------

_NAMESPACE = uuid.UUID("6f1b8f1e-6a0e-4f3b-9a59-3c1f4d8e2b10")
GENRES: list[tuple[str, list[str]]] = [
    ("Pop", ["Dance pop", "Synthpop", "Indie pop", "Electropop", "K-pop", "J-pop"]),
    ("Rock", ["Alternative rock", "Indie rock", "Classic rock", "Hard rock", "Punk rock"]),
    ("Metal", ["Heavy metal", "Metalcore", "Progressive metal", "Symphonic metal"]),
    ("Electronic", ["House", "Techno", "Trance", "Drum and bass", "Dubstep", "Ambient", "Synthwave", "EDM"]),
    ("Hip-hop", ["Rap", "Trap", "Boom bap", "Alternative hip-hop"]),
    ("R&B", []),
    ("Soul", []),
    ("Jazz", []),
    ("Blues", []),
    ("Classical", []),
    ("Country", []),
    ("Folk", []),
    ("Soundtrack", []),
    ("Video game music", []),
    ("Anime music", []),
    ("Instrumental", []),
    ("Experimental", []),
    ("Other", []),
]
# Spellings that differ by more than punctuation/spacing (those are handled by key normalization).
ALIASES: dict[str, list[str]] = {
    "Hip-hop": ["hip hop rap", "hip-hop/rap"],
    "R&B": ["rnb", "rhythm and blues", "contemporary r&b"],
    "Drum and bass": ["dnb", "d&b", "drum n bass", "jungle dnb"],
    "Electronic": ["electronica", "electronic music", "electro"],
    "EDM": ["electronic dance music"],
    "Synthwave": ["retrowave", "outrun"],
    "Alternative rock": ["alternative", "alt rock", "alt-rock"],
    "Alternative hip-hop": ["alt hip hop", "alternative rap"],
    "Punk rock": ["punk"],
    "Progressive metal": ["prog metal"],
    "House": ["house music"],
    "K-pop": ["korean pop"],
    "J-pop": ["japanese pop"],
    "Soundtrack": ["ost", "original soundtrack", "soundtracks", "film score", "score", "film soundtrack"],
    "Video game music": ["vgm", "game music", "video game", "video games", "game soundtrack", "game"],
    "Anime music": ["anime", "anisong", "anime soundtrack"],
    "Classical": ["classical music"],
}
IGNORED = ["unknown", "genre", "misc", "none", "n/a", "default", "various", "unknown genre", "other genre"]


def genre_key(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value)
    text = "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold()
    text = text.replace("&", " and ").replace("+", " and ")
    tokens = re.findall(r"[^\W_]+", text)
    # "drum n bass", "rock'n'roll": a lone "n" between words means "and" (but not in "n/a").
    tokens = ["and" if tok == "n" and 0 < i < len(tokens) - 1 else tok for i, tok in enumerate(tokens)]
    return "".join(tokens)[:120]


def slugify(name: str) -> str:
    decomposed = unicodedata.normalize("NFKD", name)
    text = "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold().replace("&", " and ")
    return "-".join(re.findall(r"[^\W_]+", text))[:120]


def seed() -> None:
    genres = sa.table(
        "genres",
        sa.column("id", sa.UUID()),
        sa.column("name", sa.String()),
        sa.column("slug", sa.String()),
        sa.column("parent_id", sa.UUID()),
        sa.column("is_system", sa.Boolean()),
    )
    aliases = sa.table(
        "genre_aliases",
        sa.column("alias", sa.String()),
        sa.column("genre_id", sa.UUID()),
        sa.column("source", sa.String()),
    )
    ids: dict[str, uuid.UUID] = {}
    rows = []
    for parent, children in GENRES:
        ids[parent] = uuid.uuid5(_NAMESPACE, slugify(parent))
        rows.append(
            {"id": ids[parent], "name": parent, "slug": slugify(parent), "parent_id": None, "is_system": True}
        )
        for child in children:
            ids[child] = uuid.uuid5(_NAMESPACE, slugify(child))
            rows.append(
                {
                    "id": ids[child],
                    "name": child,
                    "slug": slugify(child),
                    "parent_id": ids[parent],
                    "is_system": True,
                }
            )
    op.bulk_insert(genres, rows)
    alias_rows = []
    seen = {genre_key(name) for name in ids}
    for name, spellings in ALIASES.items():
        for spelling in spellings:
            key = genre_key(spelling)
            if key and key not in seen:
                seen.add(key)
                alias_rows.append({"alias": key, "genre_id": ids[name], "source": "system"})
    for spelling in IGNORED:
        key = genre_key(spelling)
        if key and key not in seen:
            seen.add(key)
            alias_rows.append({"alias": key, "genre_id": None, "source": "system"})
    op.bulk_insert(aliases, alias_rows)
