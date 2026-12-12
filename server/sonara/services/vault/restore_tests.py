"""Restore tests (owner: recovery builder, decisions §11, spec §55.18): ``restore_test`` jobs that restore a point into a
temporary database (``sonara_vault_test_<8 hex>``) and the drills folder, check it and clean up; the
``vault_restore_tests`` rows and when a policy's test is overdue.

A test (scope ``metadata``, ``sample_media`` or ``full``):

1. needs a database role that may create databases (``pg_roles``: ``rolcreatedb`` or ``rolsuper``); without it the
   test ends ``not_available`` with the reason;
2. downloads and decrypts the point's database archive (SHA-256 checked) into the job's work folder, creates
   ``sonara_vault_test_<8 hex>`` (``TEMPLATE template0``; the name is saved first so a crash leaves a known leftover)
   and restores into it with ``backup.restore_database(url=…)`` (its own engine; upgraded to this Sonara's version);
3. checks it (``recovery_checks``): schema at head, row counts against the archive's manifest, foreign keys,
   users and role grants, catalog, playlist references, recording relationships, settings against this Sonara's
   schemas, ``amcheck`` when the role may create it, the point's key available, the configuration snapshot;
4. media: ``sample_media`` restores up to 5 files (audio first) into ``vault/drills/<test id>/`` with SHA-256 checks
   and decodes them with FFmpeg ("not checked" without FFmpeg); ``full`` restores and checks every file of the point
   (resolved over its chain), one at a time, and decodes 5;
5. always drops the database and the drill folder, even when a check fails; measures the duration and the restore
   throughput (the objectives' estimate uses it) and writes the report.

Nothing connects to the test database except the checks: no Sonara process, integration, notification, acquisition or
automation runs against it, and it never writes production storage. Results are never promoted to production. The
daily maintenance pass schedules each policy's tests (``restore_test.every_days``, ``restore_test.scope``) and sweeps
leftovers this installation recorded (databases of tests that ended or were interrupted, drill folders without a
running test). Isolated Docker environments and starting a second Sonara are not built.
"""

from __future__ import annotations

import contextlib
import logging
import time
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from sonara.core.config import get_settings
from sonara.core.errors import BadRequest, Conflict, NotFound
from sonara.core.timeutil import utcnow
from sonara.models import (
    VaultDestination,
    VaultJob,
    VaultPointCopy,
    VaultPolicy,
    VaultRecoveryPoint,
    VaultRestoreTest,
)
from sonara.services.vault import alerts, crypto, events, jobs, registry
from sonara.services.vault import recovery_reader as reader
from sonara.services.vault.repository import RepositoryError
from sonara.services.vault.store import (
    ObjectMissing,
    QuotaReached,
    StoreError,
    StoreUnavailable,
    TransferBlocked,
)

logger = logging.getLogger("sonara.vault.restore_tests")

DB_PREFIX = "sonara_vault_test_"
SAMPLE_FILES = 5
DECODE_FILES = 5
LEFTOVER_AFTER = timedelta(hours=6)
FINAL = ("passed", "failed", "not_available", "cancelled")
GOOD = ("passed", "skipped", "not_available")

__all__ = ["can_create_databases", "overdue", "start", "sweep_leftovers"]


# --- starting -----------------------------------------------------------------------------------------------------


