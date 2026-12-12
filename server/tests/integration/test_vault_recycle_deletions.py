"""Phase 40 (Sonara Vault), deletion records: deleting an account, listening history or Watch data, and purging from
the recycle bin are recorded, appended to the journal and mirrored to every destination; after a restore of an
older point they're applied again (from the table, the journal or a destination, whichever survived), so the account,
the history and purged things stay deleted. Demo guests and module accounts are never recorded. The privacy page says
which recovery points still hold deleted data and until when."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    ListeningEvent,
    Playlist,
    User,
    VaultDeletionRecord,
    VaultRecycleBin,
)
from sonara.services import playlists
from sonara.services.vault import deletions
from sonara.services.vault.store import open_store
from tests.helpers import ApiClient, complete_setup
from tests.integration import recycle_helpers
from tests.integration.recycle_helpers import API, BIN, as_user, person
from tests.vault_helpers import builtin_destination, make_point

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("journal")]
journal = recycle_helpers.journal


def _user(db: Session, name: str) -> User:
    db.expire_all()
    user = db.scalar(select(User).where(User.username == name))
    assert user is not None
    return user


def _records(db: Session, kind: str | None = None) -> list[VaultDeletionRecord]:
    db.expire_all()
    stmt = select(VaultDeletionRecord).order_by(VaultDeletionRecord.created_at)
    if kind:
        stmt = stmt.where(VaultDeletionRecord.kind == kind)
    return list(db.scalars(stmt))


def _journaled(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _event(db: Session, user_id: uuid.UUID, name: str, *, created: Any = None) -> None:
    db.add(ListeningEvent(user_id=user_id, client_event_id=name, started_at=utcnow() - timedelta(hours=1),
                          played_ms=60_000, title_snapshot=name, **({"created_at": created} if created else {})))  # fmt: skip
    db.commit()


@pytest.fixture
def people(app: Any, client: TestClient) -> dict[str, ApiClient]:
    admin = complete_setup(client)
    person(admin, "leaver", "user")
    person(admin, "stayer", "user")
    return {"admin": admin, "leaver": as_user(app, "leaver"), "stayer": as_user(app, "stayer")}


def test_deletions_are_recorded_journaled_and_mirrored(
    people: dict[str, ApiClient], db: Session, vault_dir: Path, journal: Path, dispatched: list[Any]
) -> None:
    destination = builtin_destination(db)
    admin, leaver, stayer = people["admin"], people["leaver"], people["stayer"]
    leaver_id, stayer_id = _user(db, "leaver").id, _user(db, "stayer").id
    mix = leaver.post(f"{API}/playlists", json={"name": "Leaving"}).json()
    assert leaver.delete(f"{API}/playlists/{mix['id']}").status_code == 204
    [bin_entry] = leaver.get(BIN).json()["items"]

    # the account: recorded, and the person's own bin entries go with it (deleting an account needs a recent
    # recovery point holding the database: protection's "required" for user.delete)
    make_point(db, destination, database=False, categories=["database"])
    assert admin.delete(f"{API}/users/{leaver_id}").status_code == 204
    [user_record] = _records(db, "user")
    assert (
        user_record.subject == {"user_id": str(leaver_id)} and user_record.actor_id == _user(db, "admin").id
    )
    db.expire_all()
    gone = db.get(VaultRecycleBin, uuid.UUID(bin_entry["id"]))
    assert gone is not None and gone.state == "purged" and gone.snapshot_id is None and not gone.restorable

    # listening history and Watch data, through the person's own privacy routes
    _event(db, stayer_id, "Before")
    assert stayer.delete(f"{API}/me/history").status_code == 204
    assert stayer.delete(f"{API}/me/watch-data", params={"scope": "all"}).status_code == 200
    [history] = _records(db, "listening_history")
    assert history.subject["user_id"] == str(stayer_id) and history.subject["since"] is None
    assert history.subject["before"]
    [watch] = _records(db, "watch_data")
    assert watch.subject["scope"] == "all"

    # every record is in the journal, in order, and the mirror task was asked for after each commit
    assert [d["id"] for d in _journaled(journal)] == [str(r.id) for r in _records(db)]
    assert sum(1 for name, _ in dispatched if name == deletions.MIRROR_TASK) == 3
    for document in _journaled(journal):
        assert set(document) == {"id", "kind", "subject", "actor_id", "reason", "created_at"}

    # mirrored to the destination (the task's work), once; mirrored_at set
    assert deletions.mirror_pending()["written"] == 3
    db.expire_all()
    store = open_store(db, destination)
    names = {item.name for item in store.list("deletions/")}
    assert names == {f"deletions/{r.id}.json" for r in _records(db)}
    assert all(r.mirrored_at is not None for r in _records(db))
    assert deletions.mirror_pending()["records"] == 0
    stored = json.loads(store.get_bytes(f"deletions/{user_record.id}.json"))
    assert stored["format"] == "sonara-vault-deletion" and stored["kind"] == "user"

    # the deletion records page (vault.manage); subjects hold ids only
    page = admin.get(f"{API}/vault/deletion-records").json()["items"]
    assert [p["kind"] for p in page] == ["watch_data", "listening_history", "user"]
    assert admin.get(f"{API}/vault/deletion-records", params={"kind": "user"}).json()["items"][0][
        "id"
    ] == str(user_record.id)
    assert stayer.get(f"{API}/vault/deletion-records").status_code == 403

    # the daily maintenance step: a repository emptied by hand gets every record again, the journal is completed
    for name in names:
        store.delete(name)
    journal.write_text("", encoding="utf-8")
    done = deletions._maintain(db)
    db.commit()
    assert done["written"] == 3 and done["journal_added"] == 3
    assert {item.name for item in store.list("deletions/")} == names
    assert len(_journaled(journal)) == 3


def test_demo_guests_and_module_accounts_are_never_recorded(
    db: Session, client: TestClient, journal: Path
) -> None:
    complete_setup(client)
    for kind in ("demo", "module"):
        account = User(
            username=f"{kind}-gone", display_name=kind, kind=kind, is_active=True, password_hash="!"
        )
        db.add(account)
        db.flush()
        assert deletions.user_deleted(db, account, actor_id=None) is None
        assert deletions.history_deleted(db, account, since=None, actor_id=None) is None
        assert deletions.watch_data_deleted(db, account, scope="all", actor_id=None) is None
    db.commit()
    assert _records(db) == [] and _journaled(journal) == []


def test_reapply_after_restoring_an_older_point_keeps_deleted_things_deleted(
    people: dict[str, ApiClient], db: Session, vault_dir: Path, journal: Path
) -> None:
    """A restore of an older point brings back the account, the history and the purged playlist, and loses the
    records (the table is the point's). ``reapply`` finds them in the journal and on the destination."""
    builtin_destination(db)
    point_at = utcnow()
    leaver, stayer = _user(db, "leaver"), _user(db, "stayer")
    _event(db, stayer.id, "Old play")
    stayer_list = playlists.create_playlist(db, stayer, name="Gone for good")
    db.commit()
    list_id = stayer_list.id

    # what happened after the point: the account deleted, the history deleted, the playlist purged from the bin
    deletions.user_deleted(db, leaver, actor_id=_user(db, "admin").id)
    deletions.history_deleted(db, stayer, since=None, actor_id=stayer.id)
    db.commit()
    playlists.delete_playlist(db, db.get(Playlist, list_id), actor=stayer)  # type: ignore[arg-type]
    db.commit()
    [bin_entry] = list(db.scalars(select(VaultRecycleBin)))
    stayer_api = people["stayer"]
    assert stayer_api.post(f"{BIN}/{bin_entry.id}/purge", json={"confirm": 1}).status_code == 200
    assert {r.kind for r in _records(db)} == {"user", "listening_history", "entity_purge"}
    deletions.mirror(db)
    db.commit()

    # the restore: the rows are back as they were at the point, the records aren't
    db.add(Playlist(id=list_id, owner_id=stayer.id, name="Gone for good", position="a0"))
    db.execute(update(VaultRecycleBin).values(state="trashed", purged_at=None, restorable=True))
    db.execute(delete(VaultDeletionRecord))
    db.commit()
    _event(db, stayer.id, "Played after the deletion", created=utcnow() + timedelta(minutes=5))
    assert db.get(User, leaver.id) is not None

    result = deletions.reapply(db, since=point_at)
    db.commit()
    assert result["records"] == 3 and result["reinserted"] == 3 and result["skipped"] == []
    assert set(result["applied"]) == {"user", "listening_history", "entity_purge"}
    db.expire_all()
    assert db.get(User, leaver.id) is None
    titles = set(db.scalars(select(ListeningEvent.title_snapshot).where(ListeningEvent.user_id == stayer.id)))
    assert titles == {"Played after the deletion"}  # played after the deletion: kept
    assert db.get(Playlist, list_id) is None
    assert db.get(VaultRecycleBin, bin_entry.id).state == "purged"  # type: ignore[union-attr]
    assert len(_records(db)) == 3  # back in the table, so the next restore knows them too
    hidden = deletions.hidden_subjects(db)
    assert hidden["user"] == {str(leaver.id)} and hidden["playlist"] == {str(list_id)}
    assert hidden["listening_history"] == {str(stayer.id)}
    # idempotent
    again = deletions.reapply(db, since=point_at)
    assert again["applied"] == {} and again["reinserted"] == 0

    # the journal gone too: the destination still has them
    journal.unlink()
    db.execute(delete(VaultDeletionRecord))
    db.commit()
    from_destination = deletions.reapply(db, since=point_at)
    db.commit()
    assert from_destination["reinserted"] == 3 and len(_records(db)) == 3

    # the last active administrator is never deleted by a re-applied record
    admin_user = _user(db, "admin")
    deletions.user_deleted(db, admin_user, actor_id=admin_user.id)
    db.commit()
    skipped = deletions.reapply(db, since=point_at)
    db.commit()
    assert skipped["skipped"] and skipped["skipped"][0]["reason"] == "last_administrator"
    assert _user(db, "admin") is not None


def test_the_privacy_page_says_which_backups_still_hold_deleted_data(
    people: dict[str, ApiClient], db: Session, vault_dir: Path
) -> None:
    admin, stayer = people["admin"], people["stayer"]
    page = stayer.get(f"{API}/vault/privacy").json()
    assert page["points"]["count"] == 0 and page["deletions"] == []
    assert "No recovery point" in page["history_deletion"] and page["reapplied"] is True

    destination = builtin_destination(db)
    point = make_point(db, destination, database=False, categories=["database"])
    db.execute(update(type(point)).where(type(point).id == point.id)
               .values(created_at=utcnow() - timedelta(days=1), expires_at=utcnow() + timedelta(days=29)))  # fmt: skip
    db.commit()
    assert stayer.delete(f"{API}/me/history").status_code == 204
    page = stayer.get(f"{API}/vault/privacy").json()
    [deleted] = page["deletions"]
    assert deleted["kind"] == "listening_history" and deleted["points"]["count"] == 1
    assert "1 recovery point made before the deletion still holds a copy" in deleted["text"]
    assert "Retention removes it by" in deleted["text"]
    assert "right away" in page["account_deletion"]
    assert str(Path(vault_dir)) not in json.dumps(page)

    # someone else's page: Vault managers only
    stayer_id = _user(db, "stayer").id
    assert admin.get(f"{API}/vault/privacy", params={"user_id": str(stayer_id)}).json()["user_id"] == str(
        stayer_id
    )
    leaver_id = _user(db, "leaver").id
    assert stayer.get(f"{API}/vault/privacy", params={"user_id": str(leaver_id)}).status_code == 404
    assert db.scalar(select(func.count()).select_from(VaultDeletionRecord)) == 1


def test_records_rolled_back_with_their_savepoint_never_reach_the_journal(
    client: TestClient, db: Session, journal: Path
) -> None:
    complete_setup(client)
    admin_id = _user(db, "admin").id
    subject = {"entity_type": "playlist", "entity_id": str(uuid.uuid4())}

    def failing_purge() -> None:
        with db.begin_nested():
            deletions.record(db, kind="entity_purge", subject=subject, actor_id=admin_id)
            raise RuntimeError("the purge failed")

    with pytest.raises(RuntimeError, match="the purge failed"):
        failing_purge()
    kept = deletions.record(db, kind="entity_purge", subject={**subject, "entity_id": str(uuid.uuid4())},
                            actor_id=admin_id)  # fmt: skip
    db.commit()
    assert [d["id"] for d in _journaled(journal)] == [str(kept.id)]
    assert [r.id for r in _records(db)] == [kept.id]
    # subjects never hold absolute paths (they go to destinations and the journal)
    for path in ("/srv/music/a.flac", "C:\\Music\\a.flac", "\\\\nas\\music\\a.flac"):
        with pytest.raises(ValueError, match="absolute path"):
            deletions.record(db, kind="file_purge", subject={"relative_path": path}, actor_id=None)
    db.rollback()
    with pytest.raises(ValueError, match="unknown deletion record kind"):
        deletions.record(db, kind="nothing", subject={}, actor_id=None)
