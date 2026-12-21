"""``sonara`` command-line entry point.

sonara api [--reload]       run the HTTP API (applies migrations first unless SONARA_AUTO_MIGRATE=false)
sonara worker               run a Celery worker
sonara scheduler            run the scheduler
sonara migrate              apply database migrations
sonara reset-password USER  set a new password for USER (prompted)
sonara backup [--no-secret-key] [--no-artwork]   write a Sonara Vault recovery point to this server's backup folder
sonara backup --output FILE [--no-secret-key] [--no-artwork]   write a plain backup archive file instead
sonara restore FILE [--yes]  replace this installation's data with a backup (stop Sonara first)
sonara restore --backup-id ID [--yes]  the same with a recovery point or backup listed in Sonara (needs the database)
sonara library relocate --from /music --to /data/music   point library folders at a new mount path
"""

from __future__ import annotations

import argparse
import getpass
import logging
import sys

from sonara.core.config import get_settings
from sonara.core.logging import configure_logging

logger = logging.getLogger("sonara.cli")


def _prepare_storage() -> None:
    from sonara.core.crypto import master_secret

    settings = get_settings()
    for path in (
        settings.resolved_config_dir,
        settings.resolved_artwork_dir,
        settings.resolved_cache_dir,
        settings.resolved_backup_dir,
        settings.resolved_downloads_dir,
        settings.resolved_inbox_dir,
        settings.resolved_quarantine_dir,
    ):
        path.mkdir(parents=True, exist_ok=True)
    master_secret()  # creates the persistent secret key on first start


def _prepare_vault() -> None:
    """Sonara Vault's start-up work after migrations (the built-in destination, registered steps); never fatal."""
    from sonara.services.vault import bootstrap

    bootstrap.ensure_quietly()


def _backup_before_upgrade() -> None:
    """Sonara Vault's pre-upgrade recovery point when migrations are pending; a failure stops the start."""
    from sonara.services.vault import engine_upgrade

    try:
        engine_upgrade.run_if_needed()
    except engine_upgrade.PreUpgradeFailed as exc:
        logger.critical("not updating the database: %s. Fix the backup folder (SONARA_BACKUP_DIR) or set "
                        "SONARA_VAULT_PREUPGRADE_BACKUP=off to update without this backup.", exc)  # fmt: skip
        raise SystemExit(f"Sonara didn't start: {exc}.") from None


def cmd_migrate(_: argparse.Namespace) -> int:
    from sonara.db.migrations import upgrade_to_head, wait_for_database

    wait_for_database()
    _backup_before_upgrade()
    upgrade_to_head()
    logger.info("database schema is up to date")
    _prepare_vault()
    return 0


def cmd_api(args: argparse.Namespace) -> int:
    import uvicorn

    from sonara.db.migrations import upgrade_to_head, wait_for_database, wait_for_migrations

    settings = get_settings()
    _prepare_storage()
    wait_for_database()
    if settings.auto_migrate:
        _backup_before_upgrade()
        upgrade_to_head()
    else:
        wait_for_migrations()
    _prepare_vault()
    uvicorn.run(
        "sonara.main:create_app",
        factory=True,
        host=settings.api_host,
        port=settings.api_port,
        reload=args.reload,
        proxy_headers=False,  # client IPs are resolved by sonara.core.net with a trusted-proxy list
        access_log=False,
        log_config=None,
        timeout_graceful_shutdown=20,
        # Sockets: no message is larger than a preset that isn't saved yet, and what is sent many times a second to several
        # screens isn't worth packing again for each of them
        ws_max_size=256 * 1024,
        ws_per_message_deflate=False,
    )
    return 0


def cmd_worker(args: argparse.Namespace) -> int:
    from sonara.db.migrations import wait_for_database, wait_for_migrations
    from sonara.db.session import get_engine
    from sonara.worker.app import QUEUES, celery_app

    _prepare_storage()
    wait_for_database()
    wait_for_migrations()
    get_engine().dispose()  # close the checks' connections before the pool processes are forked
    argv = ["worker", "--loglevel", get_settings().log_level, "-Q", ",".join(args.queues or QUEUES)]
    if args.concurrency:
        argv += ["--concurrency", str(args.concurrency)]
    # Celery's default prefork pool is unavailable on Windows (development machines only).
    pool = args.pool or ("threads" if sys.platform == "win32" else None)
    if pool:
        argv += ["--pool", pool]
    celery_app.worker_main(argv)
    return 0


def cmd_scheduler(_: argparse.Namespace) -> int:
    from sonara.db.migrations import wait_for_database, wait_for_migrations
    from sonara.scheduler.loop import Scheduler

    _prepare_storage()
    wait_for_database()
    wait_for_migrations()
    scheduler = Scheduler()
    scheduler.install_signal_handlers()
    scheduler.run()
    return 0