def start(
    db: Session,
    *,
    point_id: uuid.UUID,
    scope: str,
    origin: str,
    actor_id: uuid.UUID | None,
    destination_id: uuid.UUID | None = None,
) -> VaultJob:
    """Queue a ``restore_test`` job for a point with ``scope`` (``RESTORE_TEST_SCOPES``)."""
    if scope not in registry.RESTORE_TEST_SCOPES:
        raise BadRequest(
            "Unknown restore test scope.", details={"scopes": list(registry.RESTORE_TEST_SCOPES)}
        )
    point = db.get(VaultRecoveryPoint, point_id)
    if point is None:
        raise NotFound("Recovery point not found.")
    if point.status not in ("complete", "partial"):
        raise Conflict("Only stored recovery points can be tested.", details={"reason": "point_not_stored"})
    if "database" not in (point.categories or []) and point.kind != "legacy":
        raise Conflict("This recovery point holds no database to test.", details={"reason": "no_database"})
    copies = db.scalar(select(func.count()).select_from(VaultPointCopy).where(
        VaultPointCopy.point_id == point_id, VaultPointCopy.state.in_(("stored", "verified")),
        *([VaultPointCopy.destination_id == destination_id] if destination_id else []),
    ))  # fmt: skip
    if not copies:
        raise Conflict("The recovery point has no stored copy to test.", details={"reason": "no_copy"})
    test = VaultRestoreTest(point_id=point_id, policy_id=point.policy_id, scope=scope, status="queued",
                            requested_by_id=actor_id)  # fmt: skip
    db.add(test)
    db.flush()
    job, created = jobs.create_or_get(
        db, "restore_test", job_key=f"restore_test:{point_id}:{scope}", origin=origin, actor_id=actor_id,
        params={"scope": scope, **({"destination_id": str(destination_id)} if destination_id else {})},
        point_id=point_id, policy_id=point.policy_id, test_id=test.id, destination_id=destination_id,
    )  # fmt: skip
    if not created:  # the same test is already queued or running
        db.delete(test)
        db.flush()
        return job
    test.job_id = job.id
    db.flush()
    return job


def overdue(db: Session, policy_id: uuid.UUID) -> bool:
    """Whether the policy's last passing restore test is older than its interval (or there is none). False when the
    policy sets no interval (``restore_test.every_days``)."""
    policy = db.get(VaultPolicy, policy_id)
    every = _every_days(policy)
    if every is None:
        return False
    last = db.scalar(select(func.max(VaultRestoreTest.finished_at)).where(
        VaultRestoreTest.policy_id == policy_id, VaultRestoreTest.status == "passed"))  # fmt: skip
    return last is None or last < utcnow() - timedelta(days=every)


def _every_days(policy: VaultPolicy | None) -> float | None:
    value = (policy.restore_test or {}).get("every_days") if policy is not None else None
    return (
        float(value) if isinstance(value, int | float) and not isinstance(value, bool) and value > 0 else None
    )


# --- the database server ------------------------------------------------------------------------------------------


def _admin_engine() -> Any:
    return create_engine(
        get_settings().resolved_database_url, poolclass=NullPool, isolation_level="AUTOCOMMIT"
    )


def can_create_databases() -> tuple[bool, bool, str | None]:
    """(may create databases, is superuser, reason when it may not). Tests replace it to simulate a limited role."""
    engine = _admin_engine()
    try:
        with engine.connect() as conn:
            row = conn.execute(
                text("SELECT rolcreatedb, rolsuper FROM pg_roles WHERE rolname = current_user")
            ).first()
    finally:
        engine.dispose()
    if row is None:
        return False, False, "Sonara's database role couldn't be read."
    createdb, superuser = bool(row[0]), bool(row[1])
    if not (createdb or superuser):
        return False, False, ("Sonara's database role can't create databases (CREATEDB). Grant it with ALTER ROLE "
                              "… CREATEDB to run restore tests.")  # fmt: skip
    return True, superuser, None


def _test_url(name: str) -> str:
    return (
        make_url(get_settings().resolved_database_url)
        .set(database=name)
        .render_as_string(hide_password=False)
    )


def _create_database(name: str) -> None:
    engine = _admin_engine()
    try:
        with engine.connect() as conn:
            conn.execute(text(f"CREATE DATABASE \"{name}\" TEMPLATE template0 ENCODING 'UTF8'"))
    finally:
        engine.dispose()


