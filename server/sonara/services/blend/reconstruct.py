"""Reconstructing music from the time before a Blend, or before its oldest playlist (decisions §10.5, §57.21; builder BX): job
kind ``reconstruct``.

A reconstruction is made from what the people in the Blend listened to in a period, read through Time Machine
(``timemachine.history``), one person after the other. It is **never** presented as a playlist that existed: the
snapshot has the kind ``reconstructed``, was never current, and carries :data:`NOTE`.

Read are people who allow ``history``, ``historical`` and ``tracks``, from their start day on if they chose one, without
what they excluded from Time Machine and without their private sessions (unless they allow those). For people with Time
Machine off only the last 12 months are known. The snapshot says how many people's listening covers the period;
nothing is filled in for the others.

:data:`FOCUSES` say what to look for. A track counts as a favorite of the period when it was played often enough for its
length and not mostly skipped.
"""

from __future__ import annotations

import re
import uuid
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Artist,
    Blend,
    BlendEntry,
    BlendJob,
    BlendMember,
    BlendSnapshot,
    ExternalRecording,
    Track,
    TrackArtist,
    User,
)
from sonara.services import imported_history, private_sessions
from sonara.services.blend import config, jobs, registry, signals, taste
from sonara.services.blend.period import day_of
from sonara.services.blend.taste.document import YEAR_DAYS
from sonara.services.timemachine import config as tm_config
from sonara.services.timemachine import coverage, history, keys, periods, preferences
from sonara.services.timemachine.history import HistoryScope, RecordingRow

__all__ = ["FOCUSES", "NOTE", "Span", "coverage_out", "run", "settle", "span", "start"]

NOTE = "Reconstructed from listening history, not a past playlist"
Label = registry.Label
FOCUSES: dict[str, Label] = {
    "shared": Label("Shared favorites", "What at least two of you played a lot."),
    "enjoyed": Label("Music you enjoyed", "What you shared first, then everyone's own favorites in turns."),
    "together": Label("Songs you have in common", "Everything at least two of you played."),
    "forgotten": Label("Forgotten favorites", "What you shared then and nobody has played for six months."),
}
BY_TWO = ("shared", "together", "forgotten")  # focuses that are about at least two people
CALENDAR = ("day", "week", "month", "season", "year", "decade", "range", "ago")
CREATED_DAYS = 30  # "when this Blend was created" goes this far in both directions
QUIET_DAYS = 182
A_LOT = 5  # plays from which on "played this a lot" is true
KEPT = 10  # reconstructions kept per Blend
READ = 5000  # recordings looked at per person, the most played ones

_MONTHS_AGO = re.compile(r"ago:([0-9]{1,3})m")


# --- when -----------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Span:
    """The days a reconstruction is about, with a label for everyone ("Summer 2025")."""

    spec: str
    kind: str
    label: str
    first_day: date
    last_day: date

    @property
    def days(self) -> int:
        return (self.last_day - self.first_day).days + 1

    def out(self) -> dict[str, Any]:
        return {"spec": self.spec, "kind": self.kind, "label": self.label, "first_day": self.first_day.isoformat(),
                "last_day": self.last_day.isoformat()}  # fmt: skip

    @classmethod
    def read(cls, data: Mapping[str, Any]) -> Span:
        return cls(str(data["spec"]), str(data["kind"]), str(data["label"]), date.fromisoformat(data["first_day"]),
                   date.fromisoformat(data["last_day"]))  # fmt: skip


def _invalid(message: str) -> ValidationFailed:
    return ValidationFailed({"period": [message]})


def span(blend: Blend, spec: str, *, today: date | None = None, hemisphere: str = "north") -> Span:
    """``created`` (around the day the Blend was made), ``ago:6m`` (that month) or one of Time Machine's calendar periods
    (``summer``, ``year:2019``…). What only means something for one person (listening eras, the first year) is refused,
    and so is the future (ValidationFailed)."""
    today = today or day_of(blend, utcnow())
    text = spec.strip().lower()
    if text == "created":
        day = day_of(blend, blend.created_at)
        first, last = day - timedelta(days=CREATED_DAYS), min(day + timedelta(days=CREATED_DAYS), today)
        return Span("created", "range", "When this Blend was created", first, max(first, last))
    if found := _MONTHS_AGO.fullmatch(text):
        months = int(found[1])
        total = today.year * 12 + today.month - 1 - months
        if months < 1 or total < periods.MIN_YEAR * 12:
            raise _invalid("say how many months, like ago:6m")
        month = periods.parse(f"month:{total // 12:04d}-{total % 12 + 1:02d}", today=today)
        ago = "A month ago" if months == 1 else f"{months} months ago"
        return Span(text, "month", f"{ago}: {month.label}", month.start_day, month.end_day)
    if text.partition(":")[0] in periods.KINDS and text.partition(":")[0] not in CALENDAR:
        raise _invalid(
            "this only means something for one person; pick days, a month, a season, a year or a range"
        )
    period = periods.parse(spec, today=today, hemisphere=hemisphere)
    if period.start_day > today:
        raise _invalid("that hasn't happened yet")
    return Span(period.spec, period.kind, period.label, period.start_day, min(period.end_day, today))


