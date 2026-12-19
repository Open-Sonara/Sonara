"""Saved reports (decisions §14.2, spec 58.38 and 58.47): a list of widgets with one period, one comparison and one filter,
made when asked or by a schedule.

::

    {"widgets": [<widget>, …], "period": null, "compare": "previous", "filters": null}

``widgets.py`` says what a widget is. ``period`` null: what had just ended when it runs (``report_schedule.finished_before``).
``report_runs.py`` makes the results and keeps them; this module has the definitions and who gets them.

**Whose.** A report about the person's own listening goes to them; to others only when they add them one by one
(:func:`add_recipient`), and these can say no. ``scope`` ``administrative``: it has numbers that need a permission; only who
holds it can make, get or open it. Rights are looked at when a report runs, when it is delivered and whenever somebody opens
a run, never once and for all.

**Delivery** is a notification with a link (so also Discord, webhooks and modules, with the person's quiet hours). It says
nothing about what is in the report and has no file attached; Sonara sends no email.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable, Sequence
from typing import Any

from pydantic import Field
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from sonara import __version__
from sonara.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import InsightsReport, InsightsReportRecipient, InsightsReportRun, ScheduledTask, User
from sonara.services.insights import config as settings
from sonara.services.insights import (
    dashboards,
    portable,
    report_schedule,
    report_templates,
    widgets,
)
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.schema import Compare, Period, parse
from sonara.services.insights.widgets import Frame, Needs, Widget

__all__ = [
    "FORMATS",
    "MAX_RECIPIENTS",
    "Config",
    "add_recipient",
    "advice",
    "answer_invitation",
    "can_open",
    "create",
    "delete",
    "duplicate",
    "export_file",
    "frame_of",
    "from_template",
    "get",
    "import_file",
    "listing",
    "needs_of",
    "out",
    "period_of",
    "read_config",
    "received",
    "recipients",
    "remove_recipient",
    "run_summary",
    "search",
    "summary",
    "templates",
    "update_report",
    "warnings_of",
]

MAX_WIDGETS = 40
MAX_BYTES = 256 * 1024
MAX_RECIPIENTS = 50
NAME_MAX, DESCRIPTION_MAX = 120, 1000
KEEP_MIN, KEEP_MAX = 1, 500
FORMATS = ("pdf", "csv", "json", "jsonl")  # files made with every scheduled run
CHANGED = "This report was changed somewhere else. Load it again to see the changes."

# What went wrong with a run, and what to do about it (``last_error.advice``)
_ADVICE = {
    "forbidden": "Your account no longer has a permission this report needs. Ask an administrator for it, or take those "
                 "widgets out of the report.",
    "query_too_heavy": "Choose a shorter period or fewer details, then make it again.",
    "validation_error": "Something in the report doesn't work any more. Open it, look at the widgets with a message, and save it.",
    "insights_disabled": "Turn Insights on again, then make it again.",
    "cancelled": "Make it again when you want it.",
    "restored": "Look over the report and who gets it, then turn it on again.",
    "internal_error": "Sonara tried several times. Make it again later; if it goes on, an administrator finds the details in "
                      "Sonara's log.",
}  # fmt: skip


class _ConfigIn(widgets.Strict):
    widgets: list[Any] = Field(min_length=1, max_length=MAX_WIDGETS)
    period: Period | None = None
    compare: Compare | Period | None = None
    filters: dict[str, Any] | None = None


class Config(widgets.Strict):
    """What a report is made of."""

    widgets: list[Widget] = Field(default_factory=list)
    period: Period | None = None
    compare: Compare | Period | None = None
    filters: dict[str, Any] | None = None

    def dump(self) -> dict[str, Any]:
        """As it is stored."""
        return self.model_dump(mode="json", by_alias=True, exclude_none=True)


def advice(code: str | None) -> str:
    """What somebody can do about a run that failed."""
    return _ADVICE.get(str(code or ""), _ADVICE["internal_error"])


def read_config(raw: Any, path: str = "config") -> Config:
    """Read a definition strictly; ValidationFailed names the place (``config.widgets[2].query.metrics[0]``)."""
    plain = parse(_ConfigIn, raw if raw is not None else {}, path)
    found = Config(widgets=widgets.read_all(plain.widgets, f"{path}.widgets"), period=plain.period, compare=plain.compare,
                   filters=widgets.tree(plain.filters, f"{path}.filters"))  # fmt: skip
    if len(json.dumps(found.dump(), ensure_ascii=False).encode()) > MAX_BYTES:
        raise ValidationFailed({path: [f"a report may have {MAX_BYTES // 1024} KB"]})
    return found


def stored(raw: dict[str, Any] | None) -> Config:
    """What is stored, as far as it can still be read (a kind of widget from a newer version is left out)."""
    raw, kept = raw or {}, []
    for item in raw.get("widgets") or []:
        try:
            kept.append(widgets.read(item))
        except ValidationFailed:
            continue
    plain = {k: raw[k] for k in ("period", "compare", "filters") if raw.get(k) is not None}
    return Config.model_validate({**plain, "widgets": kept})


def frame_of(db: Session, user_id: uuid.UUID, config: Config, schedule: dict[str, Any] | None) -> Frame:
    """What its widgets share. The period it has when it says none depends on the schedule."""
    return Frame(config.period or report_schedule.finished_before(db, user_id, schedule), config.compare, config.filters)  # fmt: skip


def needs_of(config: Config) -> Needs:
    """What seeing a report takes (nothing is asked)."""
    return widgets.needs_of(config.widgets, config.filters)


def _scope(config: Config) -> str:
    needs = needs_of(config)
    return "administrative" if needs.administrative or needs.permissions else "personal"


# --- reading --------------------------------------------------------------------------------------------------------------


def get(db: Session, user: User, report_id: uuid.UUID) -> InsightsReport:
    """One of the person's own reports."""
    row = db.scalar(
        select(InsightsReport).where(InsightsReport.id == report_id, InsightsReport.user_id == user.id)
    )
    if row is None:
        raise NotFound("Report not found.")
    return row