def _drop_database(name: str) -> bool:
    if not name.startswith(DB_PREFIX) or not name.replace("_", "").isalnum():
        return False
    engine = _admin_engine()
    try:
        with engine.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        return True
    except Exception:
        logger.warning("the restore test database couldn't be dropped", exc_info=True)
        return False
    finally:
        engine.dispose()


# --- running ------------------------------------------------------------------------------------------------------


def _choose_copy(db: Session, point: VaultRecoveryPoint, wanted: str | None) -> VaultDestination | None:
    copies = list(db.scalars(select(VaultPointCopy).where(VaultPointCopy.point_id == point.id,
                                                          VaultPointCopy.state.in_(("stored", "verified")))))  # fmt: skip
    destinations = [db.get(VaultDestination, c.destination_id) for c in copies]
    usable = [d for d in destinations if d is not None and (not wanted or str(d.id) == wanted)]
    usable.sort(key=lambda d: (d.kind != "builtin", d.name))  # the local copy first: no transfer, no cost
    return usable[0] if usable else None


def _media(ctx: jobs.JobContext, test: VaultRestoreTest, store: Any, encryption: Any, info: reader.PointInfo,
           drill: Path) -> dict[str, Any]:  # fmt: skip
    """Restore and check the scope's files into ``drill``. Returns the media report."""
    from sonara.services.vault import recovery_checks
    from sonara.services.vault.repository import get_object

    work = ctx.work_dir / "lists"
    work.mkdir(parents=True, exist_ok=True)
    points = reader.chain(store, encryption, info)
    state = reader.ChainState(ctx.work_dir / "chain.sqlite")
    report: dict[str, Any] = {"files": 0, "restored": 0, "mismatched": 0, "missing": 0, "bytes": 0,
                              "decoded": 0, "decode_failed": 0, "decode": "not_checked", "problems": []}  # fmt: skip
    try:
        state.resolve(store, encryption, points, work)
        report["files"] = state.count()
        candidates: list[reader.FileEntry] = []
        for _key, entry in state.entries():
            if entry.restorable:
                candidates.append(entry)
                if test.scope != "full":
                    candidates.sort(key=lambda e: (e.t != "audio", e.size))
                    del candidates[SAMPLE_FILES * 4 :]
        if test.scope != "full":
            candidates = candidates[:SAMPLE_FILES]
        decoded = 0
        for number, entry in enumerate(candidates):
            if ctx.should_stop():
                ctx.db.refresh(ctx.job)
                if ctx.job.cancel_requested:
                    test.status, test.finished_at = "cancelled", utcnow()
                ctx.checkpoint()  # raises: cancelled or paused (the caller's finally drops the database)
            assert entry.obj is not None
            target = drill / f"file-{number}"
            try:
                get_object(store, entry.obj, target, encryption, plaintext_sha256=entry.sha256,
                           plaintext_size=entry.size)  # fmt: skip
            except crypto.DecryptFailed:
                report["mismatched"] += 1
                if len(report["problems"]) < 20:
                    report["problems"].append(f"a {entry.t} file doesn't match its checksum")
                continue
            except ObjectMissing:
                report["missing"] += 1
                if len(report["problems"]) < 20:
                    report["problems"].append(f"a {entry.t} file is missing from the repository")
                continue
            report["restored"] += 1
            report["bytes"] += entry.size
            if entry.t in ("audio", "video") and decoded < DECODE_FILES:
                result = recovery_checks.decode(target)
                if result["status"] == "not_available":
                    report["decode"] = "not_available"
                elif result["status"] == "passed":
                    decoded += 1
                    report["decoded"] += 1
                else:
                    decoded += 1
                    report["decode_failed"] += 1
                    if len(report["problems"]) < 20:
                        report["problems"].append(f"a {entry.t} file doesn't decode: {result['message']}")
            with contextlib.suppress(OSError):
                target.unlink()
        if report["decode"] != "not_available":
            report["decode"] = "checked" if report["decoded"] or report["decode_failed"] else "not_checked"
        test.media_sampled = len(candidates)
        test.media_ok = report["restored"]
    finally:
        state.close()
    return report


