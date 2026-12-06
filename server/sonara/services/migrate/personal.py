"""Favorites, ratings, follows and tags (builder ML; decisions §8, spec §54.21): bulk writers without per-row hooks,
one ``mark_dirty``/workspace refresh per user at the end, source timestamps kept, every created row journaled.

Contract: ratings convert per source scale to Sonara's 1-5 (half up; 0/unrated → no row; originals kept in mapping
details; album/artist ratings reported unsupported; a rating never becomes a favorite unless the plan's
``favorite_from_rating_at_least`` is set); follows are cap-aware (rows past the cap become ``over_limit`` review
items); tags need ``migration.manage`` (library-wide). ML registers ``favorites``, ``ratings``, ``follows`` and
``tags``.
"""

from __future__ import annotations

from typing import Any

from sonara.services.migrate.base import not_built
from sonara.services.migrate.engine import BatchResult, StageContext


def write_favorites(ctx: StageContext, records: list[Any]) -> BatchResult:
    not_built("Migrating favorites")


def write_ratings(ctx: StageContext, records: list[Any]) -> BatchResult:
    not_built("Migrating ratings")


def write_follows(ctx: StageContext, records: list[Any]) -> BatchResult:
    not_built("Migrating followed artists")


def write_tags(ctx: StageContext, records: list[Any]) -> BatchResult:
    not_built("Migrating tags")


def convert_rating(value: float, scale_min: float, scale_max: float) -> int | None:
    """A source rating on its scale as Sonara's 1-5 stars (None: unrated)."""
    not_built("Rating conversion")


__all__ = ["convert_rating", "write_favorites", "write_follows", "write_ratings", "write_tags"]
