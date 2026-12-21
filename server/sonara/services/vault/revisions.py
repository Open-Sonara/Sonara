"""Revisions of configuration-like entities (Phase 40, decisions §12; spec 55.24 and 55.25): playlists, smart
playlists and playlist folders, Flow workflow details, settings groups, collection and quality profiles, storage
routing rules, module configurations and themes. Metadata keeps its own field-level history
(``metadata_change_sets``, extended in :mod:`revisions_metadata`); Flow graphs keep ``flow_workflow_versions``
(:mod:`revisions_flow`).

* :func:`capture` stores an entity's full state **before** a change when its newest revision is older than the
  ``vault.revision_window_min`` setting or the change is ``significant`` (a replace, a bulk change, a restore, an
  import): several quick edits make one revision. Nothing is stored when the state equals the newest revision's.
  Numbers count per entity. Inside a protected operation the caller passes its ``operation_id``; ``source`` "user"
  becomes "flow" or "migration" when a Flow run or a migration job is doing the work.
* A state is built by the entity type's serializer (:class:`Kind`) from an **allowlist** of fields, so secrets
  (credentials, module secret fields, Flow ``enc:v1:`` values, API keys) never enter a revision; :func:`clean` is the
  last guard and refuses a state that still looks like it holds one.
* :func:`restore` captures the current state first (so a restore can itself be undone), then applies the old state
  through the owning service, which validates it again.
* Who sees what: ``vault.manage`` everyone's; otherwise one's own personal entities, and library-wide configuration
  only with the permission that edits it (``system.manage`` for settings, themes and modules, ``storage.manage`` for
  routing rules, ``collections.manage`` / ``quality.manage`` / ``flow.manage`` for shared profiles and workflows).
  Others answer 404.
* Retention (daily ``vault.maintenance`` step ``revisions.trim``): revisions older than ``revision_days`` go, at most
  ``revision_max_per_entity`` are kept per entity, and the newest revision of an entity is never trimmed. Revisions
  of personal entities whose owner's account is gone are removed with it.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import ColumnElement, and_, case, false, func, or_, select, text, true, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, defer

from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.core.ids import uuid7
from sonara.core.timeutil import utcnow
from sonara.models import User, VaultRevision
from sonara.models.vault import REVISION_ENTITIES, REVISION_SOURCES

logger = logging.getLogger("sonara.vault.revisions")

__all__ = ["Kind", "RestoreRequest", "capture", "checkpoint", "clean", "compare", "get_visible", "kind_of",
           "list_revisions", "quiet", "register", "restore", "scope_clause", "trim"]  # fmt: skip

# Entity types owned by one person: their revisions go when the owner's account goes.
PERSONAL = ("playlist", "smart_playlist", "playlist_folder", "visualizer_preset", "visualizer_collection")
SCOPED = ("flow_workflow", "collection_profile", "quality_profile")  # personal unless ``scope`` is "system"
MODES = ("replace", "entries", "duplicate")


# --- kinds ------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class RestoreRequest:
    """What a restore asks for: ``mode`` (``replace``, or for playlists ``entries`` / ``duplicate``) and the
    revision's entry ids to put back (``entries`` mode; empty = every entry the playlist no longer holds)."""

    mode: str
    entry_ids: tuple[uuid.UUID, ...] = ()


Restorer = Callable[[Session, User, Any, VaultRevision, RestoreRequest], dict[str, Any]]


@dataclass(frozen=True)
class Kind:
    """An entity type that keeps revisions: how to load it, its allowlisted state, its owner and display name, who
    may see its revisions (``scope``: an SQL condition for a person without ``vault.manage``, None = none), how to
    restore one, the restore ``modes`` (the first is the default), and whether states are scanned for secrets."""

    entity_type: str
    label: str
    load: Callable[[Session, str], Any | None]
    state: Callable[[Session, Any], dict[str, Any]]
    owner_of: Callable[[Any], uuid.UUID | None]
    scope: Callable[[User], ColumnElement[bool] | None]
    restorer: Restorer
    modes: tuple[str, ...] = ("replace",)
    name_of: Callable[[dict[str, Any]], str] = field(default=lambda state: str(state.get("name") or ""))
    diff: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]] | None = None
    details: Callable[[dict[str, Any]], dict[str, Any]] = field(default=lambda state: {})
    scan: bool = (
        True  # run :func:`clean` on each state (off for user content such as playlists: no secrets there)
    )


_kinds: dict[str, Kind] = {}
_loaded = False


def register(kind: Kind) -> None:
    if kind.entity_type not in REVISION_ENTITIES:
        raise ValueError(f"not a revision entity type: {kind.entity_type}")
    _kinds[kind.entity_type] = kind


