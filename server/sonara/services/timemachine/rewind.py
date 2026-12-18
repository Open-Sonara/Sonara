"""Historical Rewind (decisions §8.3, spec 56.21; owned by BV): a Rewind for any period Time Machine can name.

:func:`generate` builds Rewind's own report (``rewind.report.build(db, user, "custom", period)``, the same cards as
``/rewind``) live over the period's local days, reading history the way Time Machine does (imported-history scope
``timemachine``: the person's Time Machine choice of imported sources), and adds a ``historical`` block: the period, a
title ("Rewind 2014", "Summer 2020 Rewind", an era or chapter's own name), Time Machine's coverage of the period and
where its plays came from (Sonara itself or each import). Rewind's report carries the "Milestones" card (the
person's stored milestones inside the period: ``milestones.rewind_card``). Periods are at most
:data:`~sonara.services.rewind.report.MAX_CUSTOM_DAYS` days (a decade is exactly ten years: 3,652 or 3,653 days).
Long periods (:data:`INLINE_DAYS`, :data:`INLINE_PLAYS`) run as a ``rewind`` job whose result holds the report.

:func:`save` keeps a report as a new ``rewind_reports`` row (``kind="custom"``, ``period_key="saved:"`` + 12 hex,
``label``). Saved reports are never stored, finalized or listed by Rewind itself (its archive, ``finalize_due`` and
stored periods only know week, month, quarter and year keys), are never overwritten unless the person confirms
replacing one (``replace_id`` + ``confirm_replace``), and are marked stale like Rewind's when imported history changes
their days. When listening they were counted from is deleted, their numbers go and they're counted again from what is
left when next opened (long periods in a job: ``recounting`` until it has run). Shares use subject ``rewind`` (a saved report, redacted).
"""

from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import date, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.core.timeutil import utc_iso, utcnow
from sonara.models import RewindReport, TimeMachineJob, User
from sonara.services.timemachine import jobs, keys, periods, shares
from sonara.services.timemachine.periods import Period

__all__ = ["INLINE_DAYS", "INLINE_PLAYS", "delete", "generate", "get", "list_saved", "save", "title"]

INLINE_DAYS = 400  # longer periods are built by a ``rewind`` job
INLINE_PLAYS = 100_000  # as are periods holding more counted plays than this
SAVED_PREFIX = "saved:"
MAX_LABEL = 120
TOO_LITTLE = "There isn't enough listening in this period for a Rewind."
CONFIRM = "You already saved this Rewind. Confirm replacing it, or save it as a new one."


# --- naming ---------------------------------------------------------------------------------------------------------


def title(period: Period) -> str:
    """The report's name: "Rewind 2014", "Summer 2020 Rewind", "The 2010s Rewind", "Rewind: 3 years ago", an era or
    chapter's own name."""
    kind = period.kind
    if kind in ("era", "chapter"):
        return period.label
    if kind == "year":
        return f"Rewind {period.label}"
    if kind == "first-year":
        return "Rewind: your first year"
    if kind == "ago":  # "3 years ago: around 12 March 2023"
        head = period.label.split(":", 1)[0]
        return f"Rewind: {head[:1].lower()}{head[1:]}"
    if kind == "range":
        return f"Rewind: {period.label}"
    if kind in ("earliest", "random"):  # "Your earliest month: June 2017"
        return f"{period.label.split(': ', 1)[-1]} Rewind"
    return f"{period.label} Rewind"


def _label(value: str | None, period: Period) -> str:
    text = " ".join((value or "").split())[:MAX_LABEL]
    return text or title(period)[:MAX_LABEL]


# --- building -------------------------------------------------------------------------------------------------------


def _check(period: Period) -> None:
    from sonara.services.rewind import report

    if period.days > report.MAX_CUSTOM_DAYS:
        raise ValidationFailed(
            {"period": [f"a Rewind covers at most {report.MAX_CUSTOM_DAYS} days (ten years)"]}
        )


def _stats_period(period: Period, tz: str, today: date) -> Any:
    from sonara.services.rewind import report

    key = f"{period.start_day.isoformat()}..{period.end_day.isoformat()}"
    return report._bounds(key, period.start_day, period.end_day + timedelta(days=1), ZoneInfo(tz), today)


