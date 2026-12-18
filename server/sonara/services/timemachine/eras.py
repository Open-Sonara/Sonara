"""Listening eras (decisions §9.1): analyses, the eras they propose and what the person does with them. **Owned by BE
(eras).** "Listening eras" are stretches of a person's own listening; they are not the release-decade "eras" of
``metadata/eras.py`` (``GET /eras``).

**Analysis.** :func:`analyze` queues the ``eras`` job (one per person at a time, job key ``eras:<user id>``), which
runs ``era_analysis.analyze`` over the person's windows and stores a ``timemachine_era_analyses`` row (its
parameters, the data version it read and every window's features and change score) and the eras it found as
``proposed``. Re-analysis replaces only **untouched** proposed eras (detected, still ``proposed``, never edited): an
untouched era with the same days keeps its id (memories that point at it still do), the others are removed.
Accepted, hidden, edited and user-created eras are never replaced, and a detected span overlapping one of them by
half or more isn't proposed again. An analysis started while the person's history is being counted for the first
time waits for that count (the build's follow-up wakes it).

**Events.** Each analysis that proposes new eras sends ``timemachine.era.detected`` (realtime, the owner) and at most
one ``timemachine.era_detected`` hook event with the new ids — except for a person's first analysis and analyses that
follow an import (decisions §11.2: no floods). After a rollup rebuild changed the history an earlier analysis read,
the ``eras`` follow-up queues a new analysis when Time Machine automation is on (people who never analyzed aren't
analyzed automatically).

**The person's changes.** Accept, rename, describe, re-date, hide, delete, merge, split and create eras
(:func:`create`, :func:`update`, :func:`delete`, :func:`merge`, :func:`split`). Changing the days recomputes the
era's signals; editing anything but the status marks it ``user_edited``. Another person's era answers 404.

**Elsewhere.** ``era:<id>`` periods resolve here, ``GET /timemachine/periods`` lists eras under ``extra.eras``, the
timeline shows them as ``era`` markers, the overview has an ``era_highlights`` block, and eras can be shared (subject
``era``).
"""

from __future__ import annotations

import logging
import uuid
from collections import Counter
from collections.abc import Callable, Sequence
from datetime import date, timedelta
from typing import Any

from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.timeutil import utc_iso
from sonara.models import (
    MigrationJob,
    TimeMachineEra,
    TimeMachineEraAnalysis,
    TimeMachineJob,
    TimeMachineState,
    User,
)
from sonara.services.timemachine import (
    aggregates,
    analytics,
    era_analysis,
    events,
    history,
    jobs,
    overview,
    periods,
    preferences,
    shares,
    stats,
)
from sonara.services.timemachine.era_analysis import Params
from sonara.services.timemachine.history import HistoryScope
from sonara.services.timemachine.periods import Period, ResolvedSpan

logger = logging.getLogger("sonara.timemachine.eras")

VERSION = era_analysis.VERSION
VISIBLE = ("proposed", "accepted")
STATUSES_SET_BY_PEOPLE = ("accepted", "hidden")
KEEP_OVERLAP = 0.5  # a detected span overlapping a kept era by this share of the shorter one isn't proposed
MAX_DESCRIPTION = 2000
MAX_MERGE = 20
MAX_YEARS = 40
MAX_DAYS = MAX_YEARS * 365 + MAX_YEARS // 4
FIRST_BUILD_RETRY = timedelta(minutes=1)

__all__ = [
    "VERSION",
    "analysis_out",
    "analyze",
    "create",
    "delete",
    "detail",
    "era_out",
    "era_period",
    "get_era",
    "job_key",
    "latest_analysis",
    "list_eras",
    "merge",
    "run_analysis",
    "split",
    "update",
]


def job_key(user_id: uuid.UUID) -> str:
    return f"eras:{user_id}"


# --- reading --------------------------------------------------------------------------------------------------------


