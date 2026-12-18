"""Phase 43, without a database: Insights' vocabularies agree everywhere they're written (tables, registry, datasets,
hooks, Sonara Flow, realtime, notifications, API keys, Celery), and what people read names nothing internal."""

from __future__ import annotations

import re
import string

import pytest
from sqlalchemy import CheckConstraint

from sonara.db.base import Base
from sonara.services.insights import jobs, notify, registry, signals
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