def start(
    db: Session, blend: Blend, spec: str, focus: str, limit: int, *, user: User
) -> tuple[BlendJob, bool]:  # fmt: skip
    """Queue a reconstruction (or find the one that's running for the same thing)."""
    found = span(blend, spec, hemisphere=preferences.get(db, user).hemisphere)
    today = day_of(blend, utcnow())
    if focus == "forgotten" and found.last_day > today - timedelta(days=QUIET_DAYS):
        raise _invalid("nothing from the last six months is forgotten yet; pick an earlier time")
    key = f"reconstruct:{blend.id}:{found.first_day}:{found.last_day}:{focus}:{limit}"
    return jobs.create_or_get(
        db, "reconstruct", blend_id=blend.id, job_key=key, origin="user", actor_id=user.id,
        params={"period": found.out(), "focus": focus, "limit": limit},
    )  # fmt: skip


# --- listening --------------------------------------------------------------------------------------------------------


@dataclass
class _Heard:
    """What one person played in the period. ``state``: ``sufficient``, ``partial`` or ``none``; ``limited``: only the last
    12 months are known."""

    state: str = "none"
    limited: bool = False
    rows: dict[str, RecordingRow] = field(default_factory=dict)
    scope: HistoryScope | None = None
    from_day: date | None = None

    def favorites(self, least: int) -> dict[str, int]:
        return {k: r.plays for k, r in self.rows.items() if r.plays >= least and r.skipped <= r.plays}


def _least(days: int) -> int:
    """How many plays make a favorite of a period that long."""
    return 1 if days <= 2 else 2 if days <= 62 else 3


def _scope(db: Session, user: User) -> HistoryScope:
    """Time Machine's view of one person's history, with imported plays only if they also let recommendations use them."""
    sc = history.scope(db, user, ensure=False)
    if sc.sources.imported and not imported_history.get(db, user).includes("recommendations"):
        sc = replace(sc, sources=replace(sc.sources, imported=False))
    return sc


def _plays(
    db: Session, sc: HistoryScope, member: BlendMember, first: date, last: date, *, only: list[str] | None = None
) -> dict[str, RecordingRow]:  # fmt: skip
    """Per recording key, without private sessions unless the person allows them."""
    rows = {r.key: r for r in history.recordings(db, sc, first, last, limit=READ, keys=only)}
    if not config.Sharing.read(member.sharing).on("private_sessions") and private_sessions.any_between(
        db, sc.user_id, first, last
    ):
        for p in private_sessions.plays(db, sc.user_id, sc.tz, first, last):
            if p.key in rows and sc.sources.allows(p.source) and not sc.exclusions.covers(p.day, p.day):
                rows[p.key].plays -= p.plays
                rows[p.key].skipped -= p.skipped
    return {k: r for k, r in rows.items() if r.plays > 0}


def _listen(db: Session, member: BlendMember, user: User, found: Span) -> _Heard:
    """One person's plays of the period, as far as they may be read."""
    sc = _scope(db, user)
    known = preferences.enabled_for(db, user) and tm_config.enabled(db)
    first = max(found.first_day, member.history_from or found.first_day)
    if not known:
        first = max(first, sc.today - timedelta(days=YEAR_DAYS))
    last = min(found.last_day, sc.today)
    heard = _Heard(limited=not known and first > found.first_day, scope=sc, from_day=first)
    if first > last:
        return heard
    asked = periods.Period(f"range:{first}..{last}", "range", first, last, found.label, "range")
    state = str(coverage.for_period(db, sc, asked)["state"])
    heard.rows = _plays(db, sc, member, first, last)
    if not heard.rows or state not in ("sufficient", "partial"):
        heard.rows = {}
        return heard
    heard.state = "partial" if first > found.first_day else state
    return heard


# --- choosing --------------------------------------------------------------------------------------------------------


@dataclass
class _Pick:
    key: str
    members: list[uuid.UUID]
    pool: str  # shared | own