def _ensure_kinds() -> None:
    global _loaded
    if _loaded:
        return
    # the serializers register themselves on import
    from sonara.services.vault import revisions_config, revisions_flow, revisions_playlists  # noqa: F401
    from sonara.services.visualizer import vault as visualizer_vault  # noqa: F401

    _loaded = True


def kind_of(entity_type: str) -> Kind:
    _ensure_kinds()
    kind = _kinds.get(entity_type)
    if kind is None:
        raise ValidationFailed({"entity_type": [f"no revisions are kept for {entity_type!r}"]})
    return kind


def kinds() -> list[Kind]:
    _ensure_kinds()
    return list(_kinds.values())


# --- states -----------------------------------------------------------------------------------------------------


def _json_default(value: Any) -> Any:
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, bytes):
        raise TypeError("bytes never go into a revision")
    raise TypeError(f"{type(value).__name__} is not JSON")


def normalize(state: dict[str, Any]) -> dict[str, Any]:
    """The state as stored (JSON types only), so a fresh state compares equal to a stored one."""
    result: dict[str, Any] = json.loads(json.dumps(state, default=_json_default))
    return result


_SECRET_PREFIXES = ("enc:v1:", "gAAAAA", "AGE-SECRET-KEY-", "-----BEGIN")
_SECRET_KEY_WORDS = ("password", "secret", "token", "api_key", "apikey", "credential", "private_key", "passphrase",
                     "cookie", "identity")  # fmt: skip


class SecretInState(ValueError):
    """A serializer produced a state that looks like it holds a secret (a bug: it is never stored)."""


def clean(state: Any, path: str = "") -> None:
    """Refuse states holding something that looks like a secret: encrypted values (``enc:v1:``, Fernet tokens),
    age identities, PEM blocks, credentials in URLs, or text under a secret-sounding key. Booleans, numbers and
    empty values under such keys (``include_secret_key: true``) are fine."""
    if isinstance(state, dict):
        for key, value in state.items():
            name = str(key).lower()
            if isinstance(value, str) and value and any(word in name for word in _SECRET_KEY_WORDS):
                raise SecretInState(f"{path}{key}")
            clean(value, f"{path}{key}.")
    elif isinstance(state, list):
        for index, item in enumerate(state):
            clean(item, f"{path}{index}.")
    elif isinstance(state, str):
        if state.startswith(_SECRET_PREFIXES):
            raise SecretInState(path.rstrip("."))
        if "://" in state and "@" in state.split("://", 1)[1].split("/", 1)[0]:
            raise SecretInState(path.rstrip("."))


# --- capture ----------------------------------------------------------------------------------------------------

_quiet: ContextVar[frozenset[tuple[str, str]]] = ContextVar("vault_revisions_quiet", default=frozenset())


@contextmanager
def quiet(entity_type: str, entity_id: str) -> Iterator[None]:
    """Capture nothing for this entity inside the block: a restore, or a replace that captured once already, goes
    through service functions that would otherwise capture their own intermediate states."""
    token = _quiet.set(_quiet.get() | {(entity_type, str(entity_id))})
    try:
        yield
    finally:
        _quiet.reset(token)


def _refined(source: str) -> str:
    if source != "user":
        return source
    from sonara.services.flow.context import current_migration, current_origin

    if current_origin.get() is not None:
        return "flow"
    if current_migration.get() is not None:
        return "migration"
    return source


def _transient_owner(db: Session, owner_id: uuid.UUID) -> bool:
    """Demo guests (purged every few minutes) and module service accounts keep no revisions (VG4)."""
    owner = db.get(User, owner_id)
    return owner is None or owner.kind != "person"


def _created_now(db: Session, entity: Any) -> bool:
    """Whether the entity was inserted in the current transaction (``created_at`` defaults to its start time)."""
    created = getattr(entity, "created_at", None)
    return isinstance(created, datetime) and created == db.scalar(select(func.now()))


def _newest(db: Session, entity_type: str, entity_id: str) -> VaultRevision | None:
    """The newest revision; its state (a playlist's can hold 10,000 entries) loads only when compared."""
    return db.scalar(select(VaultRevision).options(defer(VaultRevision.state))
                     .where(VaultRevision.entity_type == entity_type, VaultRevision.entity_id == entity_id)
                     .order_by(VaultRevision.number.desc()).limit(1))  # fmt: skip