def _media_check(test: VaultRestoreTest, media: dict[str, Any] | None) -> dict[str, Any]:
    if test.scope == "metadata" or media is None:
        return {"status": "skipped", "message": "The metadata scope restores no media."}
    sampled = test.media_sampled
    if not sampled:
        return {
            "status": "skipped",
            "message": "The point holds no media files.",
            "files": media.get("files", 0),
        }
    bad = media["mismatched"] + media["missing"] + media["decode_failed"]
    decode = ("Not decoded: FFmpeg isn't installed." if media["decode"] == "not_available"
              else f"{media['decoded']} decoded.")  # fmt: skip
    message = f"{media['restored']} of {sampled} files restored with matching SHA-256. {decode}"
    return {"status": "failed" if bad else "passed", "message": message, "sampled": sampled,
            "restored": media["restored"], "mismatched": media["mismatched"], "missing": media["missing"],
            "decoded": media["decoded"], "decode_failed": media["decode_failed"], "decode": media["decode"]}  # fmt: skip


def _config_check(store: Any, encryption: Any, info: reader.PointInfo, work: Path) -> dict[str, Any]:
    """The configuration snapshot parses and its settings groups match this Sonara's schemas."""
    import json

    from pydantic import ValidationError

    from sonara.services.settings import GROUPS

    if info.config is None:
        return {"status": "skipped", "message": "The point has no configuration snapshot."}
    target = work / "config.json"
    try:
        reader.download_part(store, info.config, target, encryption)
        with open(target, "rb") as handle:
            snapshot = json.load(handle)
    except (crypto.DecryptFailed, ObjectMissing):
        return {"status": "failed", "message": "The configuration snapshot is missing or damaged."}
    except ValueError:
        return {"status": "failed", "message": "The configuration snapshot is unreadable."}
    finally:
        with contextlib.suppress(OSError):
            target.unlink()
    if not isinstance(snapshot, dict):
        return {"status": "failed", "message": "The configuration snapshot is unreadable."}
    raw_groups = snapshot.get("settings")
    groups: dict[str, Any] = raw_groups if isinstance(raw_groups, dict) else {}
    bad = []
    for name, value in groups.items():
        schema = GROUPS.get(name)
        if schema is None or not isinstance(value, dict):
            continue
        try:
            schema.model_validate(value)
        except ValidationError:
            bad.append(name)
    if bad:
        return {
            "status": "failed",
            "message": f"Settings that don't match this Sonara: {', '.join(sorted(bad))}.",
        }
    return {
        "status": "passed",
        "message": f"The configuration snapshot parses ({len(groups)} settings groups).",
    }


