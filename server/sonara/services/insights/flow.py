"""Insights in Sonara Flow (decisions §16): what workflows may read of a report that was made, and who they make one for
(``services/flow/nodes/actions_insights.py`` calls this).

* **Personal data only in personal workflows.** People with ``flow.manage`` can open other people's runs. A system
  workflow gets reports about the server alone: one with a widget about somebody's own listening, or one of a module's,
  is refused (:func:`for_system`), and ``trigger.report`` is nothing to it.
* **Numbers aren't kept in a run.** A step's output has ids, codes and links. What a report counted is read from the
  report itself when an expression or a condition asks for it (the entity ``report``, also behind a step that made one:
  ``nodes.<step>.report``), with the rights its reader has at that moment.
* **Numbers** are the totals of each widget: ``report.<widget>.<metric>``, ``<metric>_before``, ``<metric>_change`` (in
  points for rates and scores), ``<metric>_percent``, ``rows`` and ``currency``. What isn't known is null, never 0, and
  comparing with it is never true.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from typing import Any

from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, SonaraError
from sonara.models import Genre, InsightsReportRun, User
from sonara.services.insights import config, preferences
from sonara.services.insights.query import datasets

__all__ = ["MEASURES", "active", "currency", "for_system", "genre_values", "link", "number", "numbers_of", "run_values",
           "widgets_of"]  # fmt: skip

PERMISSION = "library.stream"  # what every page of Insights needs
# what a condition may compare: the key a number has behind its metric's name
MEASURES = {"value": "", "before": "_before", "change": "_change", "percent": "_percent"}
PERSONAL = ("This has numbers about somebody's own listening, or a module's. Workflows of the whole server only use "
            "reports about the server.")  # fmt: skip


def active(db: Session, user: User | None) -> bool:
    """Whether Insights is on, for the server and (``user``) for the person."""
    return config.enabled(db) and (user is None or preferences.get(db, user.id).enabled)


def link(run: InsightsReportRun) -> str:
    """The page that shows a run."""
    if run.report_id is not None:
        return f"/insights/reports/{run.report_id}?run={run.id}"
    return f"/insights/reports?run={run.id}"


# --- what a system workflow may have --------------------------------------------------------------------------------------


def for_system(widgets: Iterable[Any]) -> None:
    """Refuse (Conflict) a report or a dashboard that isn't about the server alone."""
    from sonara.services.insights import widgets as widget_rules

    shown = list(widgets)
    needs = widget_rules.needs_of(shown)
    if needs.personal or not needs.administrative or any(w.type == "module" for w in shown):
        raise Conflict(PERSONAL, details={"reason": "personal_data"})


def widgets_of(run: InsightsReportRun) -> list[Any]:
    """The widgets a run was made with."""
    from sonara.services.insights import reports

    return list(reports.stored((run.data or {}).get("config")).widgets)


def _about_the_server(answer: Mapping[str, Any]) -> bool:
    ds = datasets.get(str((answer.get("query") or {}).get("dataset") or ""))
    return ds is not None and ds.scope != "personal" and not ds.listening


# --- a report that was made ----------------------------------------------------------------------------------------------


def _readable(db: Session, run_id: uuid.UUID, viewer: User | None) -> InsightsReportRun | None:
    """The run, if ``viewer`` may open it now (None, a system workflow: only one about the server)."""
    from sonara.services.insights import report_runs

    if not active(db, viewer):
        return None
    if viewer is None:
        run = db.get(InsightsReportRun, run_id)
        return run if run is not None and run.scope == "administrative" else None
    if not viewer.has_permission(PERMISSION):
        return None
    try:
        return report_runs.open_run(db, viewer, run_id)
    except SonaraError:  # not theirs, or a permission is gone
        return None


def numbers_of(run: InsightsReportRun, viewer: User | None) -> dict[str, dict[str, Any]]:
    """The totals of a run's widgets that ``viewer`` (None: a system workflow) may have."""
    from sonara.services.insights import frozen, report_runs

    answers = report_runs.answers_of(run, viewer.id if viewer is not None else None)
    if viewer is None:
        answers = [a for a in answers if _about_the_server(a)]
    return frozen.numbers(answers)


def run_values(db: Session, run_id: uuid.UUID, viewer: User | None) -> dict[str, Any] | None:
    """The ``report`` entity (its keys: ``services/flow/entities.py``)."""
    from sonara.core.timeutil import utc_iso
    from sonara.services.insights import reports

    run = _readable(db, run_id, viewer)
    if run is None:
        return None
    numbers = numbers_of(run, viewer) if run.status == "ready" else {}
    reader_id = viewer.id if viewer is not None else None
    period, warnings = reports.period_of(run, reader_id), reports.warnings_of(run, reader_id)
    return {
        **numbers, "widgets": numbers, "id": str(run.id), "report_id": str(run.report_id) if run.report_id else None,
        "title": run.title, "scope": run.scope, "status": run.status, "warnings": len(warnings),
        "from": period.get("from"), "to": period.get("to"), "currency": currency(numbers), "url": link(run),
        "finished_at": utc_iso(run.finished_at) if run.finished_at is not None else None,
    }  # fmt: skip


def currency(numbers: Mapping[str, Mapping[str, Any]]) -> str | None:
    """The currency of a report's amounts, when they have one in common."""
    found = {str(n["currency"]) for n in numbers.values() if n.get("currency")}
    return found.pop() if len(found) == 1 else None


def number(
    values: Mapping[str, Any] | None, widget: str, metric: str, measure: str = "value"
) -> float | None:
    """One number of a report (:func:`run_values`): a metric's total, or how it changed. None: not known."""
    found = ((values or {}).get("widgets") or {}).get(widget) or {}
    value = found.get(f"{metric}{MEASURES[measure]}")
    return value if isinstance(value, int | float) and not isinstance(value, bool) else None


# --- genres ---------------------------------------------------------------------------------------------------------------


def genre_values(db: Session, genre_id: uuid.UUID) -> dict[str, Any] | None:
    """The ``genre`` entity."""
    genre = db.get(Genre, genre_id)
    if genre is None:
        return None
    family = db.get(Genre, genre.parent_id) if genre.parent_id is not None else None
    return {
        "id": str(genre.id),
        "name": genre.name,
        "family": family.name if family is not None else genre.name,
    }
