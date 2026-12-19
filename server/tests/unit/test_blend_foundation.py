"""Sonara Blend (Phase 42), without a database: the vocabularies agree everywhere they're written (tables, registry,
settings, ``GET /blends/options``, hooks, Sonara Flow, realtime, notifications, API keys, Celery), and the stubs that are
waiting for their builders."""

from __future__ import annotations

import ast
import importlib
import inspect
import re
import threading
from pathlib import Path

import pytest
from sqlalchemy import CheckConstraint

from sonara.db.base import Base
from sonara.models import Blend, BlendJob, BlendMember
from sonara.models import blend as tables
from sonara.services import blend as package
from sonara.services.blend import access, config, jobs, preferences, registry, signals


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
        ("blends", "type", registry.TYPES),
        ("blends", "status", registry.STATUSES),
        ("blends", "mode", registry.MODES),
        ("blends", "weighting", registry.WEIGHTINGS),
        ("blend_members", "role", registry.ROLES),
        ("blend_members", "kind", registry.MEMBER_KINDS),
        ("blend_members", "status", registry.MEMBER_STATUSES),
        ("blend_invitations", "role", registry.INVITE_ROLES),
        ("blend_taste_profiles", "status", registry.PROFILE_STATUSES),
        ("blend_snapshots", "kind", registry.SNAPSHOT_KINDS),
        ("blend_snapshots", "trigger", registry.TRIGGER_LABELS),
        ("blend_entries", "section", registry.SECTIONS),
        ("blend_entries", "reason", registry.REASONS),
        ("blend_curated", "kind", registry.CURATED_KINDS),
        ("blend_suggestions", "kind", registry.SUGGESTION_KINDS),
        ("blend_suggestions", "status", registry.SUGGESTION_STATUSES),
        ("blend_exclusions", "kind", registry.EXCLUSION_KINDS),
        ("blend_discoveries", "reason", registry.REASONS),
        ("blend_discoveries", "status", registry.DISCOVERY_STATUSES),
        ("blend_influence", "kind", registry.INFLUENCE_KINDS),
        ("blend_influence", "certainty", registry.CERTAINTIES),
        ("blend_recaps", "kind", registry.RECAP_KINDS),
        ("blend_challenges", "kind", registry.CHALLENGE_KINDS),
        ("blend_collections", "role", registry.COLLECTION_ROLES),
        ("blend_jobs", "kind", registry.JOB_OWNERS),
        ("blend_jobs", "kind", registry.JOB_LABELS),
        ("blend_jobs", "status", registry.JOB_STATUSES),
        ("blend_jobs", "origin", registry.JOB_ORIGINS),
    ],
)
def test_tables_and_registry_have_the_same_words(table: str, column: str, codes: object) -> None:
    assert _values(table, column) == set(codes)  # type: ignore[call-overload]


def test_the_feedback_check_covers_every_vote() -> None:
    said = {*registry.REACTIONS, *registry.STEERS, "veto", "approve", "reject"}
    assert said == set(tables.FEEDBACK_VALUES)
    checks = [
        str(c.sqltext)
        for c in Base.metadata.tables["blend_feedback"].constraints
        if isinstance(c, CheckConstraint)
    ]
    for word in (*registry.FEEDBACK_ASPECTS, *said):
        assert any(f"'{word}'" in text for text in checks), word


def test_options_hold_every_word_a_person_chooses() -> None:
    """``GET /blends/options`` is built from these: the website keeps no copy."""
    options = registry.options()
    ids = {name: [row["id"] for row in rows] for name, rows in options.items() if isinstance(rows, list)}
    assert ids == {
        "types": list(registry.TYPES), "statuses": list(registry.STATUSES), "modes": list(registry.MODES),
        "weightings": list(registry.WEIGHTINGS), "pools": list(registry.POOLS),
        "availability": list(registry.AVAILABILITY_MODES), "orders": list(registry.ORDERS),
        "cadences": list(registry.CADENCES), "veto_rules": list(registry.VETO_RULES),
        "roles": list(registry.ROLES), "needs": list(registry.NEEDS), "switches": list(registry.SWITCHES),
        "compatibility_categories": list(registry.COMPATIBILITY_CATEGORIES),
        "notification_kinds": list(registry.NOTIFICATION_KINDS), "triggers": list(registry.TRIGGER_LABELS),
        "job_kinds": list(registry.JOB_LABELS),
    }  # fmt: skip
    assert all(row["label"] for rows in options.values() if isinstance(rows, list) for row in rows)
    assert options["colors"] == registry.COLORS