def get_era(db: Session, user: User, era_id: uuid.UUID) -> TimeMachineEra:
    """The person's own listening era (NotFound for anyone else's or a missing one)."""
    era = db.get(TimeMachineEra, era_id)
    if era is None or era.user_id != user.id:
        raise NotFound("Listening era not found.")
    return era


def list_eras(db: Session, user: User, *, statuses: Sequence[str] = VISIBLE) -> list[TimeMachineEra]:
    """The person's eras with these statuses, oldest first."""
    return list(db.scalars(select(TimeMachineEra).where(TimeMachineEra.user_id == user.id,
                                                        TimeMachineEra.status.in_(list(statuses)))
                           .order_by(TimeMachineEra.start_day, TimeMachineEra.end_day, TimeMachineEra.id)))  # fmt: skip


def latest_analysis(db: Session, user: User | uuid.UUID) -> TimeMachineEraAnalysis | None:
    user_id = user.id if isinstance(user, User) else user
    return db.scalar(select(TimeMachineEraAnalysis).where(TimeMachineEraAnalysis.user_id == user_id)
                     .order_by(TimeMachineEraAnalysis.created_at.desc(), TimeMachineEraAnalysis.id.desc()).limit(1))  # fmt: skip


def era_out(era: TimeMachineEra) -> dict[str, Any]:
    return {"id": str(era.id), "spec": f"era:{era.id}", "title": era.title, "description": era.description,
            "start_day": era.start_day.isoformat(), "end_day": era.end_day.isoformat(),
            "days": (era.end_day - era.start_day).days + 1, "origin": era.origin, "status": era.status,
            "user_edited": era.user_edited, "signals": era.signals or {},
            "analysis_id": str(era.analysis_id) if era.analysis_id else None,
            "algorithm_version": era.algorithm_version, "created_at": utc_iso(era.created_at),
            "updated_at": utc_iso(era.updated_at)}  # fmt: skip


def _short(era: TimeMachineEra) -> dict[str, Any]:
    return {"id": str(era.id), "spec": f"era:{era.id}", "title": era.title, "start_day": era.start_day.isoformat(),
            "end_day": era.end_day.isoformat(), "origin": era.origin, "status": era.status,
            "title_basis": (era.signals or {}).get("title_basis")}  # fmt: skip


def analysis_out(analysis: TimeMachineEraAnalysis, *, data_version: int | None = None, full: bool = False
                 ) -> dict[str, Any]:  # fmt: skip
    """An analysis; ``stale`` when the person's history changed since it read it; ``full`` adds every window."""
    result = analysis.result or {}
    out = {"id": str(analysis.id), "created_at": utc_iso(analysis.created_at), "params": analysis.params,
           "algorithm_version": analysis.algorithm_version, "data_version": analysis.data_version,
           "stale": data_version is not None and data_version != analysis.data_version,
           **{k: result.get(k) for k in ("first_day", "last_day", "windows_total", "qualifying", "eras", "new",
                                          "updated", "removed", "kept", "origin")}}  # fmt: skip
    if full:
        out["windows"] = result.get("windows", [])
        out["segments"] = result.get("segments", [])
    return out


def era_period(era: TimeMachineEra, sc: HistoryScope) -> Period:
    """The era as a period (``era:<id>``)."""
    return periods.parse(f"era:{era.id}", today=sc.today,
                         span=ResolvedSpan(era.start_day, era.end_day, era.title, "range"))  # fmt: skip


def detail(db: Session, user: User, era: TimeMachineEra) -> dict[str, Any]:
    """An era with its signals, its period, coverage and statistics (top recordings, artists, albums and genres
    through ``stats.period_statistics``)."""
    sc = history.scope(db, user)
    period = era_period(era, sc)
    return {
        **era_out(era),
        "period": period.out(),
        "statistics": stats.period_statistics(db, user, sc, period),
    }


# --- analysing ------------------------------------------------------------------------------------------------------