def cmd_reset_password(args: argparse.Namespace) -> int:
    from sonara.core.security import hash_password
    from sonara.core.timeutil import utcnow
    from sonara.db.session import session_scope
    from sonara.services import accounts, audit
    from sonara.services import auth as auth_service

    password = getpass.getpass("New password: ")
    if password != getpass.getpass("Repeat password: "):
        print("Passwords do not match.", file=sys.stderr)
        return 1
    with session_scope() as db:
        user = accounts.find_by_login(db, args.username)
        if user is None:
            print(f"No user named {args.username!r}.", file=sys.stderr)
            return 1
        problems = accounts.password_problems(password, user.username)
        if problems:
            print("Password " + "; ".join(problems) + ".", file=sys.stderr)
            return 1
        user.password_hash = hash_password(password)
        user.password_changed_at = utcnow()
        auth_service.revoke_user_sessions(db, user.id)
        audit.record(db, "user.password_reset_cli", target_type="user", target_id=user.id)
    print(f"Password updated for {args.username}; existing sessions were signed out.")
    return 0


def cmd_backup(args: argparse.Namespace) -> int:
    from pathlib import Path

    from sonara.db.migrations import wait_for_database
    from sonara.services import backup

    wait_for_database()
    if args.output:
        options = backup.Options(
            include_secret_key=not args.no_secret_key, include_artwork=not args.no_artwork
        )
        path, manifest = backup.create(options, path=Path(args.output))
        rows = sum(t["rows"] for t in manifest["tables"].values())
        print(f"Backup written to {path} ({path.stat().st_size / 1024 / 1024:.1f} MB, {rows} rows, "
              f"includes: {', '.join(manifest['includes']) or 'database only'}).")  # fmt: skip
        if "secret_key" in manifest["includes"]:
            print("It contains the secret key that decrypts stored credentials. Keep it somewhere safe.")
        return 0
    from sonara.core.errors import SonaraError
    from sonara.db.session import session_scope
    from sonara.services.vault import bootstrap, engine

    categories = ["database", "configuration"]
    if not args.no_secret_key:
        categories.append("secret_key")
    if not args.no_artwork:
        categories.append("artwork")
    try:
        with session_scope() as db:
            bootstrap.ensure(db)
            db.commit()
            builtin = bootstrap.builtin_destination(db)
            point = engine.create_point_sync(db, kind="full" if not args.no_artwork else "metadata",
                                             categories=categories,
                                             destination_ids=[builtin.id] if builtin is not None else [],
                                             origin="cli", actor_id=None)  # fmt: skip
            counts, status, point_id = dict(point.counts or {}), point.status, point.id
            coverage = dict(point.coverage or {})
    except SonaraError as exc:
        print(f"Backup failed: {exc.message}", file=sys.stderr)
        return 1
    print(f"Recovery point {point_id} written to this server's backup folder ({status}; "
          f"{counts.get('rows', 0)} rows, {counts.get('assets', 0)} files). Sonara Vault lists it.")  # fmt: skip
    secret = (coverage.get("categories") or {}).get("secret_key") or {}
    if secret.get("state") == "complete":
        print(
            "It contains the secret key that decrypts stored credentials. Copy the backup folder somewhere safe."
        )
    elif secret.get("reason") == "from_environment":
        print("The secret key comes from SONARA_SECRET_KEY: keep that value safe yourself.")
    return 0 if status == "complete" else 2


def cmd_restore(args: argparse.Namespace) -> int:
    from pathlib import Path

    from sonara.db.migrations import wait_for_database
    from sonara.services import backup

    if args.backup_id:
        import uuid

        from sonara.db.session import session_scope
        from sonara.services.vault import engine_legacy

        wait_for_database()
        try:
            with session_scope() as db:
                path = engine_legacy.fetch_database(db, uuid.UUID(args.backup_id))
        except Exception as exc:
            print(f"Can't get that backup: {getattr(exc, 'message', None) or exc}", file=sys.stderr)
            return 1
        print(f"Fetched the backup's database to {path}.")
    elif args.file:
        path = Path(args.file)
    else:
        print("Name a backup file, or --backup-id with a backup listed in Sonara.", file=sys.stderr)
        return 1
    try:
        info = backup.inspect(path)
    except (OSError, backup.BackupError) as exc:
        print(f"Can't use {path}: {exc}", file=sys.stderr)
        return 1
    m = info.manifest
    rows = sum(t["rows"] for t in m["tables"].values())
    print(f"Backup from {m['created_at']} (Sonara {m['sonara_version']}, revision {m['alembic_revision']}, "
          f"{rows} rows; includes: {', '.join(m['includes']) or 'database only'}).")  # fmt: skip
    print(
        "Restoring REPLACES everything in this installation's database. Stop the api, worker and scheduler first."
    )
    if not args.yes and input("Type RESTORE to continue: ").strip() != "RESTORE":
        print("Cancelled.")
        return 1
    wait_for_database()
    try:
        backup.restore(path, log=print)
    except backup.BackupError as exc:
        print(f"Restore failed: {exc}", file=sys.stderr)
        return 1
    print("Restore complete. Start Sonara again.")
    return 0