def _shared(heard: Mapping[uuid.UUID, _Heard], least: int) -> list[_Pick]:
    """What two or more people played at least so often, what they have most in common first: by more people, then by how
    much the one who played it least did."""
    who: dict[str, dict[uuid.UUID, int]] = defaultdict(dict)
    for member_id, h in heard.items():
        for key, n in h.favorites(least).items():
            who[key][member_id] = n
    found = {k: plays for k, plays in who.items() if len(plays) >= 2}
    order = sorted(found, key=lambda k: (-len(found[k]), -min(found[k].values()), -sum(found[k].values()), k))
    return [_Pick(k, sorted(found[k], key=str), "shared") for k in order]


def _choose(heard: Mapping[uuid.UUID, _Heard], focus: str, least: int, limit: int) -> list[_Pick]:
    picks = _shared(heard, 1 if focus == "together" else least)
    if focus != "enjoyed" or len(picks) >= limit:
        return picks
    used = {p.key for p in picks}
    own = {
        i: iter(sorted(h.favorites(least).items(), key=lambda row: (-row[1], row[0])))
        for i, h in sorted(heard.items(), key=lambda row: str(row[0]))
    }
    while own and len(picks) < limit:
        for member_id in list(own):
            key = next((k for k, _ in own[member_id] if k not in used), None)
            if key is None:
                del own[member_id]
            elif len(picks) < limit:
                used.add(key)
                picks.append(_Pick(key, [member_id], "own"))
    return picks


def _without_played_lately(
    db: Session, blend: Blend, heard: Mapping[uuid.UUID, _Heard], picks: list[_Pick]
) -> list[_Pick]:
    """Leave out what any of them has played in the last six months."""
    since = day_of(blend, utcnow()) - timedelta(days=QUIET_DAYS)
    lately: set[str] = set()
    wanted = [p.key for p in picks]
    for h in heard.values():
        if h.scope is not None and wanted:
            lately |= {r.key for r in history.recordings(db, h.scope, since, h.scope.today, keys=wanted)}
    return [p for p in picks if p.key not in lately]


def _years(
    db: Session, found: Span, members: Mapping[uuid.UUID, BlendMember], heard: Mapping[uuid.UUID, _Heard],
    picks: list[_Pick],
) -> dict[str, tuple[int, bool]]:  # fmt: skip
    """``{key: (year, a lot)}``: the year the people a track comes from played it most, and whether each of them played it
    a lot then."""
    plays: dict[str, dict[int, Counter[uuid.UUID]]] = defaultdict(lambda: defaultdict(Counter))
    wanted: dict[uuid.UUID, list[str]] = defaultdict(list)
    for p in picks:
        for member_id in p.members:
            wanted[member_id].append(p.key)
    single = found.first_day.year == found.last_day.year
    for member_id, mine in wanted.items():
        h = heard[member_id]
        if h.scope is None or h.from_day is None:
            continue
        for year in range(h.from_day.year, found.last_day.year + 1):
            if single:
                rows: Mapping[str, RecordingRow] = h.rows
            else:
                first, last = max(h.from_day, date(year, 1, 1)), min(found.last_day, date(year, 12, 31))
                rows = _plays(db, h.scope, members[member_id], first, last, only=mine)
            for key in mine:
                if key in rows:
                    plays[key][year][member_id] += rows[key].plays
    out = {}
    for p in picks:
        by_year = plays.get(p.key)
        if by_year:
            year = max(by_year, key=lambda y: (sum(by_year[y].values()), y))
            out[p.key] = (year, all(by_year[year][m] >= A_LOT for m in p.members))
    return out


# --- the job ----------------------------------------------------------------------------------------------------------


def _readable(db: Session, blend: Blend) -> dict[uuid.UUID, BlendMember]:
    """Whose earlier listening may be read now (guests have none here)."""
    return {
        m.id: m for m in taste.allowing(db, blend, "history", "historical", "tracks") if m.user_id is not None
    }


