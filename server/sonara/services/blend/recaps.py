"""Blend Rewind (decisions §10.3, §57.20; builder BX): job kind ``recap`` (key ``recap:<blend id>:<kind>:<period>``).

A recap of a month, a year or all time. The job stores **facts per person** (``blend_recaps.data``: ids and numbers), not
cards: :func:`report` makes the cards when somebody looks, for that viewer, from the people who allow ``statistics`` and
``history`` *now*. So a person who turns ``statistics`` off or leaves is gone from every recap, also from finished ones, and
nothing has to be made again. What they left is also deleted from the stored facts (``withdrawn``).

The cards (``recap_cards``) have Sonara Rewind's shape.

Recaps of a month or year that is over are made by the tick a few hours later (players may still send what was played
offline) and then stay as they are. The running month and year and the lifetime are made again when someone looks and they
are older than :data:`FRESH`.
"""

from __future__ import annotations

import uuid
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import String, cast, func, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utc_iso, utcnow
from sonara.models import Blend, BlendCurated, BlendDiscovery, BlendFeedback, BlendJob, BlendRecap, User
from sonara.services.blend import (
    appearances,
    jobs,
    ledger,
    numbers,
    period,
    plays,
    registry,
    signals,
    taste,
    tick,
)
from sonara.services.blend.period import Period

__all__ = ["build", "fresh", "get", "job_key", "listing", "start", "stored", "strip"]

DATA_VERSION = 1
FRESH = timedelta(hours=6)  # how long an unfinished one is shown before it's made again
SETTLE = timedelta(hours=6)  # how long after its end a month or year is finished
PER_PERSON = 300  # recordings kept per person, the most played ones
FORGOTTEN_AFTER = timedelta(days=60)
FORGOTTEN_PLAYS = 3  # from the Blend, by two people each, makes a shared favorite too


# --- making one --------------------------------------------------------------------------------------------------------


def job_key(blend_id: uuid.UUID, kind: str, period_key: str) -> str:
    return f"recap:{blend_id}:{kind}:{period_key}"


def start(db: Session, blend: Blend, kind: str, period_key: str, **kwargs: Any) -> tuple[BlendJob, bool]:
    """Queue the job for one recap (or find the one that's running)."""
    return jobs.create_or_get(
        db, "recap", blend_id=blend.id, job_key=job_key(blend.id, kind, period_key),
        params={"kind": kind, "period_key": period_key}, **kwargs,
    )  # fmt: skip


@jobs.handler("recap")
def _run(ctx: jobs.JobContext) -> dict[str, Any]:
    kind, key = str(ctx.params["kind"]), str(ctx.params["period_key"])
    ctx.step("reading")
    facts = _facts(ctx.db, ctx.blend, period.recap(ctx.blend, kind, key))
    recap = _save(ctx.db, ctx.lock_blend(), kind, key, facts)
    return {"recap_id": str(recap.id), "kind": kind, "period_key": key}


def build(db: Session, blend: Blend, kind: str, period_key: str) -> BlendRecap:
    """Make (or make again) the Rewind of a ``month`` (``2027-01``), ``year`` (``2027``) or ``lifetime`` (``all``), and send
    ``recap_ready`` when its period is over. Called in a job."""
    return _save(db, blend, kind, period_key, _facts(db, blend, period.recap(blend, kind, period_key)))


def _save(db: Session, blend: Blend, kind: str, period_key: str, facts: dict[str, Any]) -> BlendRecap:
    from sonara.services.blend import withdrawn

    found = period.recap(blend, kind, period_key)
    recap = stored(db, blend, kind, period_key)
    if recap is None:
        recap = BlendRecap(blend_id=blend.id, kind=kind, period_key=period_key)
        db.add(recap)
    recap.data, recap.finalized, recap.generated_at = facts, found.finished, utcnow()
    recap.algorithm_version = registry.ALGORITHM_VERSIONS["recap"]
    db.flush()
    withdrawn.settle_recaps(db, blend)  # somebody may have withdrawn while it was being made
    over = found.finished or (kind == "lifetime" and blend.status == "expired")
    if over and recap.data["members"] and ledger.once(db, blend.id, "recap_ready", f"{kind}:{period_key}"):
        signals.send(db, blend, "recap_ready", recap_id=recap.id, kind=kind, period_key=period_key)
    return recap