def analyze(db: Session, user: User, *, origin: str = "user", actor_id: uuid.UUID | None = None
            ) -> TimeMachineJob:  # fmt: skip
    """Queue (or find) the person's ``eras`` job."""
    window = preferences.get(db, user).era_window
    job, _ = jobs.create_or_get(db, "eras", user_id=user.id, job_key=job_key(user.id), origin=origin,
                                actor_id=actor_id, params={"window": window})  # fmt: skip
    return job


def _imported_since(db: Session, user_id: uuid.UUID, since: Any) -> bool:
    return bool(
        db.scalar(select(exists().where(MigrationJob.owner_id == user_id, MigrationJob.finished_at >= since)))
    )


def _overlap(a: tuple[date, date], b: tuple[date, date]) -> int:
    return max(0, (min(a[1], b[1]) - max(a[0], b[0])).days + 1)


def _kept_by(span: tuple[date, date], kept: Sequence[TimeMachineEra]) -> TimeMachineEra | None:
    length = (span[1] - span[0]).days + 1
    for era in kept:
        other = (era.start_day, era.end_day)
        shorter = min(length, (other[1] - other[0]).days + 1)
        if _overlap(span, other) >= KEEP_OVERLAP * shorter:
            return era
    return None


def _distinct_titles(spans: list[tuple[date, date, str]], taken: set[str]) -> list[str]:
    """Titles made distinct with their years where the same title names several eras."""
    counts = Counter(t for _, _, t in spans)
    out = []
    for first, last, title in spans:
        if counts[title] > 1 or title in taken:
            years = era_analysis.years(first, last)
            if years not in title:
                title = f"{title} ({years})"
        out.append(title[: era_analysis.TITLE_MAX])
    return out


def save(
    db: Session, user: User, result: era_analysis.Analysis, *, origin: str, quiet: bool
) -> dict[str, Any]:
    """Store an analysis and its proposed eras (see the module docstring); ``quiet`` sends no hook event."""
    analysis = TimeMachineEraAnalysis(user_id=user.id, params=result.params.out(), algorithm_version=VERSION,
                                      data_version=result.data_version, result={})  # fmt: skip
    db.add(analysis)
    db.flush()
    existing = list(db.scalars(select(TimeMachineEra).where(TimeMachineEra.user_id == user.id)
                               .order_by(TimeMachineEra.start_day).with_for_update()))  # fmt: skip
    untouched = [
        e for e in existing if e.origin == "detected" and e.status == "proposed" and not e.user_edited
    ]
    kept = [e for e in existing if e not in untouched]
    by_span = {(e.start_day, e.end_day): e for e in untouched}
    found = result.eras()
    titled = [era_analysis.title_for(seg.profile, seg.start, seg.end) for seg in found]
    proposed = [
        (seg, t) for seg, t in zip(found, titled, strict=True) if _kept_by((seg.start, seg.end), kept) is None
    ]
    titles = _distinct_titles([(seg.start, seg.end, t[0]) for seg, t in proposed], {e.title for e in kept})
    new: list[TimeMachineEra] = []
    updated: list[TimeMachineEra] = []
    outcome: dict[tuple[date, date], tuple[str, uuid.UUID | None]] = {}
    for seg in found:
        blocking = _kept_by((seg.start, seg.end), kept)
        if blocking is not None:
            outcome[(seg.start, seg.end)] = ("kept", blocking.id)
    for (seg, (_, basis)), title in zip(proposed, titles, strict=True):
        sig = era_analysis.signals(seg, result.params, basis)
        match = by_span.pop((seg.start, seg.end), None)
        if match is not None:
            match.title, match.signals, match.analysis_id, match.algorithm_version = (
                title,
                sig,
                analysis.id,
                VERSION,
            )
            updated.append(match)
            outcome[(seg.start, seg.end)] = ("updated", match.id)
        else:
            era = TimeMachineEra(user_id=user.id, start_day=seg.start, end_day=seg.end, title=title, origin="detected",
                                 status="proposed", signals=sig, analysis_id=analysis.id, algorithm_version=VERSION)  # fmt: skip
            db.add(era)
            db.flush()
            new.append(era)
            outcome[(seg.start, seg.end)] = ("new", era.id)
    removed = list(by_span.values())
    for era in removed:
        db.delete(era)
    catalog = analytics.Catalog(db)
    segments = []
    for seg in result.segments:
        state, era_id = outcome.get((seg.start, seg.end), ("too_short", None))
        if len(seg.windows) < result.params.min_windows:
            state = "too_short"
        segments.append({"start": seg.start.isoformat(), "end": seg.end.isoformat(), "windows": len(seg.windows),
                         "era": state, "era_id": str(era_id) if era_id else None,
                         "change": seg.change.out(top=4) if seg.change is not None else None})  # fmt: skip
    summary = {"first_day": result.first_day.isoformat() if result.first_day else None,
               "last_day": result.last_day.isoformat() if result.last_day else None,
               "windows_total": len(result.windows), "qualifying": sum(1 for w in result.windows if w.qualifies),
               "eras": len(new) + len(updated), "new": len(new), "updated": len(updated), "removed": len(removed),
               "kept": sum(1 for s in segments if s["era"] == "kept"), "origin": origin}  # fmt: skip
    analysis.result = {**summary, "windows": [w.out(catalog) for w in result.windows], "segments": segments}
    db.flush()
    new_ids = [e.id for e in new]
    events.publish(db, user.id, "timemachine.era.detected", {"analysis_id": analysis.id, "era_ids": new_ids})
    if new_ids and not quiet:
        events.emit(db, user.id, "timemachine.era_detected",
                    {"analysis_id": analysis.id, "era_ids": new_ids, "count": len(new_ids)})  # fmt: skip
    return {"analysis_id": str(analysis.id), **summary}