def test_settings_know_every_word() -> None:
    def literal(model: type, name: str) -> tuple[object, ...]:
        return tuple(model.model_fields[name].annotation.__args__)  # type: ignore[attr-defined]

    assert literal(config.Rules, "availability") == tuple(registry.AVAILABILITY_MODES)
    assert literal(config.Rules, "order") == tuple(registry.ORDERS)
    assert literal(config.Refresh, "cadence") == tuple(registry.CADENCES)
    assert literal(config.Voting, "rule") == tuple(registry.VETO_RULES)
    assert tuple(config.Pools.model_fields) == tuple(registry.POOLS)
    assert tuple(config.Sharing.model_fields) == tuple(registry.SWITCHES)
    assert tuple(preferences.NotifyChoices.model_fields) == tuple(registry.NOTIFICATION_KINDS)
    for name in config.SECTIONS:  # each section is a column
        assert name in Blend.__table__.columns
    assert set(registry.SUPERSEDING) <= set(registry.TRIGGERS)
    assert set(registry.NOTIFICATIONS_OFF) <= set(registry.NOTIFICATION_KINDS)
    assert set(access._FIXED) == set(registry.ROLES)
    for switches in registry.PURPOSES.values():
        assert set(switches) <= set(registry.SWITCHES)


def test_events_are_known_everywhere() -> None:
    from sonara.api.events_api import CHANNEL_PERMISSIONS, _channels
    from sonara.models.developer import API_SCOPES
    from sonara.services.events import CHANNEL_SCOPES, SESSION_ONLY, TYPES
    from sonara.services.flow.nodes.triggers import EVENTS as FLOW_EVENTS
    from sonara.services.modules.manifest import HOOK_EVENTS
    from sonara.services.notifications import CATEGORIES, CATEGORY_HOOKS, PRIVATE_CATEGORIES

    assert {n for n in HOOK_EVENTS if n.startswith("blend.")} == set(registry.EVENTS)
    for name, event in registry.EVENTS.items():
        assert HOOK_EVENTS[name] == ("user", "playlists:read") and name in FLOW_EVENTS, name
        assert event.payload["blend_id"] == event.payload["occurrence_id"] == "text", name
        assert set(event.payload.values()) <= {"text", "number", "boolean", "date", "list"}, name
    assert {t for t in TYPES if t.startswith("blend.")} == set(registry.REALTIME_TYPES)
    assert CHANNEL_PERMISSIONS["blend"] == "library.stream" and CHANNEL_SCOPES["blend"] == SESSION_ONLY
    assert "blend" not in _channels({"library.stream", "blend.use"}, list(API_SCOPES))  # never API keys
    category = CATEGORIES["blend"]
    assert category.permission == "library.stream" and category.digest and category.mutable
    assert "blend" in PRIVATE_CATEGORIES and CATEGORY_HOOKS["blend"] == "sonara.services.blend.notify"
    assert tuple(signals.PAYLOADS) == registry.SIGNALS
    with pytest.raises(ValueError, match="unknown Blend event"):
        registry.event("blend.nope")


def test_warnings_keep_their_subject() -> None:
    assert registry.warning("not_enough_tracks")["code"] == "not_enough_tracks"
    assert registry.warning("provider_unavailable:deezer")["message"].startswith("deezer didn't answer")
    for bad in ("nope", "not_enough_tracks:x"):
        with pytest.raises(ValueError, match="unknown Blend warning"):
            registry.warning(bad)