def cmd_relocate(args: argparse.Namespace) -> int:
    """Rewrite library folder paths after moving the music mount (files keep their relative paths)."""
    from pathlib import PurePosixPath

    from sqlalchemy import select

    from sonara.db.session import session_scope
    from sonara.models import LibraryRoot
    from sonara.services import audit
    from sonara.services.storage import locations as storage_locations

    old = PurePosixPath(args.from_path.replace("\\", "/").rstrip("/") or "/")
    new = PurePosixPath(args.to_path.replace("\\", "/").rstrip("/") or "/")
    bases = [PurePosixPath(str(b).replace("\\", "/")) for b in get_settings().library_bases]
    if not any(new == b or b in new.parents for b in bases):
        print(f"{new} isn't inside the allowed library locations ({', '.join(map(str, bases))}). "
              "Set SONARA_LIBRARY_BASES first.", file=sys.stderr)  # fmt: skip
        return 1
    changed = []
    with session_scope() as db:
        for root in db.scalars(select(LibraryRoot).order_by(LibraryRoot.name)):
            if root.path.startswith("storage://"):
                continue  # a root on a remote storage location: no folder to move
            path = PurePosixPath(root.path.replace("\\", "/"))
            if path == old or old in path.parents:
                target = new / path.relative_to(old)
                changed.append((root.name, str(path), str(target)))
                if not args.dry_run:
                    root.path = str(target)
                    storage_locations.sync_root(db, root)  # the root's location follows its folder
        if args.dry_run:
            db.rollback()
        elif changed:
            audit.record(
                db, "library_root.relocate", details={"from": str(old), "to": str(new), "roots": len(changed)}
            )
    for name, before, after in changed:
        print(f"{name}: {before} -> {after}")
    print(("Would change" if args.dry_run else "Changed") + f" {len(changed)} library folder(s).")
    return 0


def cmd_healthcheck(args: argparse.Namespace) -> int:
    import socket
    import urllib.request

    from sonara.core.redis import get_redis
    from sonara.services.health import SCHEDULER_HEARTBEAT_KEY, WORKER_HEARTBEAT_PREFIX

    try:
        if args.role == "api":
            port = get_settings().api_port
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v1/health", timeout=4) as resp:
                return 0 if resp.status == 200 else 1
        key = (
            SCHEDULER_HEARTBEAT_KEY
            if args.role == "scheduler"
            else WORKER_HEARTBEAT_PREFIX + f"celery@{socket.gethostname()}"
        )
        return 0 if get_redis().exists(key) else 1
    except Exception as exc:
        print(f"unhealthy: {exc}", file=sys.stderr)
        return 1


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_format)
    parser = argparse.ArgumentParser(prog="sonara", description="Sonara music server")
    sub = parser.add_subparsers(dest="command", required=True)

    api = sub.add_parser("api", help="run the HTTP API")
    api.add_argument("--reload", action="store_true", help="auto-reload on code changes (development)")
    api.set_defaults(func=cmd_api)

    worker = sub.add_parser("worker", help="run a background worker")
    worker.add_argument("--queues", nargs="*", help="queues to consume (default: all)")
    worker.add_argument("--concurrency", type=int, default=None)
    worker.add_argument("--pool", choices=["prefork", "threads", "solo"], default=None)
    worker.set_defaults(func=cmd_worker)

    sub.add_parser("scheduler", help="run the scheduler").set_defaults(func=cmd_scheduler)
    sub.add_parser("migrate", help="apply database migrations").set_defaults(func=cmd_migrate)

    reset = sub.add_parser("reset-password", help="reset a user's password")
    reset.add_argument("username")
    reset.set_defaults(func=cmd_reset_password)

    make_backup = sub.add_parser(
        "backup", help="write a recovery point of the database, configuration, secret key and artwork"
    )
    make_backup.add_argument(
        "--output", help="write a plain backup archive to this file instead of a recovery point"
    )
    make_backup.add_argument("--no-secret-key", action="store_true", help="leave the secret key out")
    make_backup.add_argument("--no-artwork", action="store_true", help="leave artwork out")
    make_backup.set_defaults(func=cmd_backup)

    restore = sub.add_parser(
        "restore", help="replace this installation's data with a backup (stop Sonara first)"
    )
    restore.add_argument("file", nargs="?")
    restore.add_argument(
        "--backup-id",
        help="restore a recovery point or backup listed in Sonara (fetched from where it is stored)",
    )
    restore.add_argument("--yes", action="store_true", help="don't ask for confirmation")
    restore.set_defaults(func=cmd_restore)

    library = sub.add_parser("library", help="library maintenance")
    library_sub = library.add_subparsers(dest="library_command", required=True)
    relocate = library_sub.add_parser("relocate", help="point library folders at a new mount path")
    relocate.add_argument("--from", dest="from_path", required=True, help="old container path, e.g. /music")
    relocate.add_argument("--to", dest="to_path", required=True, help="new container path, e.g. /data/music")
    relocate.add_argument("--dry-run", action="store_true", help="show what would change")
    relocate.set_defaults(func=cmd_relocate)

    from sonara.cli_vault import register as register_vault

    register_vault(sub)  # sonara vault points|verify|restore (Phase 40; sonara/cli_vault.py)

    health = sub.add_parser("healthcheck", help="container healthcheck")
    health.add_argument("role", choices=["api", "worker", "scheduler"])
    health.set_defaults(func=cmd_healthcheck)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