def listing(db: Session, user: User) -> list[InsightsReport]:
    stmt = select(InsightsReport).where(InsightsReport.user_id == user.id)
    return list(db.scalars(stmt.order_by(func.lower(InsightsReport.name), InsightsReport.created_at)))


def search(db: Session, user: User, terms: str, limit: int = 5) -> list[InsightsReport]:
    """The person's reports with these words in their name."""
    stmt = select(InsightsReport).where(InsightsReport.user_id == user.id)
    for word in terms.split()[:8]:
        stmt = stmt.where(InsightsReport.name.icontains(word, autoescape=True))
    return list(db.scalars(stmt.order_by(func.lower(InsightsReport.name)).limit(limit)))


def period_of(run: InsightsReportRun, reader_id: uuid.UUID | None) -> dict[str, Any]:
    """The days a run is about, as this reader may know them (None: a system workflow, which sees the owner's)."""
    if reader_id is None or reader_id == run.user_id:
        return run.period or {}
    return ((run.data or {}).get("others") or {}).get("period") or {}


def warnings_of(run: InsightsReportRun, reader_id: uuid.UUID | None) -> list[dict[str, Any]]:
    """What went wrong with parts of a run. Others don't get these parts, and aren't told about them."""
    return list(run.warnings or ()) if reader_id is None or reader_id == run.user_id else []


def run_summary(run: InsightsReportRun | None, reader_id: uuid.UUID | None = None) -> dict[str, Any] | None:
    """A run in a list. ``reader_id``: who reads the list (None: its owner)."""
    if run is None:
        return None
    error = {**run.error, "advice": advice(run.error.get("code"))} if run.error else None
    origin = run.origin or {}
    return {"id": run.id, "report_id": run.report_id, "title": run.title, "scope": run.scope, "status": run.status,
            "period": period_of(run, reader_id) or None, "warnings": warnings_of(run, reader_id), "error": error, "keep": run.keep,
            "origin": origin.get("by") or "user", "dashboard_id": origin.get("dashboard_id"),
            "created_at": run.created_at, "finished_at": run.finished_at}  # fmt: skip


