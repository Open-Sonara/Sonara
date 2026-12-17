"""Tasks and callbacks wait for the transaction that queued them, also when part of it ran in savepoints."""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from sonara.worker import dispatch


def _queue(db: Session, done: list[str], name: str) -> None:
    db.execute(text("SELECT 1"))
    dispatch.enqueue_after_commit(db, name)
    dispatch.after_commit(db, lambda: done.append(name))


def test_savepoints(db: Session, dispatched: list[tuple[str, dict[str, Any]]]) -> None:
    done: list[str] = []
    _queue(db, done, "before")
    with db.begin_nested():
        _queue(db, done, "released")
        with db.begin_nested():
            _queue(db, done, "deeper")
        undone = db.begin_nested()
        _queue(db, done, "undone")
        undone.rollback()
        _queue(db, done, "after")
    assert not done and not dispatched  # nobody else sees any of it yet
    db.commit()
    assert done == ["before", "released", "deeper", "after"] and [name for name, _ in dispatched] == done
    db.commit()
    assert len(done) == 4


def test_a_failing_savepoint_and_a_rollback(
    db: Session, dispatched: list[tuple[str, dict[str, Any]]]
) -> None:
    done: list[str] = []
    _queue(db, done, "kept")
    try:
        with db.begin_nested():
            _queue(db, done, "failed")
            raise RuntimeError
    except RuntimeError:
        pass
    db.commit()
    assert done == ["kept"] and [name for name, _ in dispatched] == ["kept"]
    _queue(db, done, "outer")
    db.begin_nested()
    _queue(db, done, "inner")
    db.rollback()  # everything, the open savepoint included
    db.commit()
    assert done == ["kept"]
    with db.begin_nested():
        _queue(db, done, "next")
    db.commit()
    assert done == ["kept", "next"] and not db.info.get("sonara_savepoints")