def _sources(db: Session, cov: dict[str, Any]) -> list[dict[str, Any]]:
    """Where the period's plays came from: Sonara itself, or each import by its source's name."""
    from sonara.models import MigrationSource

    found = list(cov.get("sources") or [])
    ids = []
    for s in found:
        if s.get("name") is None and s["key"] not in (keys.NATIVE, keys.IMPORTED):
            try:
                ids.append(uuid.UUID(str(s["key"])))
            except ValueError:
                continue
    names = {str(i): n for i, n in db.execute(select(MigrationSource.id, MigrationSource.name)
                                              .where(MigrationSource.id.in_(ids)))} if ids else {}  # fmt: skip
    out = []
    for s in found:
        key = s["key"]
        name = s.get("name") or ("Played in Sonara" if key == keys.NATIVE else names.get(str(key))
                                 or "Imported (source removed)")  # fmt: skip
        out.append({"key": key, "kind": "native" if key == keys.NATIVE else "imported", "name": name,
                    "plays": int(s.get("plays") or 0)})  # fmt: skip
    return out


def _build(db: Session, user: User, period: Period) -> dict[str, Any]:
    """The raw report (as stored) with its ``historical`` block."""
    from sonara.services import imported_history
    from sonara.services.rewind import report
    from sonara.services.timemachine import coverage, history

    _check(period)
    sc = history.scope(db, user)
    cov = coverage.for_period(db, sc, period)
    build = getattr(report.build, "__wrapped__", report.build)  # Rewind's own entry serves scope "rewind"
    with imported_history.using("timemachine"):
        data = build(db, user, "custom", _stats_period(period, sc.tz, sc.today))
    data["historical"] = {"period": period.out(), "title": title(period), "tz": sc.tz,
                          "coverage": {"state": cov["state"], "warnings": cov["warnings"], "counts": cov["counts"],
                                       "covered_days": cov["covered_days"], "days": cov["days"]},
                          "sources": _sources(db, cov)}  # fmt: skip
    return data


def _present(user: User, data: dict[str, Any], **extra: Any) -> dict[str, Any]:
    from sonara.services.rewind import report

    return report._present(user, {**data, **extra})


_PRESENTATION = ("hidden_cards", "personality_hidden", "generated_at", "saved", "id", "label", "finalized", "stale",
                 "stale_at", "created_at", "recounting", "counted_before")  # fmt: skip


def _stored_form(report: dict[str, Any]) -> dict[str, Any]:
    """A finished job's report (as the person was shown it: their hidden cards already left out) as stored."""
    return {k: v for k, v in report.items() if k not in _PRESENTATION}


def _large(db: Session, user: User, period: Period) -> bool:
    from sonara.services.timemachine import coverage, history

    if period.days > INLINE_DAYS:
        return True
    cov = coverage.for_period(db, history.scope(db, user), period)
    return int(cov["counts"].get("plays") or 0) > INLINE_PLAYS


def _job_key(user: User, period: Period, save: dict[str, Any] | None) -> str:
    digest = hashlib.sha1(  # noqa: S324 - a job key, not security
        f"{period.spec}|{period.start_day}|{period.end_day}|{sorted((save or {}).items())}".encode()
    ).hexdigest()[:16]
    return f"rewind:{user.id}:{digest}"


def _job(db: Session, user: User, period: Period, save: dict[str, Any] | None = None) -> TimeMachineJob:
    params: dict[str, Any] = {"spec": period.spec, "start_day": period.start_day.isoformat(),
                              "end_day": period.end_day.isoformat()}  # fmt: skip
    if save is not None:
        params["save"] = save
    job, _ = jobs.create_or_get(db, "rewind", user_id=user.id, job_key=_job_key(user, period, save), params=params,
                                actor_id=user.id)  # fmt: skip
    return job


def generate(db: Session, user: User, period: Period) -> dict[str, Any] | TimeMachineJob:
    """A Rewind report for any period (at most 3,660 days) built live through ``rewind.report.build(db, user,
    "custom", ...)`` (with its Time Machine milestones card) plus a coverage block and imported-source provenance; large
    ranges return the queued ``rewind`` job instead."""
    _check(period)
    if _large(db, user, period):
        return _job(db, user, period)
    data = _build(db, user, period)
    return _present(user, data, generated_at=utc_iso(utcnow()), saved=False, id=None, label=None)


# --- saving ---------------------------------------------------------------------------------------------------------


def _own_saved(db: Session, user: User, report_id: uuid.UUID) -> RewindReport:
    row = db.get(RewindReport, report_id)
    if (
        row is None
        or row.user_id != user.id
        or row.kind != "custom"
        or not row.period_key.startswith(SAVED_PREFIX)
    ):
        raise NotFound("Saved Rewind not found.")
    return row