def _latest(
    db: Session, ids: Sequence[uuid.UUID], *, ready: bool = False, delivered: bool = False
) -> dict[uuid.UUID, InsightsReportRun]:
    """The newest run of each report (``ready``: the newest that was finished; ``delivered``: that went to others)."""
    if not ids:
        return {}
    stmt = select(InsightsReportRun).where(InsightsReportRun.report_id.in_(ids))
    if ready:
        stmt = stmt.where(InsightsReportRun.status == "ready")
    if delivered:
        stmt = stmt.where(InsightsReportRun.origin["sent"].as_boolean().is_(True))
    stmt = stmt.ext(distinct_on(InsightsReportRun.report_id)).order_by(
        InsightsReportRun.report_id, InsightsReportRun.created_at.desc(), InsightsReportRun.id.desc()
    )
    return {run.report_id: run for run in db.scalars(stmt) if run.report_id is not None}


def _facts(db: Session, rows: Sequence[InsightsReport]) -> list[dict[str, Any]]:
    """The reports of a list, with their runs, their next time and how many others get them."""
    ids = [row.id for row in rows]
    last, good = _latest(db, ids), _latest(db, ids, ready=True)
    upcoming = db.execute(select(ScheduledTask.entity_id, ScheduledTask.next_run_at).where(
        ScheduledTask.task_name == report_schedule.TASK, ScheduledTask.entity_id.in_(ids), ScheduledTask.enabled))  # fmt: skip
    times = {row[0]: row[1] for row in upcoming}
    counted = db.execute(select(InsightsReportRecipient.report_id, func.count()).where(
        InsightsReportRecipient.report_id.in_(ids), InsightsReportRecipient.status == "active"
    ).group_by(InsightsReportRecipient.report_id))  # fmt: skip
    others = {row[0]: row[1] for row in counted}
    found = []
    for row in rows:
        error = {**row.last_error, "advice": advice(row.last_error.get("code"))} if row.last_error else None
        found.append({
            "id": row.id, "name": row.name, "description": row.description, "scope": row.scope,
            "widgets": len((row.config or {}).get("widgets") or []), "schedule": row.schedule,
            "schedule_text": report_schedule.describe(db, row), "next_run_at": times.get(row.id), "enabled": row.enabled,
            "delivery": {"notify": bool((row.delivery or {}).get("notify", True))}, "formats": list(row.formats or []),
            "keep_runs": row.keep_runs, "recipients": others.get(row.id, 0), "last_run": run_summary(last.get(row.id)),
            "last_good_run": run_summary(good.get(row.id)), "last_run_at": row.last_run_at, "last_error": error,
            "version": row.version, "created_at": row.created_at, "updated_at": row.updated_at,
        })  # fmt: skip
    return found


def summaries(db: Session, rows: Sequence[InsightsReport]) -> list[dict[str, Any]]:
    """Reports in a list."""
    return _facts(db, rows)


def summary(db: Session, row: InsightsReport) -> dict[str, Any]:
    return _facts(db, [row])[0]


def out(ctx: Context, row: InsightsReport) -> dict[str, Any]:
    """A report to show or edit: its definition, the names of everything its filters name, what of that isn't there any
    more, and what its period is when it says none."""
    config = stored(row.config)
    names, gone = dashboards.describe(ctx, config.widgets, config.filters)
    automatic = report_schedule.finished_before(ctx.db, row.user_id, row.schedule)
    return {**summary(ctx.db, row), "config": config.dump(), "labels": names, "missing": gone,
            "titles": {w.id: widgets.title_of(w) for w in config.widgets}, "automatic_period": automatic.dump()}  # fmt: skip


# --- changing -------------------------------------------------------------------------------------------------------------


def _name(value: str) -> str:
    name = " ".join(value.split())
    if not 1 <= len(name) <= NAME_MAX:
        raise ValidationFailed({"name": [f"needs 1 to {NAME_MAX} characters"]})
    return name


def _formats(value: Iterable[str]) -> list[str]:
    found = list(dict.fromkeys(value))
    if strange := [f for f in found if f not in FORMATS]:
        raise ValidationFailed({"formats": [f"{strange[0]!r} is none of {', '.join(FORMATS)}"]})
    return found


def _keep(value: int) -> int:
    if not KEEP_MIN <= value <= KEEP_MAX:
        raise ValidationFailed({"keep_runs": [f"is a number from {KEEP_MIN} to {KEEP_MAX}"]})
    return value


def _room(db: Session, user: User) -> None:
    db.scalar(select(User.id).where(User.id == user.id).with_for_update())  # so nobody passes the limit twice
    most = settings.settings(db).max_reports
    count = db.scalar(select(func.count()).where(InsightsReport.user_id == user.id)) or 0
    if count >= most:
        raise Conflict(
            f"You can keep {most} reports. Delete one you no longer need.", details={"limit": most}
        )