@jobs.handler("reconstruct")
def run(ctx: jobs.JobContext) -> dict[str, Any]:
    db, found = ctx.db, Span.read(ctx.params["period"])
    focus, limit = str(ctx.params["focus"]), int(ctx.params["limit"])
    least = _least(found.days)
    ctx.step("listening")
    ids = list(_readable(db, ctx.blend))
    heard: dict[uuid.UUID, _Heard] = {}
    for n, member_id in enumerate(ids, start=1):
        member = _readable(db, ctx.blend).get(member_id)
        user = db.get(User, member.user_id) if member is not None else None
        if member is not None and user is not None:
            with ctx.as_person(user):
                heard[member_id] = _listen(db, member, user, found)
        ctx.checkpoint(percent=round(90 * n / len(ids)))
    blend = ctx.lock_blend()
    members = _readable(db, blend)
    heard = {i: h for i, h in heard.items() if i in members}  # whoever withdrew in the meantime isn't in it
    known = {i: h for i, h in heard.items() if h.rows}
    if not known:
        ctx.fail(
            "Nobody's listening that this Blend may use covers that time. Pick another one.",
            code="no_history_then",
        )
    if focus in BY_TWO and len(known) < 2:
        ctx.fail(
            "This takes the listening of at least two people from that time. Pick another one, or look for music you "
            "enjoyed.",
            code="too_few_people",
        )
    picks = _choose(known, focus, least, limit)
    if focus == "forgotten":
        picks = _without_played_lately(db, blend, known, picks)
    picks = picks[:limit]
    if not picks:
        ctx.fail(
            "Nothing from that time fits. Pick a longer one, or look for something else.",
            code="nothing_found_then",
        )
    snapshot = _store(db, blend, found, focus, picks, known, heard, _years(db, found, members, known, picks))
    return {"snapshot_id": str(snapshot.id), "tracks": len(picks), "participants": len(known)}


def _store(
    db: Session, blend: Blend, found: Span, focus: str, picks: list[_Pick], known: Mapping[uuid.UUID, _Heard],
    heard: Mapping[uuid.UUID, _Heard], years: Mapping[str, tuple[int, bool]],
) -> BlendSnapshot:  # fmt: skip
    """The snapshot with its entries. An earlier one of the same time and focus goes, and so does the oldest when there
    are more than :data:`KEPT` (unless somebody kept it)."""
    mine = select(BlendSnapshot).where(
        BlendSnapshot.blend_id == blend.id,
        BlendSnapshot.kind == "reconstructed",
        BlendSnapshot.keep.is_(False),
    )
    period = {**found.out(), "focus": focus, "note": NOTE}
    for n, old in enumerate(
        db.scalars(mine.order_by(BlendSnapshot.created_at.desc(), BlendSnapshot.id)).all()
    ):
        was = old.period or {}
        same = all(was.get(k) == period[k] for k in ("first_day", "last_day", "focus"))
        if same or n >= KEPT - 1:
            db.delete(old)
    db.flush()
    number = db.scalar(select(func.max(BlendSnapshot.number)).where(BlendSnapshot.blend_id == blend.id)) or 0
    share: dict[uuid.UUID, float] = defaultdict(float)
    for p in picks:
        for member_id in p.members:
            share[member_id] += 1 / len(p.members)
    snapshot = BlendSnapshot(
        blend_id=blend.id, number=number + 1, kind="reconstructed", trigger="manual",
        title=f"{FOCUSES[focus].label}: {found.label}"[:200], config={"focus": focus, "limit": len(picks)},
        algorithm_version=registry.ALGORITHM_VERSIONS.get("reconstruct", 1), period=period,
        participants=[{"member_id": str(i), "share": round(share[i] / len(picks), 4)} for i in known],
        coverage=_coverage({str(i): h.state for i, h in heard.items()}, len(known), _taking_part(db, blend)),
        counts={"tracks": len(picks)},
        warnings=[{"code": "time_machine_off"}] if any(h.limited for h in heard.values()) else [],
    )  # fmt: skip
    db.add(snapshot)
    db.flush()
    played = {k: r for h in known.values() for k, r in h.rows.items()}
    labels = _labels(db, [p.key for p in picks])
    for position, p in enumerate(picks):
        row = played[p.key]
        title, artist, album, duration_ms = labels.get(p.key, (row.title, row.artist, row.album, None))
        year, a_lot = years.get(p.key, (None, False))
        db.add(BlendEntry(
            snapshot_id=snapshot.id, position=position, recording_key=p.key, track_id=row.track_id,
            external_recording_id=row.external_recording_id, title=title, artist=artist, album=album,
            duration_ms=duration_ms, reason="nostalgia" if a_lot else "member_habits",
            sources={"members": [str(m) for m in p.members], "pool": p.pool, **({"year": year} if a_lot else {})},
        ))  # fmt: skip
    db.flush()
    signals.send(db, blend, "snapshot_created", snapshot_id=snapshot.id, kind="reconstructed")
    return snapshot


STATES = ("sufficient", "partial", "none")


