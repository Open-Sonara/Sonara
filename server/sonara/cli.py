"""``sonara`` command-line entry point.

sonara api [--reload]       run the HTTP API (applies migrations first unless SONARA_AUTO_MIGRATE=false)
sonara worker               run a Celery worker
sonara scheduler            run the scheduler
sonara migrate              apply database migrations
sonara reset-password USER  set a new password for USER (prompted)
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
    ):
        path.mkdir(parents=True, exist_ok=True)
    master_secret()  # creates the persistent secret key on first start


def cmd_migrate(_: argparse.Namespace) -> int:
    from sonara.db.migrations import upgrade_to_head, wait_for_database

    wait_for_database()
    upgrade_to_head()
    logger.info("database schema is up to date")
    return 0


def cmd_api(args: argparse.Namespace) -> int:
    import uvicorn

    from sonara.db.migrations import upgrade_to_head, wait_for_database, wait_for_migrations

    settings = get_settings()
    _prepare_storage()
    wait_for_database()
    if settings.auto_migrate:
        upgrade_to_head()
    else:
        wait_for_migrations()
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
    )
    return 0


def cmd_worker(args: argparse.Namespace) -> int:
    from sonara.db.migrations import wait_for_database, wait_for_migrations
    from sonara.worker.app import QUEUES, celery_app

    _prepare_storage()
    wait_for_database()
    wait_for_migrations()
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

    health = sub.add_parser("healthcheck", help="container healthcheck")
    health.add_argument("role", choices=["api", "worker", "scheduler"])
    health.set_defaults(func=cmd_healthcheck)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