def _check(
    ctx: Context,
    config: Config,
    schedule: dict[str, Any] | None,
    before: Config | None = None,
    path: str = "config",
) -> None:
    """Whether what is new in a definition can be saved: the fields, the permissions, the ids, the way it is drawn."""
    widgets.check_page(ctx, frame_of(ctx.db, ctx.user_id, config, schedule),
                       [(w, f"{path}.widgets[{i}]") for i, w in enumerate(config.widgets)], path=path,
                       before=before.widgets if before is not None else (),
                       before_filters=before.filters if before is not None else None)  # fmt: skip


def _add(
    ctx: Context,
    *,
    name: str,
    description: str = "",
    config: Config,
    schedule: dict[str, Any] | None = None,
    enabled: bool = True,
    notify: bool = True,
    formats: Iterable[str] = (),
    keep_runs: int = 12,
) -> InsightsReport:
    db = ctx.db
    _room(db, ctx.user)
    row = InsightsReport(user_id=ctx.user_id, name=_name(name), description=description.strip()[:DESCRIPTION_MAX],
                         scope=_scope(config), config=config.dump(), schedule=schedule, enabled=enabled,
                         delivery={"notify": notify}, formats=_formats(formats), keep_runs=_keep(keep_runs))  # fmt: skip
    db.add(row)
    db.flush()
    db.refresh(row)
    report_schedule.sync(db, row)
    return row


def create(
    ctx: Context,
    *,
    name: str,
    config: Any,
    description: str = "",
    schedule: Any = None,
    enabled: bool = True,
    notify: bool = True,
    formats: Iterable[str] = (),
    keep_runs: int = 12,
) -> InsightsReport:
    """A new report. ``schedule``: ``report_schedule.validate``'s; ``formats``: files made with every scheduled run."""
    read, times = read_config(config), report_schedule.validate(schedule)
    _check(ctx, read, times)
    return _add(ctx, name=name, description=description, config=read, schedule=times, enabled=enabled, notify=notify,
                formats=formats, keep_runs=keep_runs)  # fmt: skip


def update_report(ctx: Context, report_id: uuid.UUID, *, version: int, **changes: Any) -> InsightsReport:
    """Change what is given (``name``, ``description``, ``config``, ``schedule`` (None: only on request), ``enabled``,
    ``notify``, ``formats``, ``keep_runs``). ``version``: the one it was made from (Conflict when there is a newer one)."""
    db = ctx.db
    row = get(db, ctx.user, report_id)
    db.refresh(row, with_for_update=True)
    if row.version != version:
        raise Conflict(CHANGED, details={"current_version": row.version})
    times = report_schedule.validate(changes["schedule"]) if "schedule" in changes else row.schedule
    if changes.get("name") is not None:
        row.name = _name(changes["name"])
    if changes.get("description") is not None:
        row.description = changes["description"].strip()[:DESCRIPTION_MAX]
    if changes.get("config") is not None:
        read = read_config(changes["config"])
        _check(ctx, read, times, stored(row.config))
        row.config, row.scope = read.dump(), _scope(read)
    if changes.get("notify") is not None:
        row.delivery = {"notify": bool(changes["notify"])}
    if changes.get("formats") is not None:
        row.formats = _formats(changes["formats"])
    if changes.get("keep_runs") is not None:
        row.keep_runs = _keep(changes["keep_runs"])
    enabled = row.enabled if changes.get("enabled") is None else bool(changes["enabled"])
    moved = times != row.schedule or enabled != row.enabled
    if enabled and not row.enabled and (row.last_error or {}).get("code") == "restored":
        row.last_error = None  # they looked over it (services/insights/vault.py)
    row.schedule, row.enabled = times, enabled
    row.version += 1
    db.flush()
    db.refresh(row)
    if moved:
        report_schedule.sync(db, row)
    return row


def duplicate(ctx: Context, report_id: uuid.UUID, name: str | None = None) -> InsightsReport:
    """A copy to change: nobody else gets it, and it doesn't run by itself until it's turned on."""
    row = get(ctx.db, ctx.user, report_id)
    called = _name(name) if name else f"{row.name[: NAME_MAX - 7]} (copy)"
    return _add(ctx, name=called, description=row.description, config=stored(row.config), schedule=row.schedule,
                enabled=row.schedule is None, notify=bool((row.delivery or {}).get("notify", True)),
                formats=row.formats or (), keep_runs=row.keep_runs)  # fmt: skip