def _facts(db: Session, blend: Blend, found: Period) -> dict[str, Any]:
    """What a recap rests on: member ids, track ids, recording keys, days and numbers. No names, no titles."""
    members: dict[str, dict[str, Any]] = {}
    tracks: dict[str, Counter[str]] = defaultdict(Counter)
    for p in plays.for_blend(db, blend, found.start, found.end):
        person = members.setdefault(str(p.member_id), {"plays": 0, "listened_ms": 0})
        person["plays"] += p.plays
        person["listened_ms"] += p.listened_ms
        if p.plays:
            tracks[str(p.member_id)][p.key[2:]] += p.plays
    for member_id, counts in tracks.items():
        members[member_id]["tracks"] = dict(counts.most_common(PER_PERSON))
    shown = {k: s for k, s in appearances.shown(db, blend, found.start, found.end).items() if s.track_id}
    discovered = set(
        db.scalars(
            select(BlendDiscovery.recording_key).where(
                BlendDiscovery.blend_id == blend.id, BlendDiscovery.first_shown_at >= found.start,
                BlendDiscovery.first_shown_at < found.end,
            )
        )
    )  # fmt: skip
    likes = _likes(db, blend, found.end)
    said = {key: sorted(who) for key, who in likes.items() if len(who) >= 2 or key in discovered}
    forgotten = _forgotten(db, blend, found, likes)
    ids = {t for counts in tracks.values() for t in counts}
    return {
        "version": DATA_VERSION,
        "members": members,
        "tracks": {
            str(t): {"artists": [str(a) for a in f.artists], "genres": [str(g) for g in f.genres],
                     "album": str(f.album_id) if f.album_id else None}
            for t, f in numbers.facts(db, [uuid.UUID(t) for t in ids]).items()
        },
        "discovered": sorted(str(s.track_id) for key, s in shown.items() if key in discovered),
        "likes": {str(s.track_id): said[key] for key, s in shown.items() if key in said},
        "brought": {str(s.track_id): len(s.member_ids) for key, s in shown.items() if key in said},
        "shown": len(shown),
        "contributed": _contributed(db, blend, found, shown.values()),
        "forgotten": forgotten,
    }  # fmt: skip


def _likes(db: Session, blend: Blend, end: datetime) -> dict[str, set[str]]:
    """Who likes or loves each recording in this Blend (votes without a name aren't read)."""
    out: dict[str, set[str]] = defaultdict(set)
    rows = db.execute(
        select(BlendFeedback.recording_key, BlendFeedback.member_id).where(
            BlendFeedback.blend_id == blend.id, BlendFeedback.aspect == "reaction",
            BlendFeedback.value.in_(("like", "love")), BlendFeedback.anonymous.is_(False),
            BlendFeedback.updated_at < end,
        )
    )  # fmt: skip
    for key, member_id in rows:
        out[key].add(str(member_id))
    return out


def _contributed(
    db: Session, blend: Blend, found: Period, shown: Iterable[appearances.Shown]
) -> dict[str, dict[str, int]]:
    """Per person who allows ``statistics``: how many recordings in the playlist came from them, and how many they added by
    hand (with their name)."""
    allowed = {m.id for m in taste.allowing(db, blend, "statistics")}
    out: dict[str, dict[str, int]] = {}
    for s in shown:
        for member_id in s.member_ids & allowed:
            out.setdefault(str(member_id), {"tracks": 0, "added": 0})["tracks"] += 1
    rows = db.execute(
        select(BlendCurated.member_id, func.count())
        .where(BlendCurated.blend_id == blend.id, BlendCurated.kind == "added", BlendCurated.hide_name.is_(False),
               BlendCurated.created_at >= found.start, BlendCurated.created_at < found.end)
        .group_by(BlendCurated.member_id)
    )  # fmt: skip
    for adder, n in rows:
        if adder in allowed:
            out.setdefault(str(adder), {"tracks": 0, "added": 0})["added"] = int(n)
    return out


