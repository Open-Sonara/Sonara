"""moods languages and audio features

Revision ID: 0011
Revises: 0010
Create Date: 2026-11-27 21:48:16.187527+00:00
"""

from __future__ import annotations

import re
import unicodedata
import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "moods",
        sa.Column("name", sa.String(length=60), nullable=False),
        sa.Column("slug", sa.String(length=80), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("is_system", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("position", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_moods")),
        sa.UniqueConstraint("slug", name=op.f("uq_moods_slug")),
    )
    op.create_table(
        "mood_aliases",
        sa.Column("alias", sa.String(length=80), nullable=False),
        sa.Column("mood_id", sa.UUID(), nullable=False),
        sa.Column("source", sa.String(length=16), server_default="system", nullable=False),
        sa.ForeignKeyConstraint(
            ["mood_id"], ["moods.id"], name=op.f("fk_mood_aliases_mood_id_moods"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("alias", name=op.f("pk_mood_aliases")),
    )
    op.create_table(
        "track_languages",
        sa.Column("track_id", sa.UUID(), nullable=False),
        sa.Column("language", sa.String(length=16), nullable=False),
        sa.Column("source", sa.String(length=24), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("confidence", sa.Float(), server_default=sa.text("1"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["track_id"], ["tracks.id"], name=op.f("fk_track_languages_track_id_tracks"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("track_id", "language", "source", name=op.f("pk_track_languages")),
    )
    op.create_index("ix_track_languages_language", "track_languages", ["language"], unique=False)
    op.create_table(
        "track_moods",
        sa.Column("track_id", sa.UUID(), nullable=False),
        sa.Column("mood_id", sa.UUID(), nullable=False),
        sa.Column("source", sa.String(length=24), nullable=False),
        sa.Column("confidence", sa.Float(), server_default=sa.text("1"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["mood_id"], ["moods.id"], name=op.f("fk_track_moods_mood_id_moods"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["track_id"], ["tracks.id"], name=op.f("fk_track_moods_track_id_tracks"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("track_id", "mood_id", "source", name=op.f("pk_track_moods")),
    )
    op.create_index("ix_track_moods_mood_id", "track_moods", ["mood_id"], unique=False)
    op.create_table(
        "audio_features",
        sa.Column("audio_file_id", sa.UUID(), nullable=False),
        sa.Column("analyzer_version", sa.SmallInteger(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("file_size", sa.BigInteger(), nullable=False),
        sa.Column("file_mtime", sa.DateTime(timezone=True), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("loudness_lufs", sa.Float(), nullable=True),
        sa.Column("loudness_range_lu", sa.Float(), nullable=True),
        sa.Column("peak_dbfs", sa.Float(), nullable=True),
        sa.Column("bpm", sa.Float(), nullable=True),
        sa.Column("bpm_confidence", sa.Float(), nullable=True),
        sa.Column("musical_key", sa.String(length=4), nullable=True),
        sa.Column("mode", sa.String(length=8), nullable=True),
        sa.Column("camelot", sa.String(length=4), nullable=True),
        sa.Column("key_confidence", sa.Float(), nullable=True),
        sa.Column("energy", sa.Float(), nullable=True),
        sa.Column("danceability", sa.Float(), nullable=True),
        sa.Column("onset_rate", sa.Float(), nullable=True),
        sa.Column("brightness_hz", sa.Float(), nullable=True),
        sa.Column("leading_silence_ms", sa.Integer(), nullable=True),
        sa.Column("trailing_silence_ms", sa.Integer(), nullable=True),
        sa.Column("instrumentalness", sa.Float(), nullable=True),
        sa.Column("vocal_presence", sa.Float(), nullable=True),
        sa.Column("acousticness", sa.Float(), nullable=True),
        sa.Column("analyzed_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["audio_file_id"],
            ["audio_files.id"],
            name=op.f("fk_audio_features_audio_file_id_audio_files"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("audio_file_id", name=op.f("pk_audio_features")),
    )

    seed()


def downgrade() -> None:
    op.drop_table("audio_features")
    op.drop_index("ix_track_moods_mood_id", table_name="track_moods")
    op.drop_table("track_moods")
    op.drop_index("ix_track_languages_language", table_name="track_languages")
    op.drop_table("track_languages")
    op.drop_table("mood_aliases")
    op.drop_table("moods")


# --- seed (frozen copy; later changes go in new migrations) ------------------------------------------------------

_NAMESPACE = uuid.UUID("0c7a2f3d-58b1-4e7e-9f0a-1b2c3d4e5f60")
MOODS: list[tuple[str, str]] = [
    ("Happy", "Cheerful, bright, feel-good."),
    ("Energetic", "Driving and high-energy."),
    ("Relaxed", "Laid-back and easy-going."),
    ("Melancholic", "Wistful, sad or bittersweet."),
    ("Romantic", "Love songs and tender moments."),
    ("Atmospheric", "Spacious, textural, immersive."),
    ("Aggressive", "Hard-hitting, intense, angry."),
    ("Dark", "Brooding, ominous, heavy."),
    ("Nostalgic", "Evokes the past."),
    ("Uplifting", "Hopeful, euphoric, rising."),
    ("Focused", "Steady and unobtrusive for concentration."),
    ("Dreamy", "Hazy, floating, ethereal."),
    ("Emotional", "Intensely felt."),
    ("Peaceful", "Calm and serene."),
]
ACTIVITIES: list[tuple[str, str]] = [
    ("Gaming", "Energetic or game-music tracks to play to."),
    ("Working", "Steady music that stays in the background of work."),
    ("Studying", "Calm, mostly unobtrusive tracks for concentration."),
    ("Driving", "Upbeat, steady tracks for the road."),
    ("Exercising", "High-energy tracks at workout tempos."),
    ("Sleeping", "Very calm, quiet, slow tracks."),
    ("Relaxing", "Unwinding."),
    ("Parties", "Danceable, high-energy tracks."),
    ("Background listening", "Pleasant music that doesn't demand attention."),
    ("Late-night listening", "Mellow, moody tracks for the small hours."),
]
ALIASES: dict[str, list[str]] = {
    "Happy": ["happy", "cheerful", "feel good", "feelgood", "fun", "joyful", "sunny"],
    "Energetic": ["energetic", "energy", "high energy", "upbeat", "powerful"],
    "Relaxed": [
        "relaxed",
        "chill",
        "chilled",
        "chillout",
        "chill out",
        "mellow",
        "laid back",
        "laidback",
        "easy",
    ],
    "Melancholic": ["melancholic", "melancholy", "sad", "bittersweet", "sorrow", "depressing", "wistful"],
    "Romantic": ["romantic", "love", "love song", "love songs", "romance", "sensual", "sexy"],
    "Atmospheric": ["atmospheric", "atmosphere", "spacey", "cinematic"],
    "Aggressive": ["aggressive", "angry", "intense", "heavy hitting", "brutal"],
    "Dark": ["dark", "ominous", "brooding", "sinister", "gloomy"],
    "Nostalgic": ["nostalgic", "nostalgia", "retro feel"],
    "Uplifting": ["uplifting", "euphoric", "hopeful", "inspiring", "anthemic"],
    "Focused": ["focus", "focused", "concentration", "deep focus"],
    "Dreamy": ["dreamy", "ethereal", "hazy", "floating"],
    "Emotional": ["emotional", "moving", "heartfelt"],
    "Peaceful": ["peaceful", "calm", "serene", "tranquil", "soothing"],
    "Gaming": ["gaming", "game", "games"],
    "Working": ["work", "working", "office"],
    "Studying": ["study", "studying", "study music"],
    "Driving": ["driving", "drive", "road trip", "roadtrip", "car"],
    "Exercising": ["workout", "work out", "gym", "exercise", "exercising", "running", "training", "fitness"],
    "Sleeping": ["sleep", "sleeping", "sleepy", "lullaby", "bedtime"],
    "Relaxing": ["relaxing", "relax", "unwind"],
    "Parties": ["party", "parties", "dance party", "club"],
    "Background listening": ["background", "background music"],
    "Late-night listening": ["late night", "latenight", "night", "nighttime", "midnight", "3am"],
}


def mood_key(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value)
    text = "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold().replace("&", " and ")
    return "".join(re.findall(r"[^\W_]+", text))[:80]


def slugify(name: str) -> str:
    decomposed = unicodedata.normalize("NFKD", name)
    text = "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold()
    return "-".join(re.findall(r"[^\W_]+", text))[:80]


def seed() -> None:
    moods = sa.table(
        "moods",
        sa.column("id", sa.UUID()),
        sa.column("name", sa.String()),
        sa.column("slug", sa.String()),
        sa.column("kind", sa.String()),
        sa.column("description", sa.Text()),
        sa.column("is_system", sa.Boolean()),
        sa.column("position", sa.SmallInteger()),
    )
    aliases = sa.table(
        "mood_aliases",
        sa.column("alias", sa.String()),
        sa.column("mood_id", sa.UUID()),
        sa.column("source", sa.String()),
    )
    ids: dict[str, uuid.UUID] = {}
    rows = []
    for kind, items in (("mood", MOODS), ("activity", ACTIVITIES)):
        for position, (name, description) in enumerate(items):
            ids[name] = uuid.uuid5(_NAMESPACE, slugify(name))
            rows.append({"id": ids[name], "name": name, "slug": slugify(name), "kind": kind,
                         "description": description, "is_system": True, "position": position})  # fmt: skip
    op.bulk_insert(moods, rows)
    seen: set[str] = set()
    alias_rows = []
    for name, spellings in ALIASES.items():
        for spelling in spellings:
            key = mood_key(spelling)
            if key and key not in seen:
                seen.add(key)
                alias_rows.append({"alias": key, "mood_id": ids[name], "source": "system"})
    op.bulk_insert(aliases, alias_rows)
