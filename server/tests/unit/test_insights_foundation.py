"""Phase 43, without a database: Insights' vocabularies agree everywhere they're written (tables, registry, datasets,
hooks, Sonara Flow, realtime, notifications, API keys, Celery), and what people read names nothing internal."""

from __future__ import annotations

import importlib
import re
import string
import threading
from typing import Any

import pytest
from sqlalchemy import CheckConstraint

from sonara.db.base import Base
from sonara.services.insights import jobs, notify, registry, signals, widgets
from sonara.services.insights.query import datasets, periods, refs, schema


def _values(table: str, column: str) -> set[str]:
    """What a column's CHECK allows."""
    for constraint in Base.metadata.tables[table].constraints:
        if isinstance(constraint, CheckConstraint) and constraint.name is not None:
            text = str(constraint.sqltext)
            if text.startswith(f"{column} IN ("):
                return set(re.findall(r"'([^']+)'", text))
    raise AssertionError(f"{table}.{column} has no vocabulary")


@pytest.mark.parametrize(
    ("table", "column", "codes"),
    [
        ("insights_reports", "scope", registry.REPORT_SCOPES),
        ("insights_report_runs", "status", registry.RUN_STATUSES),
        ("insights_report_recipients", "status", registry.RECIPIENT_STATUSES),
        ("insights_exports", "kind", registry.EXPORT_KINDS),
        ("insights_exports", "format", registry.EXPORT_FORMATS),
        ("insights_exports", "status", registry.EXPORT_STATUSES),
        ("insights_shares", "kind", registry.SHARE_KINDS),
        ("insights_links", "kind", registry.LINK_KINDS),
        ("insights_links", "mode", registry.LINK_MODES),
        ("insights_profiles", "visibility", registry.PROFILE_VISIBILITIES),
        ("insights_achievements", "basis", registry.ACHIEVEMENT_BASES),
        ("insights_extension_results", "kind", registry.EXTENSION_KINDS),
        ("insights_jobs", "kind", registry.JOB_LABELS),
        ("insights_jobs", "kind", registry.JOB_OWNERS),
        ("insights_jobs", "status", registry.JOB_STATUSES),
        ("insights_jobs", "origin", registry.JOB_ORIGINS),
    ],
)
def test_tables_and_registry_have_the_same_words(table: str, column: str, codes: object) -> None:
    assert _values(table, column) == set(codes)  # type: ignore[call-overload]


def test_every_dataset_is_complete_and_explained() -> None:
    """Also for the datasets other builders add: units and definitions exist, names are plain, entities can be named,
    what adds up says so, and administrative data has a permission of its own."""
    found = list(datasets.all_datasets())
    assert "history_days" in [d.key for d in found]
    for ds in found:
        datasets._validate(ds)
        assert re.fullmatch(r"[a-z][a-z0-9_]*", ds.key), ds.key
        assert ds.description and ds.description.endswith("."), f"{ds.key} needs a sentence"
        for metric in ds.metrics:
            assert metric.explained_by() or metric.description, (
                f"{ds.key}.{metric.key} isn't explained anywhere"
            )
        for part in (*ds.dimensions, *ds.fields):
            if part.entity is not None:
                refs.entity(part.entity)
            assert part.label[:1].isupper(), f"{ds.key}.{part.key}"
        for dimension in ds.dimensions:
            if dimension.kind in ("cyclic", "bucket"):
                assert dimension.values, f"{ds.key}.{dimension.key} has an order, so it lists its values"
            if ds.scope != "administrative":
                assert dimension.subject != "person", (
                    f"{ds.key}.{dimension.key}: nobody sees others' listening"
                )


def test_long_lists_of_filter_fields_have_headings() -> None:
    """More than 15 fields are a list to search in; the headings say where to look."""
    long = [ds for ds in datasets.all_datasets() if len(ds.filter_fields()) > 15]
    assert {"listening", "sessions", "usage", "library"} <= {ds.key for ds in long}
    for ds in long:
        assert [f.key for f in ds.filter_fields().values() if not f.group] == [], ds.key
        labels = [(f.group, f.label) for f in ds.filter_fields().values()]
        assert len(labels) == len(set(labels)), f"{ds.key} has two fields with one name under a heading"