def _finish(db: Session, test: VaultRestoreTest, status: str, report: dict[str, Any], *, started: float | None,
            destination: VaultDestination | None, job_id: uuid.UUID) -> None:  # fmt: skip
    from sonara.services.vault import verification

    test.status = status
    test.finished_at = utcnow()
    if started is not None:
        test.duration_s = round(time.monotonic() - started, 3)
        report["duration_s"] = test.duration_s
        restored = int(report.get("bytes_restored") or 0)
        if restored and test.duration_s:
            report["throughput_bps"] = round(restored / test.duration_s)
    test.report = events.clean(report)
    db.flush()
    point = db.get(VaultRecoveryPoint, test.point_id) if test.point_id else None
    policy = db.get(VaultPolicy, test.policy_id) if test.policy_id else None
    checks = test.checks or {}
    passed = sum(1 for c in checks.values() if c.get("status") in GOOD)
    failed = sum(1 for c in checks.values() if c.get("status") == "failed")
    payload: dict[str, Any] = {"test_id": test.id, "job_id": job_id, "point_id": test.point_id,
                               "policy_id": test.policy_id, "policy_name": policy.name if policy else None,
                               "scope": test.scope, "duration_s": test.duration_s, "checks_passed": passed,
                               "checks_failed": failed}  # fmt: skip
    subject: tuple[str, str | uuid.UUID] = (
        ("policy", test.policy_id) if test.policy_id else ("point", str(test.point_id or ""))
    )
    if status == "passed":
        events.emit(db, "vault.restore_test_completed", {**payload, "media_sampled": test.media_sampled,
                                                          "media_ok": test.media_ok})  # fmt: skip
        alerts.resolve(db, "restore_test_failed", subject)
        if test.policy_id:
            alerts.resolve(db, "restore_test_overdue", ("policy", test.policy_id))
    elif status == "failed":
        error = str(report.get("error") or "A check didn't pass.")
        events.emit(db, "vault.restore_test_failed", {**payload, "error": error})
        _, opened = alerts.open_alert(db, "restore_test_failed", subject,
                                      f"A restore test failed: {error}", details={"test_id": str(test.id)})  # fmt: skip
        if opened:
            events.notify_admins(db, "Restore test failed", error, severity="critical", data={"test_id": test.id},
                                 group_key=f"vault:restore_test:{subject[1]}")  # fmt: skip
    if point is not None and status in ("passed", "failed") and destination is not None:
        verification.record_result(db, point, level="full_restore" if test.scope == "full" else "sample_restore",
                                   passed=status == "passed", destination_id=destination.id,
                                   checked=passed + failed, failed=failed, job_id=job_id,
                                   details={"restore_test_id": str(test.id), "scope": test.scope,
                                            "failures": [{"part": name, "problem": c.get("message")}
                                                         for name, c in checks.items()
                                                         if c.get("status") == "failed"][:20]})  # fmt: skip
    if test.policy_id:
        from sonara.services.vault import objectives

        try:
            objectives.evaluate(db, test.policy_id, record=True)
        except Exception:
            logger.warning("recovery objectives couldn't be evaluated after a restore test", exc_info=True)
    db.flush()