def test_jobs_run_on_their_own_queue() -> None:
    from sonara.worker import tasks_blend  # noqa: F401 - registers the tasks
    from sonara.worker.app import QUEUES, celery_app

    assert "blend" in QUEUES and celery_app.conf.task_routes["blend.*"] == {"queue": "blend"}
    assert {"blend.job", "blend.tick"} <= set(celery_app.tasks)
    assert set(registry.PRIVATE_JOB_KINDS) < set(registry.JOB_KINDS)
    for module in registry.JOB_OWNERS.values():
        assert re.fullmatch(r"[a-z_.]+", module)


def test_consent_and_taste_never_reach_backups_of_jobs() -> None:
    from sonara.services.backup import TRANSIENT_TABLES

    assert {"blend_jobs", "blend_taste_profiles"} <= set(TRANSIENT_TABLES)
    assert "blend_consents" not in TRANSIENT_TABLES
    assert BlendJob.__tablename__ == "blend_jobs" and "sharing" in BlendMember.__table__.columns


# --- stubs ------------------------------------------------------------------------------------------------------------

# What the foundation left for others: ``{function: builder}``. A builder replaces the stub; this list stays as it is
# until the integrator removes the second test below.
STUBS = {
    "taste.analysis.shared": "BT", "taste.analysis.bridges": "BT", "taste.analysis.similar_artists": "BT",
    "taste.analysis.group_version": "BT", "taste.compatibility.latest": "BT", "taste.exchange.export": "BT",
    "taste.exchange.parse": "BT", "taste.profile.ensure": "BT", "taste.profile.mark_stale": "BT",
    "taste.profile.drop_unused": "BT", "taste.profile.from_guest": "BT", "taste.profile.own": "BT",
    "generate.run": "BG", "discover.run": "BG", "kept.sync": "BG", "kept.release": "BG",
    "members.join": "BS", "members.leave": "BS", "members.remove": "BS", "members.transfer": "BS",
    "members.on_user_deleted": "BS",
    "guests.revoke": "BQ",
    "voting.blocked": "BV", "voting.state": "BV", "curation.apply": "BV", "curation.rows": "BV",
    "plays.for_blend": "BX", "recaps.build": "BX",
    "library.on_owner_changed": "BL", "artwork.refresh": "BL", "acquire.request": "BL",
    "notify.send": "BA", "extensions.run": "BA",
}  # fmt: skip


def _left() -> dict[str, str]:
    """Functions of the package that still raise ``NotImplementedError("XX (area) builds …")``."""
    root = Path(inspect.getfile(package)).parent
    found: dict[str, str] = {}
    for path in sorted(root.rglob("*.py")):
        module = ".".join(path.relative_to(root).with_suffix("").parts)
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.FunctionDef):
                continue
            for part in ast.walk(node):
                if isinstance(part, ast.Raise) and "NotImplementedError" in ast.dump(part):
                    text = ast.unparse(part)
                    found[f"{module}.{node.name}"] = text.split("'")[1].split(" ", 1)[0]
    return found


def test_only_the_known_stubs_are_left() -> None:
    left = _left()
    assert left.items() <= STUBS.items(), "new stubs need an owner and a place in contracts.md"
    for name in STUBS:  # built or not: the functions others call are there
        module, _, function = name.rpartition(".")
        assert callable(getattr(importlib.import_module(f"sonara.services.blend.{module}"), function)), name


def test_no_stub_is_left() -> None:
    jobs.load_modules()
    assert _left() == {}
    assert {kind for kind in registry.JOB_KINDS if jobs.handler_for(kind) is None} == set()


def test_who_asks_while_the_modules_load_waits_for_all_of_them(monkeypatch: pytest.MonkeyPatch) -> None:
    """The second request at a server that has just started was told that half of Blend doesn't exist."""
    jobs.load_modules()
    monkeypatch.setattr(jobs, "_loaded", False)
    started, go_on, answered = threading.Event(), threading.Event(), threading.Event()
    real = importlib.import_module

    def slowly(name: str, package: str | None = None) -> object:
        if not started.is_set():
            jobs.load_modules()  # a module that looks something up while it is imported isn't held up by itself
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
    first.join(10)
    second.join(10)
    assert answered.is_set() and jobs._loaded
