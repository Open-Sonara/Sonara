"""Rankings (spec 58.6): anything a play has, in any of nine orders, with the change of rank since the earlier period.

Each is one question of the dataset ``listening``, so it can be drawn, saved and exported like any other. Both periods are
counted with what the library says today: a corrected credit moves plays in both, and no rank changes because of it.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sonara.core.errors import NotFound, ValidationFailed
from sonara.services.insights.listening import asking
from sonara.services.insights.listening.asking import Asked, Page
from sonara.services.insights.listening.measures import METRICS
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.schema import MAX_METRICS

__all__ = ["KINDS", "ORDERS", "kinds", "orders", "ranking"]


# By the name they have in an address: the dimension, and what the list is called
KINDS: dict[str, tuple[str, str]] = {
    "tracks": ("track", "Tracks"),
    "artists": ("artist", "Artists"),
    "albums": ("album", "Albums"),
    "genres": ("genre", "Genres"),
    "subgenres": ("subgenre", "Subgenres"),
    "playlists": ("playlist", "Playlists"),
    "collections": ("collection", "Collections"),
    "labels": ("label", "Record labels"),
    "featured_artists": ("featured_artist", "Featured artists"),
    "producers": ("producer", "Producers"),
    "composers": ("composer", "Composers"),
    "songwriters": ("songwriter", "Songwriters"),
    "remixers": ("remixer", "Remixers"),
    "works": ("work", "Songs in all their versions"),
    "release_years": ("release_year", "Release years"),
    "decades": ("decade", "Decades"),
    "languages": ("language", "Languages"),
    "versions": ("version_type", "Recording versions"),
    "moods": ("mood", "Moods"),
}

# What they can be put in order by. Rates with very little behind them come after all the others (``measures.FEW``).
ORDERS = ("plays", "listened_ms", "active_days", "completion_rate", "replay_rate", "recent_plays", "rating", "consistency",
          "skips")  # fmt: skip
_BESIDE = ("plays", "listened_ms", "completion_rate")  # what a row says besides what decided its place


def kinds() -> list[dict[str, str]]:
    return [{"id": key, "label": label} for key, (_, label) in KINDS.items()]


def orders() -> list[dict[str, Any]]:
    known = {m.key: m for m in METRICS}
    return [{"id": key, "label": known[key].label, "unit": known[key].unit, "definition": known[key].explained_by()}
            for key in ORDERS]  # fmt: skip


def ranking(ctx: Context, asked: Asked, kind: str, *, order: str = "plays", limit: int = 50, offset: int = 0,
            metrics: tuple[str, ...] = ()) -> dict[str, Any]:  # fmt: skip
    """One ranking. ``metrics``: what else each row says (default: plays, listening time and how much was heard to the
    end)."""
    found = KINDS.get(kind)
    if found is None:
        raise NotFound(f"There is no ranking of {kind!r}. There are {', '.join(KINDS)}.")
    if order not in ORDERS:
        raise ValidationFailed({"order": [f"there are {', '.join(ORDERS)}"]})
    dimension, label = found
    columns = tuple(dict.fromkeys((order, *(metrics or _BESIDE))))
    if len(columns) > MAX_METRICS:
        raise ValidationFailed({"metrics": [f"at most {MAX_METRICS}, with the order's"]})

    def build(page: Page) -> Mapping[str, Any]:
        result = page.ask(
            page.question(columns, [dimension], sort=((order, "desc"),), limit=limit, offset=offset)
        )
        total = result["total_rows"]
        after = offset + limit
        return {
            "kind": kind, "label": label, "order": order, "kinds": kinds(), "orders": orders(), "answer": result,
            "next_offset": after if total is not None and after < total else None, "request": page.request(),
        }  # fmt: skip

    return asking.answer(ctx, "ranking", asked, build, also=(kind, columns, limit, offset))