def _insert(db: Session, *, entity_type: str, entity_id: str, owner_id: uuid.UUID | None, state: dict[str, Any],
            summary: str | None, source: str, actor_id: uuid.UUID | None, operation_id: uuid.UUID | None,
            significant: bool) -> VaultRevision:  # fmt: skip
    """Insert with the next number; a concurrent capture of the same entity takes the next one instead."""
    for _ in range(5):
        number = (db.scalar(select(func.max(VaultRevision.number)).where(
            VaultRevision.entity_type == entity_type, VaultRevision.entity_id == entity_id)) or 0) + 1  # fmt: skip
        revision_id = uuid7()
        values = {"id": revision_id, "entity_type": entity_type, "entity_id": entity_id, "owner_id": owner_id,
                  "number": number, "state": state, "summary": (summary or None) and summary[:500], "source": source,
                  "actor_id": actor_id, "operation_id": operation_id, "significant": significant}  # fmt: skip
        stmt = (
            insert(VaultRevision)
            .values(**values)
            .on_conflict_do_nothing(index_elements=["entity_type", "entity_id", "number"])
            .returning(VaultRevision.id)
        )
        if db.scalar(stmt) is not None:
            row = db.get(VaultRevision, revision_id)
            assert row is not None
            return row
    raise Conflict("Couldn't number the revision; try again.")


def _capture(db: Session, kind: Kind, entity_id: str, *, owner_id: uuid.UUID | None, actor_id: uuid.UUID | None,
             source: str, significant: bool, summary: str | None, operation_id: uuid.UUID | None,
             existing: bool) -> VaultRevision | None:  # fmt: skip
    from sonara.services.vault import config

    newest = _newest(db, kind.entity_type, entity_id)
    window = config.settings(db).revision_window_min
    if (newest is not None and not significant and window > 0 and not existing
            and newest.created_at > utcnow() - timedelta(minutes=window)):  # fmt: skip
        return None
    entity = kind.load(db, entity_id)
    if entity is None:
        return None
    if not existing and _created_now(db, entity):
        return None  # made in this transaction (a playlist created with its tracks): nothing to go back to
    owner = owner_id if owner_id is not None else kind.owner_of(entity)
    if owner is not None and _transient_owner(db, owner):
        return None
    state = normalize(kind.state(db, entity))
    if kind.scan:
        clean(state)
    if newest is not None and newest.state == state:
        return newest if existing else None
    return _insert(db, entity_type=kind.entity_type, entity_id=entity_id, owner_id=owner, state=state,
                   summary=summary, source=_refined(source), actor_id=actor_id, operation_id=operation_id,
                   significant=significant)  # fmt: skip


def capture(
    db: Session,
    *,
    entity_type: str,
    entity_id: str,
    owner_id: uuid.UUID | None,
    actor_id: uuid.UUID | None,
    source: str,
    significant: bool = False,
    summary: str | None = None,
    operation_id: uuid.UUID | None = None,
) -> VaultRevision | None:
    """Capture the current state of an entity (``REVISION_ENTITIES``) before it changes; ``source`` is one of
    ``REVISION_SOURCES``. Edits within the revision window are folded into the newest revision unless
    ``significant``. Returns ``None`` when nothing changed since the newest revision.

    ``owner_id`` None takes the entity's own owner. Never breaks the change it protects: a failure (including an
    unknown entity type or source) is logged and nothing is stored (the caller's transaction stays usable)."""
    _ensure_kinds()
    kind = _kinds.get(entity_type) if entity_type in REVISION_ENTITIES else None
    if kind is None or source not in REVISION_SOURCES or entity_id is None:
        logger.error("revision capture with an unknown entity type or source: %r %r", entity_type, source)
        return None
    entity_id = str(entity_id)
    if (entity_type, entity_id) in _quiet.get():
        return None
    db.flush()  # the caller's pending changes fail on their own, not inside the savepoint below
    try:
        with db.begin_nested():
            return _capture(db, kind, entity_id, owner_id=owner_id, actor_id=actor_id, source=source,
                            significant=significant, summary=summary, operation_id=operation_id, existing=False)  # fmt: skip
    except Exception:
        logger.exception(
            "couldn't capture a revision", extra={"entity_type": entity_type, "entity_id": entity_id}
        )
        return None


def checkpoint(db: Session, kind: Kind, entity_id: str, *, actor_id: uuid.UUID | None, summary: str,
               source: str = "restore") -> VaultRevision | None:  # fmt: skip
    """A revision holding the entity's current state: a new one, or the newest when it already holds it (before a
    restore, so the restore can be undone). Unlike :func:`capture` a failure raises."""
    return _capture(db, kind, str(entity_id), owner_id=None, actor_id=actor_id, source=source, significant=True,
                    summary=summary, operation_id=None, existing=True)  # fmt: skip