def delete(ctx: Context, report_id: uuid.UUID) -> None:
    """Delete a report and its runs, except for those that are kept. The report stays in the recycle bin for a while."""
    from sonara.services.insights import report_runs
    from sonara.services.vault import recycle

    db = ctx.db
    row = get(db, ctx.user, report_id)
    recycle.bin_delete(db, "insights_report", row, actor_id=ctx.user_id)
    report_schedule.remove(db, row.id)
    report_runs.forget(db, row)
    db.delete(row)
    db.flush()


# --- who else gets it -----------------------------------------------------------------------------------------------------


def can_open(user: User, permissions: Iterable[str]) -> bool:
    """Whether somebody may read what was counted with these permissions now."""
    return (
        user.is_active
        and user.has_permission("library.stream")
        and all(user.has_permission(p) for p in permissions)
    )


def recipients(db: Session, report: InsightsReport) -> list[dict[str, Any]]:
    """Who gets a report: ``[{user, status, can_open, added_at}]``. ``can_open`` false: they don't get it as long as their
    account can't see its numbers."""
    wanted = needs_of(stored(report.config)).permissions
    rows = db.execute(
        select(InsightsReportRecipient, User).join(User, User.id == InsightsReportRecipient.user_id)
        .where(InsightsReportRecipient.report_id == report.id).order_by(func.lower(User.display_name), User.id)
    )  # fmt: skip
    return [{"user": user, "status": entry.status, "can_open": can_open(user, wanted), "added_at": entry.added_at}
            for entry, user in rows]  # fmt: skip


def add_recipient(ctx: Context, report_id: uuid.UUID, user_id: uuid.UUID) -> None:
    """Let somebody get this report from now on. Who declined stays declined: only they can change that."""
    db = ctx.db
    report = get(db, ctx.user, report_id)
    db.refresh(report, with_for_update=True)
    person = db.scalar(
        select(User).where(User.id == user_id, User.is_active.is_(True), User.kind == "person")
    )
    if person is None:
        raise ValidationFailed({"user_id": ["is nobody on this server"]})
    if person.id == ctx.user_id:
        raise ValidationFailed({"user_id": ["is you: your reports come to you anyway"]})
    if not can_open(person, needs_of(stored(report.config)).permissions):
        raise ValidationFailed(
            {"user_id": ["can't see the numbers in this report: they need the same permissions"]}
        )
    there = db.get(InsightsReportRecipient, (report.id, person.id))
    if there is not None:
        return
    count = db.scalar(select(func.count()).where(InsightsReportRecipient.report_id == report.id)) or 0
    if count >= MAX_RECIPIENTS:
        raise Conflict(f"A report can go to {MAX_RECIPIENTS} people.", details={"limit": MAX_RECIPIENTS})
    db.add(
        InsightsReportRecipient(report_id=report.id, user_id=person.id, status="active", added_at=utcnow())
    )
    db.flush()


def remove_recipient(ctx: Context, report_id: uuid.UUID, user_id: uuid.UUID) -> None:
    """They get it no longer, and can't open its runs any more. If they declined, that is remembered by nobody then."""
    report = get(ctx.db, ctx.user, report_id)
    entry = ctx.db.get(InsightsReportRecipient, (report.id, user_id))
    if entry is None:
        raise NotFound("They don't get this report.")
    if entry.status == "declined":
        raise Conflict("They don't want this report. The entry stays, so it isn't sent to them again.")
    ctx.db.delete(entry)
    ctx.db.flush()


