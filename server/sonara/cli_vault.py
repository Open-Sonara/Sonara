"""``sonara vault`` — recovery from the command line (Phase 40, decisions §11). ``points`` and ``verify`` need only the
repository and a key: no database, no running Sonara. ``restore`` rebuilds a whole installation from a recovery point
(see :mod:`sonara.services.vault.recovery_instance`).

sonara vault points  --repo REPO [KEY]                      list the recovery points
sonara vault verify  --repo REPO --point ID [--level L] [KEY]   check a point (default: every object decrypts and
                                                            the database archive is intact)
sonara vault restore --repo REPO --point ID [KEY] [--map OLD=NEW …] [--media missing|all|none] [--keep-credentials]
                     [--yes]                                restore this installation from the point (stop Sonara)

REPO is a folder (the built-in destination is ``<SONARA_BACKUP_DIR>/vault/repo``) or ``s3://bucket/prefix`` (with
``--endpoint`` for S3-compatible services, ``--region``; credentials from ``AWS_ACCESS_KEY_ID`` and
``AWS_SECRET_ACCESS_KEY`` or ``--credentials-file``). KEY for encrypted repositories: ``--key-file`` (a recovery kit or
key file; repeat it for keys retired by a rotation), ``--passphrase-env VAR`` (the recovery passphrase is read from the
environment variable VAR, never from the command line) or ``--identity-file`` (an offline key from
``age-keygen -pq=false``).
"""

from __future__ import annotations

import argparse
import configparser
import json
import os
import sys
import uuid
from pathlib import Path
from typing import Any

LEVELS = ("manifest", "existence", "size", "checksum", "decrypt", "database")
OBJECT_LEVEL = {"existence": "existence", "size": "size", "checksum": "checksum", "decrypt": "decrypt",
                "database": "decrypt"}  # fmt: skip

__all__ = ["register"]