def _run(ctx: jobs.JobContext) -> dict[str, Any]:
    from sonara.services import backup
    from sonara.services.vault import keys, paths, recovery_checks
    from sonara.services.vault.store import open_store

    db, job = ctx.db, ctx.job
    test = db.get(VaultRestoreTest, job.test_id) if job.test_id else None
    if test is None:
        ctx.fail("The restore test no longer exists.")
    if test.status in FINAL:
        return {"status": test.status}
    if test.database_name:  # an earlier run stopped half-way: its database goes first
        _drop_database(test.database_name)
    point = db.get(VaultRecoveryPoint, test.point_id) if test.point_id else None
    if point is None:
        _finish(db, test, "failed", {"error": "The recovery point no longer exists."}, started=None,
                destination=None, job_id=job.id)  # fmt: skip
        return {"status": "failed"}
    test.status, test.checks = "running", {}
    ctx.step("restore test")
    allowed, superuser, reason = can_create_databases()
    if not allowed:
        _finish(db, test, "not_available", {"error": reason, "reason": "createdb"}, started=None, destination=None,
                job_id=job.id)  # fmt: skip
        return {"status": "not_available"}
    destination = _choose_copy(db, point, ctx.params.get("destination_id"))
    if destination is None:
        _finish(db, test, "failed", {"error": "The recovery point has no stored copy."}, started=None,
                destination=None, job_id=job.id)  # fmt: skip
        return {"status": "failed"}
    name = f"{DB_PREFIX}{uuid.uuid4().hex[:8]}"
    test.database_name = name
    ctx.checkpoint()  # the name is recorded before the database exists, so a crash leaves a known leftover
    started = time.monotonic()
    checks: dict[str, dict[str, Any]] = {}
    report: dict[str, Any] = {"destination_id": str(destination.id), "scope": test.scope}
    drill = paths.drill_dir(test.id)
    created = False
    try:
        store = open_store(db, destination)
        try:
            encryption = keys.encryption_for(db, destination, reading=True)
            checks["key_available"] = {"status": "passed" if destination.encryption == "age" else "skipped",
                                       "message": "The point's key is available." if destination.encryption == "age"
                                       else "The destination isn't encrypted."}  # fmt: skip
        except keys.KeyUnavailable as exc:
            checks["key_available"] = {"status": "failed", "message": str(exc)}
            raise _TestFailed("The point's encryption key isn't available.") from None
        try:
            info = reader.read_point(store, point.id, encryption)
        except crypto.DecryptFailed:
            checks["key_available"] = {"status": "failed", "message": "The key doesn't open this point."}
            raise _TestFailed("The point's manifest doesn't decrypt with the available keys.") from None
        if info.database is None:
            raise _TestFailed("The point holds no database archive.")
        archive = ctx.work_dir / "database.tar.gz"
        try:
            reader.download_part(store, info.database, archive, encryption)
        except crypto.DecryptFailed:
            raise _TestFailed("The database archive doesn't decrypt or doesn't match its checksum.") from None
        except ObjectMissing:
            raise _TestFailed("The database archive is missing from the destination.") from None
        report["bytes_restored"] = archive.stat().st_size
        _create_database(name)
        created = True
        url = _test_url(name)
        try:
            restored = backup.restore_database(archive, url=url, log=lambda message: None, upgrade=True)
        except backup.BackupError as exc:
            checks["restore"] = {"status": "failed", "message": str(exc)[:300]}
            raise _TestFailed(f"The database couldn't be restored: {exc}") from None
        rows = sum(restored["tables"].values())
        checks["row_counts"] = {"status": "passed", "message": f"{rows} rows in {len(restored['tables'])} tables "
                                "match the archive's manifest.", "tables": len(restored["tables"]), "rows": rows}  # fmt: skip
        report["database"] = {"revision_restored": restored["alembic_revision"], "revision": restored["revision"],
                              "tables": len(restored["tables"]), "rows": rows}  # fmt: skip
        engine = create_engine(url, poolclass=NullPool)
        try:
            with engine.connect() as conn:
                checks.update(recovery_checks.database_checks(conn, amcheck_allowed=superuser))
                conn.commit()
        finally:
            engine.dispose()
        checks["configuration_snapshot"] = _config_check(store, encryption, info, ctx.work_dir)
        media = None
        if test.scope != "metadata":
            media = _media(ctx, test, store, encryption, info, drill)
            report["media"] = {k: v for k, v in media.items() if k != "problems"}
            report["media_problems"] = media["problems"]
            report["bytes_restored"] = int(report["bytes_restored"]) + int(media["bytes"])
        checks["media"] = _media_check(test, media)
        test.checks = checks
        failed = [k for k, c in checks.items() if c.get("status") == "failed"]
        if failed:
            report["error"] = f"Checks that didn't pass: {', '.join(failed)}."
        status = "failed" if failed else "passed"
    except (StoreUnavailable, TransferBlocked, QuotaReached):
        test.status, test.checks = "queued", {}
        raise
    except _TestFailed as exc:
        checks.setdefault("restore", {"status": "failed", "message": str(exc)})
        test.checks = checks
        report["error"] = str(exc)
        status = "failed"
    except (RepositoryError, StoreError) as exc:
        test.checks = checks
        report["error"] = str(exc)[:300]
        status = "failed"
    finally:
        if created or test.database_name:
            _drop_database(name)
        paths.remove(drill)
    _finish(db, test, status, report, started=started, destination=destination, job_id=job.id)
    return {"status": status, "test_id": str(test.id)}


class _TestFailed(Exception):
    pass


jobs.register("restore_test", _run)


# --- scheduling and leftovers -------------------------------------------------------------------------------------