def received(db: Session, user: User) -> list[dict[str, Any]]:
    """The reports somebody else lets this person have, also those they declined: ``[{id, name, description, owner, scope,
    status, schedule_text, last_run}]``."""
    from sonara.services.insights import report_runs

    rows = db.execute(
        select(InsightsReport, InsightsReportRecipient, User)
        .join(InsightsReportRecipient, InsightsReportRecipient.report_id == InsightsReport.id)
        .join(User, User.id == InsightsReport.user_id)
        .where(InsightsReportRecipient.user_id == user.id, User.is_active.is_(True))
        .order_by(func.lower(InsightsReport.name), InsightsReport.id)
    ).all()  # fmt: skip
    runs = _latest(db, [report.id for report, _, _ in rows], ready=True, delivered=True)
    found = []
    for report, entry, owner in rows:
        run = runs.get(report.id) if entry.status == "active" else None
        if run is not None and (
            run.created_at < entry.added_at
            or not can_open(user, run.permissions)
            or not report_runs.open_to_others(db, run)
        ):
            run = None
        found.append({"id": report.id, "name": report.name, "description": report.description, "owner": owner,
                      "scope": report.scope, "status": entry.status, "added_at": entry.added_at,
                      "schedule_text": report_schedule.describe(db, report) if report.enabled else None,
                      "last_run": run_summary(run, user.id)})  # fmt: skip
    return found


def answer_invitation(db: Session, user: User, report_id: uuid.UUID, accept: bool) -> None:
    """A recipient says no, or yes again."""
    entry = db.get(InsightsReportRecipient, (report_id, user.id))
    if entry is None:
        raise NotFound("Report not found.")
    entry.status = "active" if accept else "declined"
    db.flush()


# --- templates and files --------------------------------------------------------------------------------------------------


def templates(ctx: Context) -> list[dict[str, Any]]:
    """The built-in templates for this person (``report_templates.py``): what each shows, when it runs, and what of it isn't
    there."""
    found = []
    for item in report_templates.TEMPLATES:
        made = report_templates.build(ctx, item)
        if made.forbidden and not made.widgets:
            continue  # nothing in it is for this person
        found.append({"key": item.key, "name": item.name, "description": item.description, "schedule": dict(item.schedule),
                      "available": bool(made.widgets), "widgets": [w["title"] for w in made.widgets],
                      "left_out": made.left_out})  # fmt: skip
    return found


def from_template(
    ctx: Context, key: str, name: str | None = None, *, scheduled: bool = False
) -> tuple[InsightsReport, list[dict[str, str]]]:
    """A new report from a built-in template, and what had to be left out. ``scheduled``: it runs by itself, as the
    template suggests."""
    item = report_templates.get(key)
    if item is None:
        raise NotFound("Template not found.")
    made = report_templates.build(ctx, item)
    if not made.widgets:
        if made.forbidden:
            raise Forbidden("You don't have permission to see what this report shows.")
        raise Conflict(
            made.left_out[0]["reason"] if made.left_out else "There is nothing in this template yet."
        )
    schedule = report_schedule.validate(dict(item.schedule)) if scheduled else None
    row = _add(ctx, name=name or item.name, description=item.description, config=read_config(made.config),
               schedule=schedule)  # fmt: skip
    return row, made.left_out


def export_file(ctx: Context, report_id: uuid.UUID) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The report as a file for another person or server, and what stays here (``portable.pack``)."""
    row = get(ctx.db, ctx.user, report_id)
    packed = portable.pack(ctx, stored(row.config).dump())
    times = {k: v for k, v in row.schedule.items() if k != "timezone"} if row.schedule else None
    made = {"format": portable.FORMAT, "format_version": portable.FORMAT_VERSION, "kind": "report", "name": row.name,
            "description": row.description, "config": packed.config, "entities": packed.entities, "schedule": times,
            "min_sonara": __version__}  # fmt: skip
    return made, packed.left_out


def import_file(
    ctx: Context, raw: Any, *, name: str | None = None, preview: bool = False
) -> tuple[InsightsReport | None, dict[str, Any]]:
    """A report from a file. It doesn't run by itself until it's turned on. The second part says what to look at, as for
    dashboards. ``preview``: only that, nothing is made."""
    file = portable.read_file(raw, "report")
    times = report_schedule.validate(file.schedule)
    unpacked = portable.unpack(ctx, file.config, file.entities)
    config = read_config(unpacked.config, "file.config")
    frame = frame_of(ctx.db, ctx.user_id, config, times)
    review = {"name": name or file.name, "widgets": len(config.widgets), "unmatched": unpacked.unmatched,
              "problems": widgets.problems(ctx, config.widgets, frame), "schedule": times}  # fmt: skip
    if preview:
        return None, review
    row = _add(ctx, name=name or file.name, description=file.description, config=config, schedule=times,
               enabled=times is None)  # fmt: skip
    return row, review
