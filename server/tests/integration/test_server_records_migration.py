"""Phase 43, migration 0105 on a database in use: the download log starts with what the server still knows, traffic of
deleted accounts loses the person, and going down and up again works. Walks the schema, so it has a file of its own."""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from alembic import command
from sqlalchemy import CheckConstraint, text

from sonara.db.migrations import alembic_config, upgrade_to_head
from sonara.db.session import get_engine

pytestmark = pytest.mark.integration
BEFORE = "0102"
TABLES = (
    "server_metric_days",
    "storage_category_days",
    "library_snapshots",
    "acquisition_log",
    "video_plays",
)


def _downgrade(target: str) -> None:
    with get_engine().begin() as conn:
        cfg = alembic_config()
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, target)


@pytest.fixture
def at_head(migrated_db: str, db_clean: None) -> Iterator[None]:
    try:
        yield
    finally:
        upgrade_to_head()


def _tables() -> set[str]:
    with get_engine().connect() as conn:
        return set(
            conn.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")).scalars()
        )


def test_the_tables_allow_exactly_what_the_models_say(at_head: None) -> None:
    from sonara.db.base import Base

    compared = 0
    with get_engine().connect() as conn:
        for name in TABLES:
            stored = {
                str(row[0]): set(re.findall(r"'([^']*)'", str(row[1])))
                for row in conn.execute(
                    text("SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint "
                         "WHERE conrelid = CAST(:t AS regclass) AND contype = 'c'"), {"t": name})
            }  # fmt: skip
            for constraint in Base.metadata.tables[name].constraints:
                if isinstance(constraint, CheckConstraint):
                    words = set(re.findall(r"'([^']*)'", str(constraint.sqltext)))
                    assert stored[str(constraint.name)] == words, f"{name}: {constraint.name}"
                    compared += 1
    assert compared == 4


def test_the_log_starts_with_what_is_left(at_head: None) -> None:
    _downgrade(BEFORE)
    assert not set(TABLES) & _tables()
    ids: dict[str, uuid.UUID] = {name: uuid.uuid4() for name in
                                 ("user", "gone", "root", "kept", "cleared", "done", "failed", "flow", "waiting")}  # fmt: skip
    with get_engine().begin() as conn:

        def run(sql: str, **values: Any) -> None:
            conn.execute(text(sql), values)

        run("INSERT INTO users (id, username, display_name, password_hash) VALUES (:id, 'sam', 'Sam', 'x')",
            id=ids["user"])  # fmt: skip
        run("INSERT INTO storage_locations (id, provider_id, name) SELECT :id, id, 'Main' FROM storage_providers "
            "WHERE kind = 'local' LIMIT 1", id=ids["root"])  # fmt: skip
        run("INSERT INTO library_roots (id, name, path, storage_location_id) VALUES (:id, 'Main', '/music', :id)",
            id=ids["root"])  # fmt: skip
        for name, source in (("kept", "aaa"), ("cleared", "bbb")):
            run("INSERT INTO tracks (id, title, title_normalized) VALUES (:id, :t, :t)", id=ids[name], t=name)
            run("INSERT INTO audio_files (id, library_root_id, relative_path, track_id, size_bytes, mtime, codec, "
                "container, lossless, status, source_key, acquired_at) VALUES (gen_random_uuid(), :root, :path, :track, 500, "
                "now(), 'mp3', 'mp3', false, 'present', :key, now() - interval '9 days')",
                root=ids["root"], path=f"{name}.mp3", track=ids[name], key=f"youtube:video:{source}")  # fmt: skip
        job = ("INSERT INTO download_jobs (id, job_key, state, provider, source_kind, source_id, source_url, media, "
               "attempts, automatic, origin, requested_by_id, result_track_id, failure_kind, created_at, started_at, "
               "finished_at) VALUES (:id, :key, :state, 'youtube', 'video', :key, 'https://example.org/x', 'audio', "
               ":attempts, :automatic, CAST(:origin AS jsonb), :user, :track, :failure, now() - interval '3 hours', "
               "now() - interval '2 hours', CASE WHEN :ended THEN now() - interval '1 hour' END)")  # fmt: skip
        base = {"attempts": 1, "automatic": False, "origin": None, "user": ids["user"], "track": None,
                "failure": None, "ended": True}  # fmt: skip
        run(job, **base | {"id": ids["done"], "key": "aaa", "state": "completed", "track": ids["kept"]})
        run(
            job,
            **base
            | {"id": ids["failed"], "key": "ccc", "state": "failed", "failure": "policy", "attempts": 3},
        )
        run(job, **base | {"id": ids["flow"], "key": "ddd", "state": "cancelled", "automatic": True,
                           "origin": '{"workflow_id": "w", "workflow_name": "Secret plans"}'})  # fmt: skip
        run(
            job,
            **base | {"id": ids["waiting"], "key": "eee", "state": "queued", "ended": False, "attempts": 0},
        )
        usage = ("INSERT INTO transfer_usage_records (id, day, user_id, device_id, media_type, traffic_class, delivery, "
                 "exact_bytes, requests) VALUES (gen_random_uuid(), current_date, :user, :device, 'audio', "
                 "'interactive', 'local', :bytes, 1)")  # fmt: skip
        run(usage, user=ids["user"], device=None, bytes=10)
        run(usage, user=ids["gone"], device=None, bytes=200)
        run(usage, user=ids["gone"], device=uuid.uuid4(), bytes=3000)
    upgrade_to_head()

    with get_engine().connect() as conn:
        rows = [dict(r) for r in conn.execute(text("SELECT * FROM acquisition_log ORDER BY at")).mappings()]
        assert {r["basis"] for r in rows} == {"backfilled"}
        by_job: dict[Any, dict[str, Any]] = {}
        for row in rows:
            by_job.setdefault(row["job_id"], {})[row["event"]] = row
        assert {name: sorted(by_job[ids[name]]) for name in ("done", "failed", "flow", "waiting")} == {
            "done": ["completed", "requested"], "failed": ["failed", "requested"],
            "flow": ["cancelled", "requested"], "waiting": ["requested"]}  # fmt: skip
        done = by_job[ids["done"]]["completed"]
        assert (done["bytes"], done["seconds"], done["attempt"], done["track_id"]) == (
            500,
            3600,
            1,
            ids["kept"],
        )
        assert done["quality"]["codec"] == "mp3" and done["requester_id"] == ids["user"]
        failed = by_job[ids["failed"]]["failed"]
        assert (failed["failure_kind"], failed["attempt"], failed["bytes"]) == ("policy", 3, None)
        flow = by_job[ids["flow"]]["cancelled"]
        assert (flow["origin_kind"], flow["automatic"]) == ("flow", True)
        # a file whose download was cleared: only that it arrived
        cleared = by_job[None]["completed"]
        assert (cleared["track_id"], cleared["origin_kind"], cleared["bytes"]) == (
            ids["cleared"],
            "unknown",
            500,
        )
        assert cleared["requester_id"] is None and cleared["seconds"] is None and len(by_job[None]) == 1
        assert "Secret plans" not in str(rows) and "example.org" not in str(rows)

        # the totals stay, the person doesn't
        traffic = conn.execute(text("SELECT user_id, device_id, exact_bytes, requests FROM transfer_usage_records "
                                    "ORDER BY exact_bytes")).all()  # fmt: skip
        assert [tuple(r) for r in traffic] == [(ids["user"], None, 10, 1), (None, None, 3200, 2)]