def _store(db: Session, user: User, period: Period, label: str, data: dict[str, Any], *,
           replace_id: uuid.UUID | None, confirm_replace: bool) -> RewindReport:  # fmt: skip
    from sonara.services import audit

    if not data.get("available"):
        raise Conflict(TOO_LITTLE, details={"reason": "too_little_listening"})
    tz = str((data.get("historical") or {}).get("tz") or "UTC")
    if replace_id is not None:
        row = _own_saved(db, user, replace_id)
        if not confirm_replace:
            raise Conflict(CONFIRM, details={"reason": "confirm_replace", "report_id": str(row.id)})
        row.data, row.label, row.tz = data, label, tz
        row.first_day, row.last_day, row.generated_at, row.stale_at = (
            period.start_day,
            period.end_day,
            utcnow(),
            None,
        )
        db.flush()
        audit.record(
            db, "timemachine.rewind.replace", actor=user, target_type="rewind_report", target_id=row.id
        )
        return row
    row = RewindReport(user_id=user.id, period_key=SAVED_PREFIX + secrets.token_hex(6), kind="custom", tz=tz,
                       first_day=period.start_day, last_day=period.end_day, data=data, finalized=True,
                       generated_at=utcnow(), label=label)  # fmt: skip
    db.add(row)
    db.flush()
    audit.record(db, "timemachine.rewind.save", actor=user, target_type="rewind_report", target_id=row.id)
    return row


def save(
    db: Session,
    user: User,
    period: Period,
    label: str,
    *,
    replace_id: uuid.UUID | None = None,
    confirm_replace: bool = False,
    report_data: dict[str, Any] | None = None,
) -> RewindReport:
    """Store a generated report as a new ``rewind_reports`` row (``kind="custom"``, ``period_key="saved:" + 12
    hex``, ``label``); never overwrites unless ``replace_id`` names the person's own saved report and
    ``confirm_replace`` is true. ``report_data`` is a report already built for ``period`` (a finished ``rewind``
    job's), else it is built now. 409 ``too_little_listening`` for periods without a Rewind."""
    if replace_id is not None and not confirm_replace:
        row = _own_saved(db, user, replace_id)
        raise Conflict(CONFIRM, details={"reason": "confirm_replace", "report_id": str(row.id)})
    data = report_data if report_data is not None else _build(db, user, period)
    return _store(db, user, period, _label(label, period), data, replace_id=replace_id,
                  confirm_replace=confirm_replace)  # fmt: skip


def save_or_job(db: Session, user: User, period: Period, label: str | None, *, replace_id: uuid.UUID | None,
                confirm_replace: bool, from_job: TimeMachineJob | None = None) -> RewindReport | TimeMachineJob:  # fmt: skip
    """What ``POST /timemachine/rewind/save`` does: save from the person's finished ``rewind`` job of the same period,
    build and save now, or (long periods) queue a ``rewind`` job that saves when it is done."""
    _check(period)
    text = _label(label, period)
    if replace_id is not None:
        _own_saved(db, user, replace_id)
        if not confirm_replace:
            raise Conflict(CONFIRM, details={"reason": "confirm_replace", "report_id": str(replace_id)})
    if from_job is not None:
        params = from_job.params or {}
        if (from_job.kind != "rewind" or from_job.status != "completed" or params.get("save")
                or params.get("start_day") != period.start_day.isoformat()
                or params.get("end_day") != period.end_day.isoformat()
                or not isinstance((from_job.result or {}).get("report"), dict)):  # fmt: skip
            raise ValidationFailed({"job_id": ["a finished Rewind job of this period"]})
        return save(db, user, period, text, replace_id=replace_id, confirm_replace=confirm_replace,
                    report_data=_stored_form(from_job.result["report"]))  # fmt: skip
    if _large(db, user, period):
        return _job(db, user, period, {"label": text, "replace_id": str(replace_id) if replace_id else None,
                                       "confirm_replace": bool(confirm_replace)})  # fmt: skip
    return save(db, user, period, text, replace_id=replace_id, confirm_replace=confirm_replace)


