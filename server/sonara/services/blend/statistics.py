"""Numbers about a Blend (decisions §10.1; builder BX): what was played from it, and what each person has to do with it.

Read when asked, from the Blend's own plays (``plays``), never from anyone's whole history, and only about people who allow
``statistics`` now. A list of tracks leaves out people who don't share ``tracks``, artists and genres those who don't share
``artists`` or ``genres``; their plays still count in the totals. Anonymous votes aren't counted at all: a number that
moves the moment somebody vetoes would tell on them.

Numbers about the group as a whole (``group``, Phase 43) are in ``group_statistics``: they need three people.

What modules add (``modules``) was asked for by the daily job and is read here like everything else (``module_cards``).
"""

from __future__ import annotations

import uuid
from collections import Counter, defaultdict
from collections.abc import Iterable
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.models import Blend, BlendCurated, BlendFeedback, User
from sonara.schemas.library import artwork_url
from sonara.services.blend import (
    config,
    feedback,
    generate,
    group_statistics,
    items,
    module_cards,
    naming,
    numbers,
    plays,
    reasons,
    taste,
)
from sonara.services.blend.naming import People
from sonara.services.blend.period import Period
from sonara.services.blend.plays import BlendPlay
from sonara.services.timemachine import keys

__all__ = ["NOTE", "counted", "most_played", "of_blend", "rows_for", "shares"]

NOTE = "Plays from Subsonic apps aren't included: they don't say where a play started."
TOP_ARTISTS = 10
TOP_GENRES = 10


def counted(db: Session, blend: Blend, people: People) -> dict[str, int]:
    """``{participants, of}``: whose numbers are in it, of everyone who takes part (guests play nothing here)."""
    of = [p for p in people.present.values() if p.role != "viewer"]
    counts = [m for m in taste.allowing(db, blend, "history", "statistics") if m.user_id is not None]
    return {"participants": len(counts), "of": len(of)}


def rows_for(people: People, found: Iterable[BlendPlay], *switches: str) -> list[BlendPlay]:
    """The plays of people who also allow ``switches`` now."""
    rows = list(found)
    allowed = set(numbers.sharing(people, {p.member_id for p in rows}, *switches))
    return [p for p in rows if p.member_id in allowed]


def most_played(rows: Iterable[BlendPlay]) -> list[tuple[str, int, int]]:
    """``(recording key, plays, people)``, the most played first (equal ones: by more people, then the latest)."""
    total: Counter[str] = Counter()
    who: dict[str, set[uuid.UUID]] = defaultdict(set)
    last: dict[str, float] = {}
    for p in rows:
        if p.plays:
            total[p.key] += p.plays
            who[p.key].add(p.member_id)
            last[p.key] = max(last.get(p.key, 0.0), p.last_at.timestamp())
    return [(k, total[k], len(who[k])) for k in sorted(total, key=lambda k: (-total[k], -len(who[k]), -last[k], k))]  # fmt: skip


def shares(db: Session, blend: Blend, people: People) -> dict[uuid.UUID, float]:
    """How much of the playlist as it stands comes from each person, 0 to 1 (a track two people stand behind counts half for
    each). Only people who allow ``statistics`` and what the track's reason rests on."""
    entries = generate.current(db, blend)
    out: dict[uuid.UUID, float] = defaultdict(float)
    for entry in entries:
        behind = _behind(people, entry.reason, entry.sources or {})
        for member_id in numbers.sharing(people, behind, "statistics"):
            out[member_id] += 1 / len(behind)
    return {i: value / len(entries) for i, value in out.items()} if entries else {}


def _behind(people: People, reason: str, sources: dict[str, Any]) -> list[uuid.UUID]:
    """Whose taste (or hand) a track comes from, as far as they still share what says so."""
    found = []
    for raw in sources.get("members") or []:
        try:
            found.append(uuid.UUID(str(raw)))
        except ValueError:
            continue
    if reason in reasons.BY_HAND:
        return [] if sources.get("hide_name") else numbers.sharing(people, found)
    return numbers.sharing(people, found, *reasons.NEEDS_SWITCHES.get(reason, ()))


def _added(db: Session, blend: Blend, period: Period) -> Counter[uuid.UUID]:
    """Tracks added by hand with their name on it."""
    rows = db.execute(
        select(BlendCurated.member_id, func.count())
        .where(BlendCurated.blend_id == blend.id, BlendCurated.kind == "added", BlendCurated.hide_name.is_(False),
               BlendCurated.member_id.is_not(None), BlendCurated.created_at >= period.start,
               BlendCurated.created_at < period.end)
        .group_by(BlendCurated.member_id)
    )  # fmt: skip
    return Counter({member_id: int(n) for member_id, n in rows if member_id is not None})


def _votes(db: Session, blend: Blend, period: Period) -> Counter[tuple[uuid.UUID, str]]:
    """Likes and dislikes people gave with their name."""
    rows = db.execute(
        select(BlendFeedback.member_id, BlendFeedback.value, func.count())
        .where(feedback.counting(blend.id, "reaction", named=True), BlendFeedback.updated_at >= period.start,
               BlendFeedback.updated_at < period.end)
        .group_by(BlendFeedback.member_id, BlendFeedback.value)
    )  # fmt: skip
    return Counter({(row[0], row[1]): int(row[2]) for row in rows})