def _coverage(states: Mapping[str, str], participants: int, of: int) -> dict[str, Any]:
    """``{participants, of, sufficient, partial, none}``: how many people's listening is in it, of how many take part, and
    how much of the time each one's history covers (Time Machine's states), counted over everyone whose listening was read.
    ``states`` (each one's, by member id) is kept so that it can be counted again when somebody withdraws; it isn't
    shown."""
    counts = {s: sum(1 for v in states.values() if v == s) for s in STATES}
    return {"participants": participants, "of": of, **counts, "states": dict(states)}


def coverage_out(snapshot: BlendSnapshot) -> dict[str, int] | None:
    """What a reconstruction says about how much of its time the listening covers (None: not a reconstruction)."""
    if snapshot.kind != "reconstructed":
        return None
    stored = snapshot.coverage or {}
    return {k: int(stored.get(k) or 0) for k in ("participants", "of", *STATES)}


def _taking_part(db: Session, blend: Blend) -> int:
    from sonara.services.blend import access

    return sum(1 for m in access.members(db, blend.id) if m.role != "viewer")


Labels = tuple[str | None, str | None, str | None, int | None]


def _labels(db: Session, wanted: Iterable[str]) -> dict[str, Labels]:
    """``{key: (title, artist, album, duration)}`` of recordings the library knows. Time Machine names only what it doesn't:
    for a library track the plays themselves have no title."""
    tracks = {t: k for k in wanted if (t := keys.track_id(k)) is not None}
    outside = {x: k for k in wanted if (x := keys.external_id(k)) is not None}
    out: dict[str, Labels] = {}
    if tracks:
        artists: dict[uuid.UUID, list[str]] = defaultdict(list)
        for track_id, name in db.execute(
            select(TrackArtist.track_id, Artist.name)
            .join(Artist, Artist.id == TrackArtist.artist_id)
            .where(
                in_values(TrackArtist.track_id, list(tracks)), TrackArtist.role.in_(("primary", "featured"))
            )
            .order_by(TrackArtist.track_id, TrackArtist.role != "primary", TrackArtist.position)
        ):
            artists[track_id].append(name)
        for track_id, title, album, ms in db.execute(
            select(Track.id, Track.title, Album.title, Track.duration_ms)
            .outerjoin(Album, Album.id == Track.album_id)
            .where(in_values(Track.id, list(tracks)))
        ):
            out[tracks[track_id]] = (title, ", ".join(artists[track_id])[:500] or None, album, ms)
    if outside:
        rec = ExternalRecording
        for row in db.execute(
            select(rec.id, rec.title, rec.artists, rec.album, rec.duration_ms).where(
                in_values(rec.id, list(outside))
            )
        ):
            out[outside[row[0]]] = (row[1], ", ".join(row[2] or ())[:500] or None, row[3], row[4])
    return out


# --- when somebody withdraws --------------------------------------------------------------------------------------------


def settle(db: Session, blend: Blend, *, without: uuid.UUID | None = None) -> None:
    """Take out of the Blend's reconstructions what rests on the earlier listening of people who don't allow that anymore
    (``without``: or who deleted it). What two people shared needs two; a reconstruction without tracks goes."""
    rows = db.scalars(
        select(BlendMember).where(
            BlendMember.blend_id == blend.id, BlendMember.status == "active", BlendMember.role != "viewer"
        )
    ).all()
    may = {
        str(m.id)
        for m in rows
        if m.id != without and config.Sharing.read(m.sharing).on("history", "historical", "tracks")
    }
    snapshots = db.scalars(
        select(BlendSnapshot).where(BlendSnapshot.blend_id == blend.id, BlendSnapshot.kind == "reconstructed")
    ).all()
    for snapshot in snapshots:
        left = 0
        for entry in db.scalars(select(BlendEntry).where(BlendEntry.snapshot_id == snapshot.id)).all():
            sources = entry.sources or {}
            was = [str(m) for m in sources.get("members") or []]
            still = [m for m in was if m in may]
            if len(still) < (2 if sources.get("pool") == "shared" else 1):
                db.delete(entry)
                continue
            left += 1
            if still != was:
                entry.sources = {**sources, "members": still}
        if not left:
            db.delete(snapshot)
            continue
        people = [p for p in snapshot.participants or [] if p.get("member_id") in may]
        if people != snapshot.participants:
            snapshot.participants = people
        if snapshot.counts.get("tracks") != left:
            snapshot.counts = {**snapshot.counts, "tracks": left}
        stored = snapshot.coverage or {}
        # whoever withdrew isn't counted, and the Blend has as many people as it has now
        if "states" in stored:
            states = {i: state for i, state in stored["states"].items() if i in may}
            coverage = _coverage(states, len(people), len(rows))
            if coverage != stored:
                snapshot.coverage = coverage
    db.flush()