def _forgotten(
    db: Session, blend: Blend, found: Period, likes: Mapping[str, set[str]]
) -> list[dict[str, Any]]:
    """Shared favorites of the time before that nobody has played from the Blend for two months: ``{track, members, plays,
    last_on}``. Only what was played then can be forgotten now."""
    quiet_since = found.end - FORGOTTEN_AFTER
    if found.kind != "lifetime":
        quiet_since = min(found.start, quiet_since)
    if quiet_since <= blend.created_at:
        return []
    since = {p.key for p in plays.for_blend(db, blend, quiet_since, found.end) if p.plays}
    by_key: dict[str, list[plays.BlendPlay]] = defaultdict(list)
    for p in plays.for_blend(db, blend, blend.created_at, quiet_since):
        if p.plays and p.key not in since:
            by_key[p.key].append(p)
    out: list[dict[str, Any]] = []
    for key, rows in by_key.items():
        fans = {str(p.member_id) for p in rows if p.plays >= FORGOTTEN_PLAYS}
        fans |= {str(p.member_id) for p in rows} & likes.get(key, set())
        if len(fans) >= 2:
            last = max(p.last_at for p in rows)
            out.append({"track": key[2:], "members": sorted(fans), "plays": sum(p.plays for p in rows),
                        "last_on": period.day_of(blend, last).isoformat()})  # fmt: skip
    out.sort(key=lambda f: (-len(f["members"]), -f["plays"], f["track"]))
    return out[:20]


def strip(recap: BlendRecap, gone: Mapping[str, set[str]]) -> bool:
    """Take people out of a stored recap for good: ``gone`` has the member ids to remove per part (``members``,
    ``contributed``, ``likes``, ``forgotten``). Returns whether there was anything."""
    data = dict(recap.data or {})
    for name in ("members", "contributed"):
        data[name] = {k: v for k, v in (data.get(name) or {}).items() if k not in gone[name]}
    likes = {k: [m for m in v if m not in gone["likes"]] for k, v in (data.get("likes") or {}).items()}
    data["likes"] = {k: v for k, v in likes.items() if v}
    data["brought"] = {k: n for k, n in (data.get("brought") or {}).items() if k in data["likes"]}
    forgotten = [
        {**f, "members": [m for m in f["members"] if m not in gone["forgotten"]]}
        for f in data.get("forgotten") or []
    ]
    data["forgotten"] = [f for f in forgotten if len(f["members"]) >= 2]
    played = {t for person in data["members"].values() for t in person.get("tracks") or {}}
    data["tracks"] = {t: known for t, known in (data.get("tracks") or {}).items() if t in played}
    if data == recap.data:
        return False
    recap.data = data
    return True


# --- when ------------------------------------------------------------------------------------------------------------


@tick.step("recaps.finish", every=timedelta(hours=1), order=330)
def _finish(db: Session, now: datetime) -> int:
    """Make the recaps of the month and year that ended, in each Blend's own time zone."""
    settled = now - SETTLE
    made = 0
    for kind, back, shape in (
        ("month", func.make_interval(0, 1), "YYYY-MM"),
        ("year", func.make_interval(1), "YYYY"),
    ):
        here = func.date_trunc(kind, func.timezone(Blend.timezone, settled))
        done = (
            select(BlendRecap.id)
            .where(BlendRecap.blend_id == Blend.id, BlendRecap.kind == kind, BlendRecap.finalized.is_(True),
                   BlendRecap.period_key == cast(func.to_char(here - back, shape), String))
            .exists()
        )  # fmt: skip
        blends = db.scalars(
            select(Blend)
            .where(Blend.status.in_(("active", "paused")), Blend.last_generated_at.is_not(None),
                   func.timezone(Blend.timezone, Blend.created_at) < here, ~done)
            .order_by(Blend.id)
            .limit(tick.PER_STEP)
            .with_for_update(skip_locked=True)
        ).all()  # fmt: skip
        for blend in blends:
            over = next((p for p in period.ended(blend, now=settled) if p.kind == kind), None)
            if over is not None:
                made += start(db, blend, kind, over.key, priority=-10)[1]
    return made