def _job_handler(ctx: jobs.JobContext) -> dict[str, Any]:
    """A long period's report (``result.report``, as :func:`generate` answers it), or the saved report
    (``result.report_id``) when the job was asked to save."""
    from sonara.services.timemachine import history

    db, user = ctx.db, ctx.user
    params = ctx.params
    save_params = params.get("save")
    if isinstance(save_params, dict) and save_params.get("rebuild"):
        row = _own_saved(db, user, uuid.UUID(str(save_params["rebuild"])))
        ctx.step("building")
        if _awaits_counting(row):
            _recount(db, user, row, _saved_period(row))
        return {"report_id": str(row.id), "saved": True, "available": bool(row.data.get("available"))}
    period = periods.resolve(db, history.scope(db, user), str(params["spec"]))
    wanted = (str(params.get("start_day")), str(params.get("end_day")))
    if (period.start_day.isoformat(), period.end_day.isoformat()) != wanted:
        # a relative period ("ago", "first-year", an edited era) that moved since it was asked for: keep the days
        period = Period(spec=period.spec, kind=period.kind, start_day=date.fromisoformat(wanted[0]),
                        end_day=date.fromisoformat(wanted[1]), label=period.label, precision=period.precision,
                        subject_id=period.subject_id)  # fmt: skip
    ctx.step("building")
    data = _build(db, user, period)
    if isinstance(save_params, dict):
        replace = save_params.get("replace_id")
        row = _store(db, user, period, _label(save_params.get("label"), period), data,
                     replace_id=uuid.UUID(replace) if replace else None,
                     confirm_replace=bool(save_params.get("confirm_replace")))  # fmt: skip
        return {"report_id": str(row.id), "saved": True, "available": True}
    return {"report": _present(user, data, generated_at=utc_iso(utcnow()), saved=False, id=None, label=None),
            "available": bool(data.get("available"))}  # fmt: skip


jobs.register("rewind", _job_handler)


# --- reading saved reports ------------------------------------------------------------------------------------------


def _awaits_counting(row: RewindReport) -> bool:
    """History this report was counted from was deleted since (``rewind.report.history_deleted``): its numbers are gone
    and it's counted again when it's opened."""
    return bool((row.data or {}).get("rebuild"))


def _saved_period(row: RewindReport) -> Period:
    """The period a saved report is of, as it was named then."""
    named = (row.data or {}).get("historical", {}).get("period") or {}
    subject = named.get("subject_id")
    return Period(spec=str(named.get("spec") or f"{row.first_day}..{row.last_day}"), kind=str(named.get("kind") or "range"),
                  start_day=row.first_day, end_day=row.last_day, label=str(named.get("label") or row.label or ""),
                  precision=str(named.get("precision") or "range"),
                  subject_id=uuid.UUID(subject) if subject else None)  # fmt: skip


def _count_again(db: Session, user: User, row: RewindReport) -> bool:
    """Counts a report again after a deletion, now or (a long period) in a job; False while that job has to run."""
    period = _saved_period(row)
    if _large(db, user, period):
        _job(db, user, period, {"rebuild": str(row.id)})
        return False
    _recount(db, user, row, period)
    return True


def _recount(db: Session, user: User, row: RewindReport, period: Period) -> None:
    title_then = ((row.data or {}).get("historical") or {}).get("title")
    data = _build(db, user, period)
    if title_then:
        data["historical"]["title"] = title_then
    row.data, row.tz, row.generated_at, row.stale_at = data, data["historical"]["tz"], utcnow(), None
    db.flush()


def _headline(row: RewindReport) -> dict[str, Any]:
    from sonara.services.rewind import report

    data = row.data or {}
    waiting = _awaits_counting(row)
    totals = data.get("totals") or {}
    historical = data.get("historical") or {}
    return {"id": str(row.id), "label": row.label, "title": historical.get("title"),
            "period": historical.get("period"), "first_day": row.first_day.isoformat(),
            "last_day": row.last_day.isoformat(), "tz": row.tz, "available": bool(data.get("available")),
            "plays": None if waiting else int(totals.get("plays") or 0),
            "minutes": None if waiting else int(totals.get("listening_ms") or 0) // 60_000,
            "artists": None if waiting else int(totals.get("artists") or 0), "recounting": waiting,
            "counted_before": report.counted_before(data), "generated_at": utc_iso(row.generated_at),
            "created_at": utc_iso(row.created_at), "stale": row.stale_at is not None,
            "stale_at": utc_iso(row.stale_at)}  # fmt: skip


def _saved_query(user: User) -> Any:
    return select(RewindReport).where(RewindReport.user_id == user.id, RewindReport.kind == "custom",
                                      RewindReport.period_key.startswith(SAVED_PREFIX))  # fmt: skip