# --- visibility -------------------------------------------------------------------------------------------------


def is_manager(user: User) -> bool:
    return "vault.manage" in user.permission_codes


def owned(user: User) -> ColumnElement[bool]:
    return VaultRevision.owner_id == user.id


def scope_clause(user: User) -> ColumnElement[bool]:
    """Revisions ``user`` may see (everything with ``vault.manage``)."""
    if is_manager(user):
        return true()
    clauses = []
    for kind in kinds():
        condition = kind.scope(user)
        if condition is not None:
            clauses.append(and_(VaultRevision.entity_type == kind.entity_type, condition))
    return or_(*clauses) if clauses else false()


def get_visible(db: Session, user: User, revision_id: uuid.UUID) -> VaultRevision:
    revision = db.scalar(select(VaultRevision).where(VaultRevision.id == revision_id, scope_clause(user)))
    if revision is None:
        raise NotFound("Revision not found.")
    return revision


def list_revisions(db: Session, user: User, *, entity_type: str | None = None, entity_id: str | None = None,
                   mine: bool = False, after: tuple[datetime, uuid.UUID] | None = None,
                   limit: int = 50) -> list[tuple[VaultRevision, dict[str, Any]]]:  # fmt: skip
    """Revisions newest first (``after``: the keyset of the previous page's last row), each with a light copy of
    its state for :func:`describe`: a playlist's entries are left out (``_entry_count`` says how many)."""
    light = VaultRevision.state.op("-")("entries")
    count = case((VaultRevision.state.has_key("entries"),
                  func.jsonb_array_length(VaultRevision.state["entries"])), else_=None)  # fmt: skip
    query = select(VaultRevision, light, count).options(defer(VaultRevision.state)).where(scope_clause(user))
    if entity_type is not None:
        kind_of(entity_type)
        query = query.where(VaultRevision.entity_type == entity_type)
    if entity_id is not None:
        query = query.where(VaultRevision.entity_id == entity_id)
    if mine:
        query = query.where(owned(user))
    if after is not None:
        query = query.where(tuple_(VaultRevision.created_at, VaultRevision.id) < tuple_(*after))
    rows = db.execute(query.order_by(VaultRevision.created_at.desc(), VaultRevision.id.desc()).limit(limit))
    out = []
    for revision, state, entries in rows:
        summary = dict(state or {})
        if entries is not None:
            summary["_entry_count"] = entries
        out.append((revision, summary))
    return out


def describe(revision: VaultRevision, state: dict[str, Any] | None = None) -> dict[str, Any]:
    """A revision for lists (its state stays out: a playlist's can hold 10,000 entries). ``state``: the light copy
    :func:`list_revisions` gives, else the revision's own."""
    kind = kind_of(revision.entity_type)
    state = state if state is not None else (revision.state or {})
    return {"id": revision.id, "entity_type": revision.entity_type, "entity_id": revision.entity_id,
            "number": revision.number, "name": kind.name_of(state), "summary": revision.summary,
            "source": revision.source, "actor_id": revision.actor_id, "owner_id": revision.owner_id,
            "operation_id": revision.operation_id, "significant": revision.significant,
            "created_at": revision.created_at, "details": kind.details(state)}  # fmt: skip


# --- compare ----------------------------------------------------------------------------------------------------


def field_diff(a: dict[str, Any], b: dict[str, Any], *, skip: tuple[str, ...] = ()) -> list[dict[str, Any]]:
    """Top-level fields that differ: ``[{field, before, after}]``."""
    out = []
    for key in sorted(set(a) | set(b)):
        if key in skip:
            continue
        if a.get(key) != b.get(key):
            out.append({"field": key, "before": a.get(key), "after": b.get(key)})
    return out


def compare(db: Session, user: User, a_id: uuid.UUID, b_id: uuid.UUID | None) -> dict[str, Any]:
    """What changed from revision ``a`` to revision ``b`` (None: to the entity as it is now)."""
    a = get_visible(db, user, a_id)
    kind = kind_of(a.entity_type)
    if b_id is not None:
        b = get_visible(db, user, b_id)
        if (b.entity_type, b.entity_id) != (a.entity_type, a.entity_id):
            raise ValidationFailed({"b": ["compare two revisions of the same item"]})
        after, b_out = b.state or {}, describe(b)
    else:
        entity = kind.load(db, a.entity_id)
        if entity is None:
            raise Conflict("This item no longer exists; compare two of its revisions instead.",
                           details={"reason": "entity_deleted"})  # fmt: skip
        after, b_out = normalize(kind.state(db, entity)), None
    before = a.state or {}
    changes = kind.diff(before, after) if kind.diff is not None else {"fields": field_diff(before, after)}
    return {"a": describe(a), "b": b_out, "current": b_id is None, **changes}