def run_analysis(db: Session, user: User, *, origin: str = "user", checkpoint: Callable[..., None] | None = None
                 ) -> dict[str, Any]:  # fmt: skip
    """Analyse the person's history now and store the result (the ``eras`` job's work; tests call it directly).
    The caller commits."""
    sc = history.scope(db, user)
    previous = latest_analysis(db, user)
    params = Params(window=preferences.get(db, user).era_window)
    result = era_analysis.analyze(db, user, sc, params, checkpoint=checkpoint)
    quiet = (
        previous is None
        or origin == "import"
        or (origin == "system" and previous is not None and _imported_since(db, user.id, previous.created_at))
    )
    return save(db, user, result, origin=origin, quiet=quiet)


def _job(ctx: jobs.JobContext) -> dict[str, Any]:
    db, user = ctx.db, ctx.user
    sc = history.scope(db, user)
    if sc.complete_through is None and jobs.active(db, f"aggregate:{user.id}") is not None:
        # The first count of the history is still running: wait for it (the wait keeps it queued).
        ctx.checkpoint(step="waiting")
        ctx.wait("rollups", retry_in=FIRST_BUILD_RETRY)
    ctx.step("reading")
    return run_analysis(db, user, origin=ctx.job.origin, checkpoint=lambda **p: ctx.checkpoint(**p))


jobs.register("eras", _job)


def _after_rebuild(db: Session, user: User) -> None:
    """A rollup build ended: wake an analysis waiting for the first count; when the history an earlier analysis read
    changed, analyse again (automation on, an analysis exists)."""
    active = jobs.active(db, job_key(user.id))
    if active is not None:
        if active.status == "waiting" and active.waiting_for == "rollups":
            jobs.wake(db, active)
        return
    latest = latest_analysis(db, user)
    if latest is None:
        return
    state = db.get(TimeMachineState, user.id)
    if state is None or state.data_version == latest.data_version or not preferences.get(db, user).automated:
        return
    origin = "import" if _imported_since(db, user.id, latest.created_at) else "system"
    jobs.create_or_get(db, "eras", user_id=user.id, job_key=job_key(user.id), origin=origin,
                       params={"window": preferences.get(db, user).era_window, "reason": "history_changed"})  # fmt: skip


aggregates.after_rebuild.register("eras", _after_rebuild, order=50, timemachine=True)


