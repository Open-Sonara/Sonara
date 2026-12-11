"""Sonara Vault protected-operation helpers for tests (Phase 40).

* ``recent_database_point()``: a complete point holding the database on the built-in destination, made now (committed,
  in a session of its own). Operations whose protection is a database point (removing a library root, deleting an
  account, an import) reuse it instead of making one, so a test that only exercises the operation itself needn't run
  the engine.
* ``fake_revisions(monkeypatch)``: the revisions service's ``capture`` replaced by a recorder (its builder fills it in).
* ``fake_engine(monkeypatch)``: the engine's ``create_point_sync`` makes a complete point at once (no files) and
  ``create_point`` queues a ``backup`` job that nothing runs; returns the calls (the engine builder fills them in).
* ``disable_destination(db)``: the built-in destination (where operations keep their protection) turned off.

Nothing here contacts the internet.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from tests.vault_helpers import builtin_destination, make_point


def recent_database_point() -> uuid.UUID:
    from sonara.db.session import session_scope

    with session_scope() as db:
        point = make_point(db, builtin_destination(db), database=False, kind="operation",
                           categories=["database", "configuration"])  # fmt: skip
        return point.id


def fake_revisions(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    from sonara.services.vault import revisions

    captured: list[dict[str, Any]] = []

    def capture(db: Any, **kwargs: Any) -> None:
        captured.append(kwargs)

    monkeypatch.setattr(revisions, "capture", capture)
    return captured


def fake_engine(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    from sonara.models import VaultDestination
    from sonara.services.vault import engine, jobs

    calls: list[dict[str, Any]] = []

    def create_point_sync(db: Any, **kwargs: Any) -> Any:
        calls.append(kwargs)
        destination = db.get(VaultDestination, kwargs["destination_ids"][0])
        assert destination is not None
        point = make_point(
            db, destination, database=False, kind=kwargs["kind"], categories=kwargs["categories"]
        )
        point.operation_id = kwargs.get("operation_id")
        db.flush()
        return point

    def create_point(db: Any, **kwargs: Any) -> Any:
        calls.append(kwargs)
        return jobs.create(db, "backup", origin=kwargs["origin"], operation_id=kwargs.get("operation_id"),
                           enqueue=False)  # fmt: skip

    monkeypatch.setattr(engine, "create_point_sync", create_point_sync)
    monkeypatch.setattr(engine, "create_point", create_point)
    return calls


def disable_destination(db: Any) -> Any:
    destination = builtin_destination(db)
    destination.enabled = False
    db.commit()
    return destination