# --- restore ----------------------------------------------------------------------------------------------------


def restore(db: Session, user: User, revision_id: uuid.UUID, *, mode: str | None = None,
            entry_ids: tuple[uuid.UUID, ...] = ()) -> dict[str, Any]:  # fmt: skip
    """Apply an old state through the owning service. The current state is kept as a revision first
    (``undo_revision_id``), so the restore can be undone the same way. ``duplicate`` (playlists) makes a new
    playlist from the revision and works after the playlist was deleted."""
    from sonara.services import audit

    revision = get_visible(db, user, revision_id)
    kind = kind_of(revision.entity_type)
    mode = mode or kind.modes[0]
    if mode not in kind.modes:
        raise ValidationFailed({"mode": [f"one of {', '.join(kind.modes)}"]})
    if entry_ids and mode != "entries":
        raise ValidationFailed({"entry_ids": ["only with mode entries"]})
    entity = kind.load(db, revision.entity_id)
    undo: VaultRevision | None = None
    if entity is None and mode != "duplicate":
        raise Conflict("This item no longer exists. Restore it from the recycle bin first"
                       + (", or duplicate the revision as a new playlist." if "duplicate" in kind.modes else "."),
                       details={"reason": "entity_deleted"})  # fmt: skip
    if entity is not None and mode != "duplicate":
        undo = checkpoint(db, kind, revision.entity_id, actor_id=user.id,
                          summary=f"Before restoring revision {revision.number}")  # fmt: skip
    with quiet(revision.entity_type, revision.entity_id):
        result = kind.restorer(db, user, entity, revision, RestoreRequest(mode, tuple(entry_ids)))
    db.flush()
    audit.record(db, "vault.revision.restore", actor=user, target_type=revision.entity_type,
                 target_id=revision.entity_id[:64],
                 details={"revision": revision.number, "mode": mode,
                          "undo_revision_id": str(undo.id) if undo else None})  # fmt: skip
    return {"revision": describe(revision), "mode": mode, "undo_revision_id": undo.id if undo else None,
            "entity_type": revision.entity_type, "entity_id": result.pop("entity_id", revision.entity_id),
            "notes": result.pop("notes", []), **result}  # fmt: skip


def forget(db: Session, entity_type: str, entity_id: str) -> int:
    """Delete an entity's revisions (its permanent deletion; the recycle bin calls this on purge)."""
    result = db.execute(text("DELETE FROM vault_revisions WHERE entity_type = :t AND entity_id = :i"),
                        {"t": entity_type, "i": str(entity_id)})  # fmt: skip
    return int(getattr(result, "rowcount", 0) or 0)


# --- retention --------------------------------------------------------------------------------------------------


def trim(db: Session) -> dict[str, Any]:
    """Daily: revisions of personal entities whose owner is gone; revisions older than ``revision_days`` except each
    entity's newest; beyond ``revision_max_per_entity`` per entity (newest kept)."""
    from sonara.services.vault import config

    cfg = config.settings(db)
    gone = db.execute(text(
        "DELETE FROM vault_revisions WHERE owner_id IS NULL AND (entity_type = ANY(:personal) OR "
        "(entity_type = ANY(:scoped) AND coalesce(state->>'scope', '') <> 'system'))"),
        {"personal": list(PERSONAL), "scoped": list(SCOPED)})  # fmt: skip
    old = db.execute(text(
        "DELETE FROM vault_revisions r WHERE r.created_at < :cutoff AND EXISTS (SELECT 1 FROM vault_revisions n "
        "WHERE n.entity_type = r.entity_type AND n.entity_id = r.entity_id AND n.number > r.number)"),
        {"cutoff": utcnow() - timedelta(days=cfg.revision_days)})  # fmt: skip
    extra = db.execute(text(
        "DELETE FROM vault_revisions WHERE id IN (SELECT id FROM (SELECT id, row_number() OVER (PARTITION BY "
        "entity_type, entity_id ORDER BY number DESC) AS rn FROM vault_revisions) ranked WHERE rn > :keep)"),
        {"keep": cfg.revision_max_per_entity})  # fmt: skip
    return {"owner_gone": int(getattr(gone, "rowcount", 0) or 0), "expired": int(getattr(old, "rowcount", 0) or 0),
            "over_limit": int(getattr(extra, "rowcount", 0) or 0)}  # fmt: skip


def _register_steps() -> None:
    from sonara.services.vault import maintenance

    maintenance.register("revisions.trim", trim, order=60)


_register_steps()