def list_saved(db: Session, user: User, *, limit: int = 50, offset: int = 0) -> dict[str, Any]:
    """The person's saved historical Rewinds, newest saved first, with headline numbers."""
    query = _saved_query(user)
    total = int(db.scalar(select(func.count()).select_from(query.subquery())) or 0)
    rows = db.scalars(query.order_by(RewindReport.created_at.desc(), RewindReport.id.desc()).offset(offset)
                      .limit(limit))  # fmt: skip
    return {"items": [_headline(r) for r in rows], "total": total}


def get(db: Session, user: User, report_id: uuid.UUID) -> dict[str, Any]:
    """A saved report as the person sees it (their current card choices apply)."""
    from sonara.services.rewind import report

    row = _own_saved(db, user, report_id)
    waiting = _awaits_counting(row) and not _count_again(db, user, row)
    data = dict(row.data or {})
    if waiting:
        data = {"version": report.REPORT_VERSION, "kind": "custom", "available": False, "cards": [], "totals": {},
                "personality": None, "historical": data.get("historical") or {}}  # fmt: skip
    return _present(user, data, id=str(row.id), label=row.label, saved=True, finalized=True, recounting=waiting,
                    generated_at=utc_iso(row.generated_at), created_at=utc_iso(row.created_at),
                    stale=row.stale_at is not None, stale_at=utc_iso(row.stale_at),
                    counted_before=report.counted_before(data))  # fmt: skip


def delete(db: Session, user: User, report_id: uuid.UUID) -> None:
    from sonara.services import audit

    row = _own_saved(db, user, report_id)
    db.delete(row)
    db.flush()
    audit.record(
        db, "timemachine.rewind.delete", actor=user, target_type="rewind_report", target_id=report_id
    )


# --- sharing --------------------------------------------------------------------------------------------------------

_DURATION_KEYS = ("minutes", "hours", "previous_minutes", "estimated_minutes", "listening_ms", "duration_ms")
_TIME_KEYS = ("played_at", "generated_at")


def _without(value: Any, drop: tuple[str, ...]) -> Any:
    if isinstance(value, dict):
        return {k: _without(v, drop) for k, v in value.items() if k not in drop}
    if isinstance(value, list):
        return [_without(v, drop) for v in value]
    return value


def _days_only(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            k: (v[:10] if k in _TIME_KEYS and isinstance(v, str) else _days_only(v)) for k, v in value.items()
        }
    if isinstance(value, list):
        return [_days_only(v) for v in value]
    return value


def share_snapshot(
    db: Session, user: User, subject_id: uuid.UUID | None, redactions: dict[str, bool]
) -> dict[str, Any]:
    """The frozen snapshot of a saved historical Rewind for an in-instance share: its period, name, headline totals,
    cards and personality (when the person shows it). Library, quality and Sonara Watch insights stay private.
    Redactions: ``durations`` drops listening time, ``exact_timestamps`` keeps only days, ``source_names`` keeps only
    whether plays were Sonara's or imported, ``chapter_names`` replaces a chapter's name with its dates."""
    if subject_id is None:
        raise NotFound("Saved Rewind not found.")
    shown = get(db, user, subject_id)
    historical = dict(shown.get("historical") or {})
    period = dict(historical.get("period") or {})
    name = shown.get("label") or historical.get("title")
    if redactions.get("chapter_names") and period.get("kind") == "chapter":
        span = f"{period.get('start_day')} to {period.get('end_day')}"
        period["label"] = span
        name = f"Rewind: {span}"
        historical["title"] = name
    sources = historical.get("sources") or []
    if redactions.get("source_names"):
        sources = [{"kind": s.get("kind"), "plays": s.get("plays")} for s in sources]
    snapshot: dict[str, Any] = {
        "kind": "rewind", "name": name, "period": period, "title": historical.get("title"),
        "totals": shown.get("totals") or {}, "cards": shown.get("cards") or [],
        "personality": shown.get("personality"), "available": bool(shown.get("available")),
        "coverage": {"state": (historical.get("coverage") or {}).get("state")}, "sources": sources,
        "generated_at": shown.get("generated_at"),
    }  # fmt: skip
    if redactions.get("durations"):
        snapshot["cards"] = [c for c in snapshot["cards"] if not (isinstance(c, dict)
                                                                  and c.get("type") == "listening_time")]  # fmt: skip
        snapshot = _without(snapshot, _DURATION_KEYS)
    if redactions.get("exact_timestamps"):
        snapshot = _days_only(snapshot)
    return snapshot


shares.register_subject("rewind", share_snapshot)