def register(sub: Any) -> None:
    """Add ``sonara vault`` to the main parser's subcommands."""
    vault = sub.add_parser("vault", help="Sonara Vault recovery: list, verify and restore recovery points")
    commands = vault.add_subparsers(dest="vault_command", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--repo", required=True, help="the repository: a folder or s3://bucket/prefix")
    common.add_argument("--endpoint", help="S3-compatible endpoint URL (not needed for AWS)")
    common.add_argument("--region", help="S3 region")
    common.add_argument("--credentials-file", help="AWS-style credentials file (default: the environment)")
    common.add_argument("--profile", default="default", help="profile in the credentials file")
    common.add_argument(
        "--key-file", action="append", default=[], help="recovery kit or key file (repeatable)"
    )
    common.add_argument(
        "--passphrase-env", metavar="VAR", help="environment variable holding the recovery passphrase"
    )
    common.add_argument(
        "--identity-file", action="append", default=[], help="offline age identity file (repeatable)"
    )

    points = commands.add_parser("points", parents=[common], help="list the recovery points of a repository")
    points.add_argument("--json", action="store_true", help="print JSON")
    points.set_defaults(func=cmd_points)

    verify = commands.add_parser("verify", parents=[common], help="check a recovery point")
    verify.add_argument("--point", required=True, help="recovery point id")
    verify.add_argument(
        "--level",
        choices=LEVELS,
        default="database",
        help="how deep to check (default: database: everything decrypts and the archive is intact)",
    )
    verify.add_argument("--json", action="store_true", help="print JSON")
    verify.set_defaults(func=cmd_verify)

    restore = commands.add_parser(
        "restore",
        parents=[common],
        help="restore this installation from a recovery point (stop Sonara first)",
    )
    restore.add_argument("--point", required=True, help="recovery point id")
    restore.add_argument(
        "--map",
        action="append",
        default=[],
        metavar="OLD=NEW",
        help="move a library folder, a local storage folder, an s3://bucket/prefix or an "
        "endpoint (repeatable)",
    )
    restore.add_argument(
        "--media",
        choices=("missing", "all", "none"),
        default="missing",
        help="missing (default): files that aren't there; all: also replace differing files (kept "
        "as .before-restore); none: no media",
    )
    restore.add_argument(
        "--keep-credentials",
        action="store_true",
        help="keep API keys, app passwords, widget tokens, calendar feeds and Flow webhook tokens",
    )
    restore.add_argument("--work-dir", help="where the checkpoint and temporary files go")
    restore.add_argument("--yes", action="store_true", help="don't ask for confirmation")
    restore.set_defaults(func=cmd_restore)


# --- opening the repository ---------------------------------------------------------------------------------------


class _Failed(Exception):
    pass


def _credentials(args: argparse.Namespace) -> tuple[str, str] | None:
    if args.credentials_file:
        parser = configparser.ConfigParser()
        try:
            with open(args.credentials_file, encoding="utf-8") as handle:
                parser.read_file(handle)
        except (OSError, configparser.Error):
            raise _Failed("The credentials file can't be read.") from None
        if not parser.has_section(args.profile):
            raise _Failed(f"The credentials file has no [{args.profile}] profile.")
        section = parser[args.profile]
        key, secret = section.get("aws_access_key_id"), section.get("aws_secret_access_key")
        if not key or not secret:
            raise _Failed("The credentials file needs aws_access_key_id and aws_secret_access_key.")
        return key.strip(), secret.strip()
    key, secret = os.environ.get("AWS_ACCESS_KEY_ID"), os.environ.get("AWS_SECRET_ACCESS_KEY")
    return (key, secret) if key and secret else None


def _open(args: argparse.Namespace) -> tuple[Any, Any, Any, Any]:
    """(store, header, encryption, key material) for the arguments."""
    from sonara.services.vault import recovery_reader as reader
    from sonara.services.vault.repository import RepositoryError
    from sonara.services.vault.store import StoreError

    credentials = _credentials(args) if args.repo.startswith("s3://") else None
    try:
        store = reader.open_repository(
            args.repo, endpoint=args.endpoint, region=args.region, credentials=credentials
        )
        header = reader.require_header(store)
    except (RepositoryError, StoreError) as exc:
        raise _Failed(str(exc)) from None
    material = reader.KeyMaterial()
    for path in args.key_file:
        try:
            reader.keys_from_file(Path(path), material)
        except RepositoryError as exc:
            raise _Failed(str(exc)) from None
    if args.passphrase_env:
        passphrase = os.environ.get(args.passphrase_env)
        if not passphrase:
            raise _Failed(f"The environment variable {args.passphrase_env} is empty.")
        if not reader.keys_from_passphrase(store, header, passphrase, material):
            raise _Failed("The recovery passphrase doesn't open any key of this repository.")
    for path in args.identity_file:
        try:
            opened = reader.keys_from_identity_file(store, header, Path(path), material)
        except RepositoryError as exc:
            raise _Failed(str(exc)) from None
        if not opened:
            raise _Failed("That offline key doesn't open any key of this repository.")
    if header.encrypted and not material.identities:
        raise _Failed("This repository is encrypted: give --key-file (recovery kit), --passphrase-env or "
                      "--identity-file.")  # fmt: skip
    return store, header, reader.encryption_from(header, material), material


def _point_id(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError:
        raise _Failed("--point takes a recovery point id.") from None


def _run(func: Any, args: argparse.Namespace) -> int:
    from sonara.services.vault import crypto
    from sonara.services.vault.repository import RepositoryError
    from sonara.services.vault.store import StoreError

    try:
        return int(func(args))
    except _Failed as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except crypto.DecryptFailed:
        print(
            "The key given doesn't open this recovery point (wrong key, or the data was altered).",
            file=sys.stderr,
        )
        return 1
    except (RepositoryError, StoreError, crypto.CryptoError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


# --- points -------------------------------------------------------------------------------------------------------


def cmd_points(args: argparse.Namespace) -> int:
    return _run(_points, args)


def _points(args: argparse.Namespace) -> int:
    from sonara.services.vault import recovery_reader as reader

    store, header, encryption, _material = _open(args)
    rows = reader.list_point_infos(store, encryption)
    if args.json:
        print(json.dumps({"repository_id": header.repository_id, "encrypted": header.encrypted,
                          "points": [info.summary() if info else {"id": str(pid), "error": error}
                                     for pid, info, error in rows]}, indent=2))  # fmt: skip
        return 0
    print(f"Repository {header.repository_id} ({'encrypted' if header.encrypted else 'not encrypted'}), "
          f"{len(rows)} recovery points:")  # fmt: skip
    for point_id, info, error in rows:
        if info is None:
            print(f"  {point_id}  unreadable: {error}")
            continue
        when = f"{info.created_at:%Y-%m-%d %H:%M} UTC" if info.created_at else "unknown time"
        extra = f", after {info.parent}" if info.parent else ""
        print(f"  {point_id}  {when}  {info.kind:<13} {info.status:<9} {', '.join(info.categories)}{extra}")
    return 0


# --- verify -------------------------------------------------------------------------------------------------------


def cmd_verify(args: argparse.Namespace) -> int:
    return _run(_verify, args)


def _verify(args: argparse.Namespace) -> int:
    import tempfile

    from sonara.services.vault import crypto, verification
    from sonara.services.vault import recovery_reader as reader
    from sonara.services.vault.repository import RepositoryError
    from sonara.services.vault.store import ObjectMissing

    store, _header, encryption, _material = _open(args)
    point = reader.read_point(store, _point_id(args.point), encryption)
    points = reader.chain(store, encryption, point)
    result: dict[str, Any] = {"point": point.summary(), "level": args.level, "chain": len(points), "checked": 0,
                              "failed": 0, "skipped": 0, "failures": []}  # fmt: skip
    if args.level != "manifest":
        outcome = verification.Outcome()
        budget = verification.OfflineBudget()
        level = OBJECT_LEVEL[args.level]
        encrypted = encryption.encrypted
        with tempfile.TemporaryDirectory(prefix="sonara-vault-verify-") as tmp:
            work = Path(tmp)
            for item in points:
                for what, ref in item.parts():
                    target = verification.Target(ref.object, what, ref.sha256, ref.size,
                                                 ref.stored_size if encrypted else (ref.stored_size or ref.size),
                                                 ref.stored_sha256 if encrypted else (ref.stored_sha256 or ref.sha256))  # fmt: skip
                    verification.check_object(store, target, level, encryption, outcome, budget)
            with reader.ChainState(work / "chain.sqlite") as state:
                try:
                    state.resolve(store, encryption, points, work)
                except (RepositoryError, crypto.CryptoError) as exc:
                    outcome.fail("files", f"the file list can't be read ({exc})")
                else:
                    for _key, entry in state.entries():
                        if not entry.restorable or entry.obj is None:
                            continue
                        target = verification.Target(entry.obj, entry.t, entry.sha256, entry.size,
                                                     entry.stored_size if encrypted else (entry.stored_size or entry.size),
                                                     entry.stored_sha256 if encrypted
                                                     else (entry.stored_sha256 or entry.sha256))  # fmt: skip
                        verification.check_object(store, target, level, encryption, outcome, budget)
            if args.level == "database" and point.database is not None:
                try:
                    archive = reader.download_part(
                        store, point.database, work / "database.tar.gz", encryption
                    )
                    check = reader.check_database_archive(archive, point.database)
                except (ObjectMissing, crypto.CryptoError):
                    check = {"ok": False, "failures": ["the database archive can't be read"]}
                outcome.checked += 1
                for failure in check["failures"][:20]:
                    outcome.fail("database", failure, damage=False)
                result["database"] = {
                    k: check.get(k) for k in ("ok", "tables", "rows", "revision", "checked_sha256")
                }
        result.update(checked=outcome.checked, failed=outcome.failed, skipped=outcome.skipped,
                      failures=outcome.failures)  # fmt: skip
    if args.json:
        print(json.dumps(result, indent=2, default=str))
    else:
        verdict = "passed" if not result["failed"] else "FAILED"
        print(f"Recovery point {point.id}: {verdict} at level {args.level} ({result['checked']} checked, "
              f"{result['failed']} failed, {result['skipped']} not checkable).")  # fmt: skip
        for failure in result["failures"][:50]:
            print(f"  {failure['part']}: {failure['problem']}")
    return 0 if not result["failed"] else 2


# --- restore ------------------------------------------------------------------------------------------------------


def cmd_restore(args: argparse.Namespace) -> int:
    return _run(_restore, args)


def _restore(args: argparse.Namespace) -> int:
    from sonara.services.vault import recovery_instance as instance

    store, header, encryption, material = _open(args)
    options = instance.Options(point_id=_point_id(args.point), maps=list(args.map), media=args.media,
                               keep_credentials=args.keep_credentials, yes=args.yes,
                               work_dir=Path(args.work_dir) if args.work_dir else None)  # fmt: skip
    try:
        instance.InstanceRestore(store, header, encryption, material, options).run()
    except instance.RestoreFailed as exc:
        print(str(exc), file=sys.stderr)
        print("Run the same command again to continue once it's fixed.", file=sys.stderr)
        return 1
    return 0