@signals.on("archived", order=200)
def _ended(db: Session, blend: Blend, data: signals.Archived) -> None:
    """A Blend that reached its end date gets the recap of its whole life."""
    if data.expired and blend.last_generated_at is not None:
        start(db, blend, "lifetime", "all")


# --- reading ---------------------------------------------------------------------------------------------------------


def stored(db: Session, blend: Blend, kind: str, period_key: str) -> BlendRecap | None:
    return db.scalar(
        select(BlendRecap).where(
            BlendRecap.blend_id == blend.id, BlendRecap.kind == kind, BlendRecap.period_key == period_key
        )
    )


def fresh(recap: BlendRecap, found: Period, *, now: datetime | None = None) -> bool:
    """Whether a stored recap can be shown without making it again."""
    if recap.finalized:
        return True
    return not found.finished and recap.generated_at > (now or utcnow()) - FRESH


def get(
    db: Session, blend: Blend, viewer: User, kind: str, period_key: str
) -> tuple[dict[str, Any] | None, BlendJob | None]:
    """``(report, job)``: what there is, and the job that makes it (again) when there is nothing yet or it's out of date
    (NotFound for a period the Blend didn't exist in)."""
    from sonara.services.blend import recap_cards

    found = period.recap(blend, kind, period_key)
    recap = stored(db, blend, kind, period_key)
    job = None
    if recap is None or not fresh(recap, found):
        job, _ = start(db, blend, kind, period_key, origin="user", actor_id=viewer.id)
    return recap_cards.report(db, blend, recap, viewer, found) if recap is not None else None, job


def listing(db: Session, blend: Blend) -> list[dict[str, Any]]:
    """Every recap there is or can be made now, the latest first and all time at the end: ``{kind, period_key, label,
    first_day, last_day, finished, generated_at, plays, listened_ms}`` (numbers of the people who allow them now)."""
    now = utcnow()
    allowed = {str(m.id) for m in taste.allowing(db, blend, "history", "statistics")}
    rows = {
        (row[0], row[1]): (row[2], row[3])
        for row in db.execute(
            select(BlendRecap.kind, BlendRecap.period_key, BlendRecap.generated_at,
                   BlendRecap.data["members"]).where(BlendRecap.blend_id == blend.id)
        )
    }  # fmt: skip
    today = period.day_of(blend, now)
    wanted = {("lifetime", "all"), ("month", period.month_key(today)), ("year", f"{today.year:04d}"), *rows}
    out = []
    for kind, key in wanted:
        found = period.known(blend, kind, key, now=now)
        if found is None:
            continue
        generated_at, members = rows.get((kind, key), (None, {}))
        theirs = [v for k, v in (members or {}).items() if k in allowed]
        out.append({
            "kind": kind, "period_key": key, "label": found.label, "first_day": found.first_day.isoformat(),
            "last_day": found.last_day.isoformat(), "finished": found.finished,
            "generated_at": utc_iso(generated_at), "plays": sum(v["plays"] for v in theirs),
            "listened_ms": sum(v["listened_ms"] for v in theirs),
        })  # fmt: skip
    out.sort(key=lambda r: (r["kind"] != "lifetime", r["last_day"], r["kind"] == "month"), reverse=True)
    return out
