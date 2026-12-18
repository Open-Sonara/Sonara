"""Storage (58.25): what takes up space, how it grew and how long the space lasts.

The same bytes are shown by kind of data **or** by place, never added together."""

from __future__ import annotations

from typing import Any

from sqlalchemy import case, distinct, func, select, text

from sonara.models import MediaAssetLocation
from sonara.services.insights.infrastructure.sections import Nothing, Page, known
from sonara.services.insights.query import Period
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.schema import Compare

__all__ = ["page"]

SIZES = ("bytes", "library_bytes", "files")
NOT_MEASURED = "Sizes are measured once a day. The first measurement hasn't run yet."
# what the database's tables are about; the first match counts
TABLES = (
    ("lyrics", "Lyrics", ("track_lyrics", "lyrics_%")),
    ("history", "Listening history", ("listening_%", "timemachine_%", "rewind_%", "imported_play_%", "user_track_%")),
    ("metadata", "Songs, albums, artists and what is known about them",
     ("track%", "album%", "artist%", "genre%", "mood%", "release%", "composition%", "recording%", "tag%", "audio_%", "artwork",
      "metadata_%", "external_%", "music_videos", "video_captions", "video_files", "virtual_tracks")),
)  # fmt: skip


def page(ctx: Context, period: Period, compare: Compare | None) -> dict[str, Any]:
    found = Page(ctx, "storage", dataset="storage_days", period=period, compare=compare)
    found.add("now", lambda: _now(found))
    found.add("copies", lambda: _copies(ctx))
    found.add("growth", lambda: _growth(found))
    found.add("capacity", lambda: capacity(ctx))
    found.add("database", lambda: _database(ctx))
    return found.out()


def _now(page: Page) -> dict[str, Any]:
    by = {
        d: page.ask("storage", SIZES, [d], limit=50, other=True)
        for d in ("category", "backend", "provider", "location")
    }
    if not known(by["category"]):
        raise Nothing(NOT_MEASURED)
    return {"measured_on": by["category"]["data_through"], **{f"by_{d}": answer for d, answer in by.items()}}


def _copies(ctx: Context) -> dict[str, Any]:
    """Files that are kept more than once on purpose, and duplicates nobody asked for."""
    from sonara.services.quality import optimize

    copy = MediaAssetLocation
    files, copies, size, unsized = ctx.db.execute(
        select(func.count(distinct(copy.asset_id)), func.count(), func.coalesce(func.sum(copy.size_bytes), 0),
               func.count(case((copy.size_bytes.is_(None), 1))))
        .where(copy.state == "present", copy.role.in_(("secondary", "replica")),
               copy.asset_type.in_(("audio", "video", "artwork")))
    ).one()  # fmt: skip
    report = optimize.report(ctx.db, ctx.user, filters={"kinds": ["duplicate_encodings"]})
    duplicates = report["items"][0]
    return {
        "replicated": {
            "files": files,
            "copies": copies,
            "bytes": int(size or 0),
            "copies_without_size": unsized,
        },
        "duplicates": {
            "groups": duplicates["groups"],
            "files": duplicates["count"],
            "bytes": duplicates["bytes"],
        },
    }


def _growth(page: Page) -> dict[str, Any]:
    total = page.ask("storage_days", [*SIZES, "growth_bytes"], compare=True)
    if not known(total):
        raise Nothing("No sizes were measured in this period.")
    return {
        "total": total,
        "over_time": page.ask("storage_days", [*SIZES, "growth_bytes"], [page.grain]),
        "by_category": page.ask("storage_days", ["growth_bytes"], ["category"]),
        "by_location": page.ask("storage_days", ["growth_bytes"], ["location"], other=True),
    }


def capacity(ctx: Context) -> list[dict[str, Any]]:
    """Every disk and every location with a limit, the fullest first. All of it is estimated but the sizes."""
    from sonara.services.storage import capacity as rooms

    today = ctx.now.date()
    out = []
    for room in rooms.rooms(ctx.db, today=today):
        names = [*room.names, *(["This server's own folders"] if room.own_folders else [])]
        out.append({
            "kind": room.kind, "names": names, "location_ids": room.locations, "limit_bytes": room.limit_bytes,
            "used_bytes": room.used_bytes, "free_bytes": room.free_bytes, "percent": room.percent,
            "growth_per_day": round(room.trend.per_day) if room.trend.per_day is not None else None,
            "measured_days": room.trend.days, "measured_since": room.trend.since, "full_on": room.full_on,
            "note": room.note, "near": room.near(today),
        })  # fmt: skip
    if not out:
        raise Nothing("No disk could be read, and no storage location has a limit.")
    return out


def _database(ctx: Context) -> dict[str, Any]:
    """What the parts of the database take, with their indexes. (The whole is the kind “Database” of the sizes.)"""
    total = ctx.db.scalar(text("SELECT pg_database_size(current_database())")) or 0
    rows = ctx.db.execute(
        text("SELECT relname, pg_total_relation_size(oid) FROM pg_class "
             "WHERE relkind = 'r' AND relnamespace = current_schema()::regnamespace")
    )  # fmt: skip
    parts = dict.fromkeys((key for key, _label, _names in TABLES), 0)
    rest = int(total)
    for name, size in rows:
        key = next((k for k, _label, names in TABLES if any(_like(str(name), n) for n in names)), None)
        if key is not None:
            parts[key] += int(size)
            rest -= int(size)
    labels = {key: label for key, label, _names in TABLES}
    return {
        "bytes": int(total),
        "parts": [*({"key": k, "label": labels[k], "bytes": v} for k, v in parts.items()),
                  {"key": "other", "label": "Everything else", "bytes": max(0, rest)}],
    }  # fmt: skip


def _like(name: str, pattern: str) -> bool:
    return name.startswith(pattern[:-1]) if pattern.endswith("%") else name == pattern