def test_a_term_explains_only_the_metric_it_is_about() -> None:
    """Datasets share keys: a completed download isn't a play heard to the end."""
    assert datasets.Metric("completed", "Completed plays").explained_by() == "completed"
    own = datasets.Metric("completed", "Completed", description="Files that arrived.")
    assert own.explained_by() is None
    assert datasets.Metric("files", "Files").explained_by() is None
    named = datasets.Metric("first", "First plays", definition="discovery", description="By day.")
    assert named.explained_by() == "discovery"


def test_every_ready_made_widget_asks_something_that_can_be_drawn() -> None:
    """Also for those of the other areas: the question fits its dataset and the way it is drawn."""
    found = widgets.all_presets()
    assert "listening_calendar" in [p.key for p in found]
    for item in found:
        query = item.question()  # ValidationFailed: not a question
        ds = datasets.get(query.dataset)
        assert ds is not None, f"{item.key} asks {query.dataset}, which isn't there"
        assert all(ds.metric(m) for m in query.metrics), item.key
        assert all(ds.dimension(d) for d in query.dimensions), item.key
        assert widgets.reasons(item.type, query) == [], item.key
        assert item.title[:1].isupper() and item.description.endswith("."), item.key


def test_why_a_question_cannot_be_drawn_that_way() -> None:
    def reasons(kind: str, metrics: list[str], dimensions: list[str]) -> list[str]:
        return widgets.reasons(
            kind, schema.InsightsQuery(dataset="history_days", metrics=metrics, dimensions=dimensions)
        )

    assert reasons("donut", ["plays"], ["origin"]) == []
    assert reasons("stat", ["plays", "skips"], []) == []
    assert reasons("donut", ["active_days"], ["origin"]) == [
        "Donut shows parts of a whole, and Active days can't be added up."
    ]
    assert reasons("line", ["plays"], ["weekday"]) == []  # Monday to Sunday run in order, too
    assert reasons("line", ["plays"], ["origin"]) == [
        "Line chart needs something that runs in order, such as days, months or hours of the day."
    ]
    assert reasons("stat", ["plays"], ["day"]) == []  # the number, and how it went
    assert reasons("heatmap", ["plays"], ["weekday"]) == ["Heatmap takes 2 groupings, not 1."]
    assert reasons("text", ["plays"], []) == ["Text shows no numbers."]


def test_ready_made_widgets_are_registered_once_and_leave_the_period_to_the_dashboard() -> None:
    asked = {"dataset": "history_days", "metrics": ["plays"]}
    with pytest.raises(ValueError, match="registered already"):
        widgets.preset("listening_calendar", "Other", "stat", asked, group="time", description="x.")
    with pytest.raises(ValueError, match="the dashboard's"):
        widgets.preset("x", "X", "stat", {**asked, "compare": "previous"}, group="time", description="x.")
    with pytest.raises(ValueError, match="isn't a widget"):
        widgets.preset("x", "X", "text", asked, group="time", description="x.")
    assert widgets.get("x") is None


def test_a_metric_says_when_the_term_with_its_name_is_about_something_else() -> None:
    """ "Completed plays" doesn't explain a completed download, a workflow's run or what players report."""
    for key, names in {
        "acquisition": ("completed",),
        "flow": ("completed", "partial"),
        "server": ("starts",),
    }.items():
        dataset = datasets.get(key)
        assert dataset is not None
        for name in names:
            metric = dataset.metric(name)
            assert name in registry.DEFINITIONS and metric is not None
            assert metric.explained_by() is None and metric.description, f"{key}.{name}"
    history = datasets.get("history_days")
    assert history is not None and history.metric("completed").explained_by() == "completed"  # type: ignore[union-attr]


def test_definitions_are_sentences_with_known_numbers_in_them() -> None:
    jobs.load_modules()
    for key, item in registry.DEFINITIONS.items():
        assert item.group in registry.GROUPS and item.unit in registry.UNITS, key
        names = {name for _, name, _, _ in string.Formatter().parse(item.sentence) if name}
        assert names <= set(registry.PLACEHOLDERS), key
        assert item.sentence.rstrip().endswith("."), key
    assert not set(registry.WARNINGS) & set(registry.DEFINITIONS)
    with pytest.raises(ValueError, match="unknown Insights warning"):
        registry.warning("nope")