def sweep_leftovers(db: Session) -> dict[str, int]:
    """Drop the temporary databases of this installation's tests that ended or stopped (running for over 6 hours)
    and remove drill folders without a running test. Only names this installation recorded are dropped: the
    database server may be shared."""
    now = utcnow()
    dropped = removed = 0
    rows = list(db.scalars(select(VaultRestoreTest).where(VaultRestoreTest.database_name.is_not(None))))
    existing = _existing_databases()
    running: set[str] = set()
    for test in rows:
        name = str(test.database_name)
        active = test.status in ("queued", "running") and test.created_at > now - LEFTOVER_AFTER
        if active:
            running.add(str(test.id))
            continue
        if name in existing and _drop_database(name):
            dropped += 1
        if test.status in ("queued", "running"):
            test.status, test.finished_at = "failed", now
            test.report = {**(test.report or {}), "error": "The test stopped before it finished."}
    from sonara.services.vault import paths

    drills = paths.area("drills")
    active_jobs = {
        str(i) for i in db.scalars(select(VaultJob.id).where(VaultJob.status.in_(registry.JOB_ACTIVE)))
    }
    for entry in drills.iterdir():
        if entry.is_symlink() or not entry.is_dir() or entry.name in running or entry.name in active_jobs:
            continue
        paths.remove(entry)
        removed += 1
    db.flush()
    return {"databases": dropped, "drills": removed}


def _existing_databases() -> set[str]:
    engine = _admin_engine()
    try:
        with engine.connect() as conn:
            return {str(r[0]) for r in conn.execute(text("SELECT datname FROM pg_database WHERE datname LIKE :p"),
                                                     {"p": DB_PREFIX + "%"})}  # fmt: skip
    finally:
        engine.dispose()


def schedule(db: Session) -> dict[str, Any]:
    """Maintenance step ``restore_tests.schedule``: sweep leftovers, start each enabled policy's due test (its newest
    stored point with a database, ``restore_test.scope``, default ``metadata``) and open or resolve
    ``restore_test_overdue``."""
    swept = sweep_leftovers(db)
    started = 0
    for policy in db.scalars(
        select(VaultPolicy).where(VaultPolicy.enabled.is_(True)).order_by(VaultPolicy.name)
    ):
        every = _every_days(policy)
        if every is None:
            continue
        subject = ("policy", policy.id)
        if not overdue(db, policy.id):
            alerts.resolve(db, "restore_test_overdue", subject)
            continue
        scope = (policy.restore_test or {}).get("scope")
        scope = scope if scope in registry.RESTORE_TEST_SCOPES else "metadata"
        point = db.scalar(select(VaultRecoveryPoint).where(
            VaultRecoveryPoint.policy_id == policy.id, VaultRecoveryPoint.status.in_(("complete", "partial")),
            VaultRecoveryPoint.categories.contains(["database"]),
            VaultRecoveryPoint.id.in_(select(VaultPointCopy.point_id).where(
                VaultPointCopy.state.in_(("stored", "verified")))),
        ).order_by(VaultRecoveryPoint.created_at.desc()).limit(1))  # fmt: skip
        if point is not None:
            try:
                start(db, point_id=point.id, scope=scope, origin="schedule", actor_id=None)
                started += 1
            except (Conflict, NotFound, BadRequest):
                pass
        last = db.scalar(select(func.max(VaultRestoreTest.finished_at)).where(
            VaultRestoreTest.policy_id == policy.id, VaultRestoreTest.status == "passed"))  # fmt: skip
        reference = last or policy.created_at
        if reference < utcnow() - timedelta(days=every + 2):
            alerts.open_alert(db, "restore_test_overdue", subject,
                              f"“{policy.name}” has no passed restore test in the last {int(every)} day(s).",
                              details={"policy_id": str(policy.id)})  # fmt: skip
    return {"started": started, **swept}


def _register_maintenance() -> None:
    from sonara.services.vault import maintenance

    maintenance.register("restore_tests.schedule", schedule, order=70)


_register_maintenance()
