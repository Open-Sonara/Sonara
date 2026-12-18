"""How complete and consistent the library's metadata is (spec 58.23).

**The score** is the share of what a track should have that is settled, over all tracks that can be played:

    sum over the parts of  weight x tracks where it's settled  /  sum over the parts of  weight x tracks it applies to

The weights are in ``checks.py`` (together 100) and every answer shows them with the numbers behind them. A part that
depends on something turned off on this server is left out of both sums, with its reason: nobody should lose points for a
service they don't want. Settled means there, or decided by a person (locked, also when empty).

**Everything else** (contradictions, unconfirmed relationships, duplicates, files) is counted beside the score, not in it:
they say what to look at, not how much is there.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from sqlalchemy import Integer, case, func, literal, select, union_all
from sqlalchemy.orm import Session

from sonara.models import Track
from sonara.services.insights import registry
from sonara.services.insights.library import checks, repairs
from sonara.services.insights.library.checks import PARTS, Check, Reader
from sonara.services.insights.registry import Definition

__all__ = ["LEFT_OUT", "VERSION", "count", "left_out", "score"]

VERSION = 1  # raise it when the same library would get another score: two versions are never compared

# parts that can't be filled while something is off: the switch, and why it isn't counted
LEFT_OUT = {
    "identifier": ("musicbrainz", "Looking up metadata on MusicBrainz is turned off."),
    "lyrics": ("lyrics", "Looking up lyrics is turned off."),
    "fingerprint": ("fingerprints", "Audio analysis is turned off, or this server can't make fingerprints."),
    "analysis": ("analysis", "Audio analysis is turned off, or this server can't analyze audio."),
}

registry.define(
    Definition("completeness", "Completeness", "score",
               "What tracks should have and have, of 100 points: genre and ISRC or MusicBrainz ID 15 each; artist, album, "
               "cover, release year, lyrics (or instrumental), fingerprint and audio analysis 10 each. A field somebody "
               "locked counts as settled, also when it's empty.",
               "Parts this server has turned off are left out of the calculation.", group="library"),
    Definition("complete_tracks", "Complete tracks", "count", "Tracks where every counted part is settled.",
               group="library"),
)  # fmt: skip


def left_out(db: Session) -> dict[str, str]:
    """The parts that aren't counted on this server, each with the reason."""
    on = repairs.switches(db)
    return {key: reason for key, (switch, reason) in LEFT_OUT.items() if not getattr(on, switch)}


def score(parts: Iterable[dict[str, Any]]) -> float | None:
    """0 to 100; None without a track or without a counted part."""
    counted = [p for p in parts if p["counted"]]
    of = sum(p["weight"] * p["of"] for p in counted)
    return round(100 * sum(p["weight"] * p["settled"] for p in counted) / of, 1) if of else None


def count(reader: Reader, *, progress: Callable[[float], None] | None = None) -> dict[str, Any]:
    """Every library check that isn't about quality, and the score. ``progress`` gets 0 to 100 (a job commits there, so nothing else may be open)."""
    skipped = left_out(reader.db)
    missing, with_file, total, incomplete = _parts(reader, [c for c in PARTS if c.key not in skipped])
    parts = []
    for check in PARTS:
        of = with_file if check.applies is not None else total
        parts.append({"key": check.key, "weight": check.weight, "counted": check.key not in skipped, "of": of,
                      "settled": of - missing[check.key]})  # fmt: skip
    others = [
        c for c in checks.library_checks() if not c.weight and c.group != "quality"
    ]  # quality.py has those
    found = dict(missing)
    for n, check in enumerate(others):
        if progress is not None:
            progress(100 * n / len(others))
        found[check.key] = _count(reader, check)
    return {"version": VERSION, "tracks": total, "complete": total - incomplete, "score": score(parts), "parts": parts,
            "checks": found, "same_artists": len(reader.duplicate_artists),
            "same_albums": len(reader.duplicate_albums)}  # fmt: skip


def _count(reader: Reader, check: Check) -> int:
    return int(reader.db.scalar(select(func.count(Track.id)).where(checks.condition(reader, check))) or 0)


def _parts(reader: Reader, counted: list[Check]) -> tuple[dict[str, int], int, int, int]:
    """Per part the tracks that lack it, then the tracks with a file, all tracks, and those that lack a counted part.
    One statement: each part is an anti-join of its own, and what they find is added up."""
    db = reader.db
    total, with_file = db.execute(select(func.count(Track.id), func.count(Track.primary_audio_file_id))
                                  .where(Track.available.is_(True))).one()  # fmt: skip
    lacking = union_all(*(
        select(Track.id.label("id"), literal(n, Integer).label("part")).where(checks.condition(reader, check))
        for n, check in enumerate(PARTS)
    )).subquery()  # fmt: skip
    of_track = select(
        func.bit_or(literal(1).op("<<")(lacking.c.part)).label("parts")
    ).group_by(lacking.c.id).subquery()  # fmt: skip
    bits = [of_track.c.parts.op("&")(1 << n) != 0 for n in range(len(PARTS))]
    wanted = sum(1 << n for n, check in enumerate(PARTS) if check in counted)
    row = db.execute(select(
        *(func.count(case((bit, 1))) for bit in bits), func.count(case((of_track.c.parts.op("&")(wanted) != 0, 1))),
    ).select_from(of_track)).one()  # fmt: skip
    *each, incomplete = (int(n) for n in row)
    return {c.key: n for c, n in zip(PARTS, each, strict=True)}, int(with_file), int(total), incomplete