def of_blend(db: Session, blend: Blend, viewer: User, period: Period, *, limit: int = 20) -> dict[str, Any]:
    """``GET /blends/{id}/statistics`` for one viewer."""
    people = naming.people(db, blend, viewer)
    found = plays.for_blend(db, blend, period.start, period.end)
    plays_of: Counter[uuid.UUID] = Counter()
    listened: Counter[uuid.UUID] = Counter()
    for p in found:
        plays_of[p.member_id] += p.plays
        listened[p.member_id] += p.listened_ms
    total = sum(plays_of.values())
    votes, added, share = _votes(db, blend, period), _added(db, blend, period), shares(db, blend, people)
    per_person: dict[uuid.UUID, dict[str, int | float | None]] = {}
    for member in taste.allowing(db, blend, "statistics"):
        if member.user_id is None:
            continue
        i = member.id
        listens = config.Sharing.read(member.sharing).on("history")
        if not listens and not people.present[i].you:
            continue  # "0 plays" would be wrong, "unknown" would tell what they turned off
        per_person[i] = {
            "plays": plays_of[i] if listens else None,
            "listened_ms": listened[i] if listens else None,
            "playlist_share": round(share.get(i, 0.0), 4),
            "added": added[i],
            "votes": sum(n for (who, _), n in votes.items() if who == i),
        }
    rows, others = numbers.by_person(people, per_person)
    allowed = set(per_person)
    tracks = most_played(rows_for(people, found, "tracks"))
    return {
        "period": period.out(),
        "counted": counted(db, blend, people),
        "totals": {
            "plays": total,
            "listened_ms": sum(listened.values()),
            "recordings": len({p.key for p in found if p.plays}),
            "listeners": sum(1 for n in plays_of.values() if n),
            "added": sum(n for i, n in added.items() if i in allowed),
            "likes": sum(n for (i, value), n in votes.items() if i in allowed and value in ("like", "love")),
            "dislikes": sum(n for (i, value), n in votes.items() if i in allowed and value == "dislike"),
        },
        "most_played": _tracks(db, blend, viewer, people, tracks[:limit]),
        "artists": _artists(db, viewer, rows_for(people, found, "artists")),
        "genres": _genres(db, rows_for(people, found, "genres")),
        "months": [
            {"month": m.key, "plays": m.plays, "listened_ms": m.listened_ms}
            for m in plays.months(db, blend, period.start, period.end)
        ],
        "people": rows,
        "others": others,
        "group": group_statistics.of_group(db, blend, people, period, found, share),
        "modules": module_cards.listing(db, blend, people),
        "note": NOTE,
    }


def _tracks(
    db: Session, blend: Blend, viewer: User, people: People, top: list[tuple[str, int, int]]
) -> dict[str, Any]:
    """``{items, hidden}``: the tracks of a ranking as the viewer may see them, each with its numbers."""
    rows = [items.EntryRow(key, data={"plays": n, "listeners": listeners}) for key, n, listeners in top]
    resolved = items.resolve(db, viewer, blend, rows, people=people)
    return {"items": [{**item.out(), **item.data} for item in resolved.items], "hidden": resolved.hidden}


def _artists(db: Session, viewer: User, rows: list[BlendPlay]) -> list[dict[str, Any]]:
    known = numbers.facts(db, numbers.track_ids(p.key for p in rows))
    total: Counter[uuid.UUID] = Counter()
    who: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    for p in rows:
        track = keys.track_id(p.key)
        for artist in known[track].artists if track in known and p.plays else ():
            total[artist] += p.plays
            who[artist].add(p.member_id)
    ranked = sorted(total, key=lambda a: (-total[a], -len(who[a]), str(a)))[: TOP_ARTISTS * 3]
    cards = numbers.artist_cards(db, viewer, ranked)
    out: list[dict[str, Any]] = []
    for artist in ranked:
        if artist in cards and len(out) < TOP_ARTISTS:
            card = cards[artist]
            picture = uuid.UUID(card["artwork_id"]) if card["artwork_id"] else None
            out.append({"id": card["id"], "name": card["name"], "artwork_url": artwork_url(picture),
                        "plays": total[artist], "listeners": len(who[artist])})  # fmt: skip
    return out


def _genres(db: Session, rows: list[BlendPlay]) -> list[dict[str, Any]]:
    """Each genre's part of the plays whose genre is known (a track counts for each of its genres)."""
    known = numbers.facts(db, numbers.track_ids(p.key for p in rows))
    total: Counter[uuid.UUID] = Counter()
    who: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    with_genre = 0
    for p in rows:
        track = keys.track_id(p.key)
        genres = known[track].genres if track in known else ()
        with_genre += p.plays if genres else 0
        for genre in genres if p.plays else ():
            total[genre] += p.plays
            who[genre].add(p.member_id)
    ranked = sorted(total, key=lambda g: (-total[g], str(g)))[:TOP_GENRES]
    names = numbers.genre_names(db, ranked)
    return [
        {"id": str(g), "name": names[g], "plays": total[g], "listeners": len(who[g]),
         "share": round(total[g] / with_genre, 4)}
        for g in ranked
        if g in names
    ]  # fmt: skip
