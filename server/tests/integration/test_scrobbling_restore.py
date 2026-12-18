"""Scrobbling and Sonara Vault (Phase 43): after a restore nothing is sent that the first server sent already. The
queue isn't in a backup, and every account comes back unchecked and starting now (``backup.AFTER_RESTORE``)."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine, text, update
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from sonara.core.timeutil import utcnow
from sonara.models import ScrobbleAccount, Track, User
from sonara.services import backup
from tests.scrobble_helpers import (  # noqa: F401  (the fixtures, with a leading underscore, are used by name)
    Dispatched,
    FakeServices,
    _admin,
    _ana,
    _fake,
    _track,
    _user,
    play,
)
from tests.vault_helpers import temp_database

pytestmark = pytest.mark.integration


def test_a_restored_server_sends_nothing_of_before(
    ana: ScrobbleAccount, user: User, track: Track, db: Session, dispatched: Dispatched, tmp_path: Path,
    vault_dir: Path,
) -> None:  # fmt: skip
    play(db, user, track)  # it waits while the backup is made, and is sent a moment later
    db.execute(
        update(ScrobbleAccount).values(
            failures=3, retry_at=utcnow() + timedelta(hours=1), include_private=True
        )
    )
    db.commit()
    archive, manifest = backup.create(backup.Options(include_secret_key=False, include_artwork=False),
                                      path=tmp_path / "sonara-backup-x.tar.gz")  # fmt: skip
    assert "scrobble_queue" in manifest["excluded"] and "scrobble_queue" not in manifest["tables"]
    assert manifest["tables"]["scrobble_accounts"]["rows"] == 1
    with temp_database() as url:
        before = utcnow()
        backup.restore_database(archive, url=url)
        engine = create_engine(url, poolclass=NullPool)
        try:
            with engine.begin() as conn:
                waiting = conn.execute(text("SELECT count(*) FROM scrobble_queue")).scalar()
                row: dict[str, Any] = dict(
                    conn.execute(text("SELECT * FROM scrobble_accounts")).mappings().one()
                )
        finally:
            engine.dispose()
    assert waiting == 0
    assert (row["checked_at"], row["retry_at"], row["failures"]) == (None, None, 0)
    assert row["plays_from"] >= before - timedelta(seconds=5)  # the play of before isn't sent by anything
    # the rest is as it was: the sign-in (unreadable without the secret key) and the switches
    assert (row["external_user"], row["status"], row["include_private"]) == ("ana", "connected", True)
    assert bytes(row["credentials_encrypted"]) == ana.credentials_encrypted