# --- the person's changes -------------------------------------------------------------------------------------------


def _title(value: Any) -> str:
    text = (value or "").strip() if isinstance(value, str) else ""
    if not text:
        raise ValidationFailed({"title": ["a title is required"]})
    if len(text) > era_analysis.TITLE_MAX:
        raise ValidationFailed({"title": [f"at most {era_analysis.TITLE_MAX} characters"]})
    return text


def _description(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if len(text) > MAX_DESCRIPTION:
        raise ValidationFailed({"description": [f"at most {MAX_DESCRIPTION} characters"]})
    return text or None


def _days(sc: HistoryScope, start: date, end: date) -> None:
    if start.year < periods.MIN_YEAR:
        raise ValidationFailed({"start_day": [f"listening eras start in {periods.MIN_YEAR} or later"]})
    if end < start:
        raise ValidationFailed({"end_day": ["must be on or after the start"]})
    if end > sc.today:
        raise ValidationFailed({"end_day": ["a listening era ends today at the latest"]})
    if (end - start).days + 1 > MAX_DAYS:
        raise ValidationFailed({"end_day": [f"a listening era is at most {MAX_YEARS} years"]})


def _params(db: Session, user: User) -> Params:
    return Params(window=preferences.get(db, user).era_window)


def _measure(
    db: Session, user: User, sc: HistoryScope, era: TimeMachineEra
) -> tuple[str, dict[str, Any] | None]:
    """Recompute an era's signals over its days; returns the generated title for it."""
    sig, (title, _) = era_analysis.span_signals(db, user, sc, era.start_day, era.end_day, _params(db, user))
    era.signals = sig
    era.algorithm_version = VERSION
    return title, sig.get("title_basis")


def create(db: Session, user: User, *, title: str, start_day: date, end_day: date, description: str | None = None
           ) -> TimeMachineEra:  # fmt: skip
    """A listening era the person names (``origin`` user, accepted), with signals measured over its days."""
    sc = history.scope(db, user)
    _days(sc, start_day, end_day)
    era = TimeMachineEra(user_id=user.id, start_day=start_day, end_day=end_day, title=_title(title),
                         description=_description(description), origin="user", status="accepted", signals={})  # fmt: skip
    _measure(db, user, sc, era)
    db.add(era)
    db.flush()
    return era


def update(db: Session, user: User, era_id: uuid.UUID, changes: dict[str, Any]) -> TimeMachineEra:
    """Change ``title``, ``description``, ``start_day``/``end_day`` or ``status`` (``accepted``, ``hidden``)."""
    era = get_era(db, user, era_id)
    unknown = sorted(set(changes) - {"title", "description", "start_day", "end_day", "status"})
    if unknown:
        raise ValidationFailed({name: ["can't be changed"] for name in unknown})
    edited = False
    if "title" in changes:
        era.title, edited = _title(changes["title"]), True
    if "description" in changes:
        era.description, edited = _description(changes["description"]), True
    if "status" in changes:
        if changes["status"] not in STATUSES_SET_BY_PEOPLE:
            raise ValidationFailed({"status": ["must be accepted or hidden"]})
        era.status = changes["status"]
    if "start_day" in changes or "end_day" in changes:
        start = changes.get("start_day") or era.start_day
        end = changes.get("end_day") or era.end_day
        sc = history.scope(db, user)
        _days(sc, start, end)
        if (start, end) != (era.start_day, era.end_day):
            era.start_day, era.end_day, edited = start, end, True
            _measure(db, user, sc, era)
    if edited:
        era.user_edited = True
    db.flush()
    return era


def delete(db: Session, user: User, era_id: uuid.UUID) -> None:
    """Delete the era (a detected one may be proposed again by a later analysis; hide it to keep it away)."""
    db.delete(get_era(db, user, era_id))
    db.flush()


def merge(db: Session, user: User, ids: Sequence[uuid.UUID], *, title: str | None = None) -> TimeMachineEra:
    """One era from 2 to 20 of the person's eras: the earliest is kept (its id, title unless ``title`` is given, and
    description) and spans them all; the others are deleted. Accepted and ``user_edited``."""
    unique = list(dict.fromkeys(ids))
    if not 2 <= len(unique) <= MAX_MERGE:
        raise ValidationFailed({"ids": [f"merge 2 to {MAX_MERGE} listening eras"]})
    eras = [get_era(db, user, i) for i in unique]
    eras.sort(key=lambda e: (e.start_day, e.end_day, str(e.id)))
    keep, others = eras[0], eras[1:]
    sc = history.scope(db, user)
    keep.start_day = min(e.start_day for e in eras)
    keep.end_day = max(e.end_day for e in eras)
    _days(sc, keep.start_day, keep.end_day)
    if title is not None:
        keep.title = _title(title)
    if any(e.origin == "user" for e in eras):
        keep.origin = "user"
    keep.description = keep.description or next((e.description for e in others if e.description), None)
    keep.status, keep.user_edited = "accepted", True
    _measure(db, user, sc, keep)
    for era in others:
        db.delete(era)
    db.flush()
    return keep


def split(db: Session, user: User, era_id: uuid.UUID, day: date, *, title_before: str | None = None,
          title_after: str | None = None) -> list[TimeMachineEra]:  # fmt: skip
    """Split an era before ``day`` (which must fall after its first day): the era keeps its id for the days before,
    a new era takes ``day`` to the end. Titles default to ones measured for each part; both are accepted and
    ``user_edited``."""
    era = get_era(db, user, era_id)
    if not era.start_day < day <= era.end_day:
        raise ValidationFailed({"day": ["must fall after the era's first day and on or before its last"]})
    sc = history.scope(db, user)
    after = TimeMachineEra(user_id=user.id, start_day=day, end_day=era.end_day, title=era.title,
                           description=era.description, origin=era.origin, status="accepted", user_edited=True,
                           signals={}, analysis_id=era.analysis_id)  # fmt: skip
    era.end_day = day - timedelta(days=1)
    era.status, era.user_edited = "accepted", True
    generated_before, _ = _measure(db, user, sc, era)
    generated_after, _ = _measure(db, user, sc, after)
    era.title = _title(title_before) if title_before is not None else generated_before
    after.title = _title(title_after) if title_after is not None else generated_after
    db.add(after)
    db.flush()
    return [era, after]


# --- periods, timeline, overview, shares ----------------------------------------------------------------------------


def _resolve(db: Session, user_id: uuid.UUID, era_id: uuid.UUID) -> ResolvedSpan | None:
    era = db.get(TimeMachineEra, era_id)
    if era is None or era.user_id != user_id:
        return None
    return ResolvedSpan(era.start_day, era.end_day, era.title, "range")


def _extra(db: Session, sc: HistoryScope) -> list[dict[str, Any]]:
    rows = db.scalars(select(TimeMachineEra).where(TimeMachineEra.user_id == sc.user_id,
                                                   TimeMachineEra.status.in_(VISIBLE))
                      .order_by(TimeMachineEra.start_day, TimeMachineEra.id))  # fmt: skip
    return [{"spec": f"era:{e.id}", "label": e.title, "start_day": e.start_day.isoformat(),
             "end_day": e.end_day.isoformat(), "status": e.status} for e in rows]  # fmt: skip


def _markers(db: Session, user: User, sc: HistoryScope, first: date, last: date) -> list[stats.Marker]:
    rows = db.scalars(select(TimeMachineEra).where(
        TimeMachineEra.user_id == user.id, TimeMachineEra.status.in_(VISIBLE), TimeMachineEra.start_day <= last,
        TimeMachineEra.end_day >= first).order_by(TimeMachineEra.start_day, TimeMachineEra.id))  # fmt: skip
    return [stats.Marker("era", e.start_day, e.title, end_day=e.end_day, id=str(e.id)) for e in rows]


def _highlights(db: Session, user: User, sc: HistoryScope) -> dict[str, Any] | None:
    eras = list_eras(db, user)
    if not eras:
        return None
    current = next((e for e in eras if e.start_day <= sc.today <= e.end_day), None)
    latest = max(eras, key=lambda e: (e.end_day, e.start_day))
    recent = sorted(eras, key=lambda e: (e.end_day, e.start_day), reverse=True)[:3]
    analysis = latest_analysis(db, user)
    return {"count": len(eras), "proposed": sum(1 for e in eras if e.status == "proposed"),
            "current": _short(current) if current is not None else None, "latest": _short(latest),
            "recent": [_short(e) for e in recent],
            "analysis": analysis_out(analysis, data_version=sc.data_version) if analysis is not None else None}  # fmt: skip


def _month(day: date) -> str:
    return day.strftime("%Y-%m")


def _share(
    db: Session, owner: User, subject_id: uuid.UUID | None, redactions: dict[str, bool]
) -> dict[str, Any]:
    """The frozen snapshot of a shared era: title, days (months with ``exact_timestamps``), the person's description
    unless ``notes`` is redacted, the measured summary and top values, and the top recordings with their track ids
    (recipients see library tracks through their own restrictions)."""
    if subject_id is None:
        raise NotFound("Listening era not found.")
    era = get_era(db, owner, subject_id)
    sc = history.scope(db, owner)
    statistics = stats.period_statistics(db, owner, sc, era_period(era, sc), top=10)
    sig = era.signals or {}
    exact = not redactions.get("exact_timestamps", True)
    durations = not redactions.get("durations", True)

    def top(name: str) -> list[dict[str, Any]]:
        return [{"label": i.get("label"), "share": i.get("share"),
                 **({"artist_id": i.get("key")} if name == "top_artists" else {})}
                for i in (sig.get(name) or {}).get("items", []) if i.get("label")]  # fmt: skip

    # the summary's "Top artist" names the first of the top artists: recipients check it like the list
    top_artists: list[dict[str, Any]] = list((sig.get("top_artists") or {}).get("items") or [])
    first_artist = top_artists[0].get("key") if top_artists else None
    summary = [{**s, "artist_id": first_artist} if s.get("signal") == "top_artists" and first_artist else s
               for s in sig.get("summary", [])]  # fmt: skip

    recordings = []
    for item in statistics["top"]["recordings"]:
        track = item.get("track") or {}
        ref = item.get("reference") or {}
        recordings.append({"key": item["key"], "track_id": track.get("id"),
                           "title": track.get("title") or ref.get("title"),
                           "artist": ", ".join(a.get("name", "") for a in track.get("artists") or [])
                           or ref.get("artist"), "plays": item["evidence"].get("plays")})  # fmt: skip
    return {
        "kind": "era", "title": era.title, "label": "Listening era",
        "start": era.start_day.isoformat() if exact else _month(era.start_day),
        "end": era.end_day.isoformat() if exact else _month(era.end_day),
        "precision": "day" if exact else "month",
        "description": None if redactions.get("notes", True) else era.description,
        "origin": era.origin, "plays": statistics["totals"]["plays"],
        "listened_ms": statistics["totals"]["listened_ms"] if durations else None,
        "summary": summary,
        "top_artists": top("top_artists"), "genres": top("genres"), "release_decades": top("release_decades"),
        "recordings": recordings,
    }  # fmt: skip


periods.register_resolver("era", _resolve)
periods.register_extra("eras", _extra, order=10)
stats.register_marker("eras", _markers, order=20)
overview.register("era_highlights", _highlights, order=60)
shares.register_subject("era", _share)


def counts(db: Session, user: User) -> dict[str, int]:
    """How many eras the person has per status."""
    rows = db.execute(select(TimeMachineEra.status, func.count()).where(TimeMachineEra.user_id == user.id)
                      .group_by(TimeMachineEra.status))  # fmt: skip
    found = {status: int(n) for status, n in rows}
    return {status: found.get(status, 0) for status in ("proposed", "accepted", "hidden")}