def test_events_are_known_everywhere() -> None:
    from sonara.api.events_api import CHANNEL_PERMISSIONS, _channels
    from sonara.models.developer import API_SCOPES
    from sonara.services.events import CHANNEL_SCOPES, SESSION_ONLY, TYPES
    from sonara.services.flow.nodes.triggers import EVENTS as FLOW_EVENTS
    from sonara.services.modules.manifest import HOOK_EVENTS
    from sonara.services.notifications import CATEGORIES, CATEGORY_HOOKS, PRIVATE_CATEGORIES

    assert {n for n in HOOK_EVENTS if n.startswith("insights.")} == set(registry.EVENTS)
    for name, event in registry.EVENTS.items():
        assert HOOK_EVENTS[name][0] == event.audience and name in FLOW_EVENTS, name
        assert set(event.payload.values()) <= {"text", "number", "boolean", "date", "list"}, name
    assert {t for t in TYPES if t.startswith("insights.")} == set(registry.REALTIME_TYPES)
    assert CHANNEL_PERMISSIONS["insights"] == "library.stream" and CHANNEL_SCOPES["insights"] == SESSION_ONLY
    assert "insights" in _channels({"library.stream"}, None)
    assert "insights" not in _channels({"library.stream", "insights.use"}, list(API_SCOPES))  # never API keys
    category = CATEGORIES["insights"]
    assert category.permission == "library.stream" and category.digest and category.mutable
    assert "insights" not in PRIVATE_CATEGORIES  # its texts say nothing about listening, so they may leave
    assert CATEGORY_HOOKS["insights"] == "sonara.services.insights.notify"
    assert set(registry.NOTIFICATION_KINDS) <= set(notify.TEXTS)
    assert tuple(signals.PAYLOADS) == registry.SIGNALS


def test_jobs_run_on_their_own_queue() -> None:
    from sonara.worker import tasks_insights  # noqa: F401 - registers the tasks
    from sonara.worker.app import QUEUES, celery_app

    assert "insights" in QUEUES and celery_app.conf.task_routes["insights.*"] == {"queue": "insights"}
    assert {"insights.job", "insights.tick"} <= set(celery_app.tasks)
    assert jobs.handler_for("query") is not None


def test_who_asks_while_the_modules_load_waits_for_all_of_them(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two requests at a server that has just started: the second was told that the library's data doesn't exist."""
    jobs.load_modules()
    monkeypatch.setattr(jobs, "_loaded", False)
    started, go_on, answered = threading.Event(), threading.Event(), threading.Event()
    real, asked_inside = importlib.import_module, []

    def slowly(name: str, package: str | None = None) -> Any:
        if not started.is_set():
            jobs.load_modules()  # a module that looks something up while it is imported isn't held up by itself
            asked_inside.append(name)
            started.set()
            assert go_on.wait(10)
        return real(name, package)

    def ask() -> None:
        jobs.load_modules()
        answered.set()

    monkeypatch.setattr(importlib, "import_module", slowly)
    first, second = threading.Thread(target=jobs.load_modules), threading.Thread(target=ask)
    first.start()
    assert started.wait(10)
    second.start()
    assert not answered.wait(0.2)
    go_on.set()
    first.join(30)
    second.join(30)
    assert answered.is_set() and asked_inside and jobs._loaded


def test_advisory_locks_are_insights_own() -> None:
    from sonara.services.blend import jobs as blend_jobs
    from sonara.services.timemachine import jobs as timemachine_jobs

    assert len({jobs.LOCK_CLASS, blend_jobs.LOCK_CLASS, timemachine_jobs.LOCK_CLASS}) == 3


def test_backups_leave_out_what_can_be_made_again() -> None:
    from sonara.services.backup import TRANSIENT_TABLES

    assert {"insights_jobs", "insights_extension_results", "insights_exports"} <= set(TRANSIENT_TABLES)
    for kept in (
        "insights_dashboards",
        "insights_reports",
        "insights_report_runs",
        "insights_filters",
        "insights_links",
    ):
        assert kept not in TRANSIENT_TABLES


def test_presets_have_names() -> None:
    assert tuple(periods.PRESET_LABELS) == schema.PRESETS


def test_permissions_and_demo_know_insights() -> None:
    from sonara.services.demo import RESTRICTED
    from sonara.services.permissions import PERMISSIONS, SYSTEM_ROLES

    assert registry.USE in PERMISSIONS and "insights" in RESTRICTED
    holders = {name for name, (_, _, held) in SYSTEM_ROLES.items() if registry.USE in held}
    assert holders == {"admin", "library_manager", "user"}
