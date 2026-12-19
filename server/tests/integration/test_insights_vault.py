"""Phase 43: Insights and the Vault. Dashboards and reports in the recycle bin and from a recovery point: who gets a report that
comes back, that it waits for its owner, what was deleted for good; and a restored server, where nobody sees somebody else's
statistics until that person shows them again. Restores from a point skip without CREATEDB."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, delete, func, select, text, update
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from sonara.core.errors import Conflict, NotFound
from sonara.core.timeutil import utcnow
from sonara.models import (
    InsightsDashboard,
    InsightsLink,
    InsightsProfile,
    InsightsReport,
    InsightsReportRecipient,
    InsightsReportRun,
    InsightsShare,
    Role,
    ScheduledTask,
    TimeMachineShare,
    User,
    VaultRecycleBin,
    VaultSnapshot,
    VaultStagingDatabase,
)
from sonara.services import backup, now_playing
from sonara.services.insights import dashboards, links, privacy, report_schedule, reports
from sonara.services.insights import vault as insights_vault
from sonara.services.insights.query import Context, context
from sonara.services.permissions import ADMIN_ROLE
from sonara.services.vault import (
    deletions,
    engine_catalog,
    recovery_instance,
    restore_index,
    restore_staging,
)
from tests import insights_helpers as h
from tests.helpers import ApiClient, complete_setup, login
from tests.insights_sharing_helpers import NOW, allow, world
from tests.integration import recycle_helpers
from tests.integration.test_blend_vault_restore import _restore
from tests.integration.test_insights_links import a_card, gone, make
from tests.integration.test_vault_restore_explorer import catalog_point
from tests.vault_helpers import builtin_destination, make_point, run_jobs_inline, temp_database

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("journal", "vault_dir")]
journal = recycle_helpers.journal

API = "/api/v1"
BIN = f"{API}/vault/recycle-bin"
MONTHLY = {"mode": "monthly", "time": "06:00", "day_of_month": 1}
TOTAL = {"id": "a", "type": "stat", "query": {"dataset": "history_days", "metrics": ["plays"]}}
BOARD = {"sections": [{"title": "Plays", "widgets": [TOTAL, {**TOTAL, "id": "b"}]}]}


def ctx(db: Session, user: User) -> Context:
    return context(db, user, now=NOW)


def board(db: Session, user: User, name: str = "Mine", **more: Any) -> InsightsDashboard:
    row = dashboards.create(ctx(db, user), name=name, config=BOARD, **more)
    db.commit()
    return row


def report(db: Session, user: User, *others: User, name: str = "Monthly", **more: Any) -> InsightsReport:
    row = reports.create(
        ctx(db, user), name=name, config={"widgets": [TOTAL]}, **{"schedule": MONTHLY, **more}
    )
    for other in others:
        reports.add_recipient(ctx(db, user), row.id, other.id)
    db.commit()
    return row


def finished(db: Session, row: InsightsReport, *, keep: bool = False) -> InsightsReportRun:
    run = InsightsReportRun(report_id=row.id, user_id=row.user_id, title=row.name, status="ready", data={},
                            calculation_version=1, keep=keep, finished_at=utcnow())  # fmt: skip
    db.add(run)
    db.commit()
    return run


def entry_of(db: Session, entity_id: uuid.UUID) -> VaultRecycleBin:
    return db.scalars(select(VaultRecycleBin).where(VaultRecycleBin.entity_id == str(entity_id),
                                                    VaultRecycleBin.state == "trashed")).one()  # fmt: skip


def recipients(db: Session, report_id: uuid.UUID) -> dict[uuid.UUID, str]:
    rows = db.execute(select(InsightsReportRecipient.user_id, InsightsReportRecipient.status)
                      .where(InsightsReportRecipient.report_id == report_id))  # fmt: skip
    return {row[0]: row[1] for row in rows}


def runs_at(db: Session, report_id: uuid.UUID) -> Any:
    return db.scalar(select(ScheduledTask.next_run_at).where(
        ScheduledTask.task_name == report_schedule.TASK, ScheduledTask.entity_id == report_id, ScheduledTask.enabled))  # fmt: skip


@pytest.fixture
def people(db: Session) -> dict[str, User]:
    return {name: h.make_user(db, name) for name in ("ana", "ben", "cleo", "dan")}


@pytest.fixture
def ana(people: dict[str, User]) -> User:
    return people["ana"]


@pytest.fixture
def staging(db_clean: None, vault_dir: Path) -> Any:
    from sonara.db.session import session_scope

    if not restore_staging.can_create():
        pytest.skip("the test database role can't create databases")
    yield
    with session_scope() as db:
        for stage in db.scalars(select(VaultStagingDatabase).where(VaultStagingDatabase.state != "dropped")):
            restore_staging._drop_database(stage.database_name)
            stage.state = "dropped"


def api_of(app: Any, name: str) -> ApiClient:
    return login(TestClient(app), name, h.PASSWORD)


# --- the recycle bin ------------------------------------------------------------------------------------------------------


def test_a_deleted_dashboard_comes_back_from_the_bin(db: Session, app: Any, client: Any) -> None:
    complete_setup(client)
    ana, _ = h.make_user(db, "ana"), h.make_user(db, "ben")
    row = board(db, ana, "Spring", description="Three months", icon="chart")
    dashboards.set_default(ctx(db, ana), row.id, True)
    db.commit()
    entity_id, config = row.id, dict(row.config)
    mine, other = api_of(app, "ana"), api_of(app, "ben")

    assert mine.delete(f"{API}/insights/dashboards/{entity_id}").status_code == 204
    [seen] = mine.get(BIN).json()["items"]
    assert (seen["entity_type"], seen["label"]) == ("insights_dashboard", "Spring")
    assert mine.get(f"{BIN}/{seen['id']}").json()["relationships"]["widgets"] == 2
    assert other.get(BIN).json()["items"] == []
    assert other.post(f"{BIN}/{seen['id']}/restore", json={}).status_code == 404
    db.expire_all()
    assert db.get(InsightsDashboard, entity_id) is None

    second = board(db, ana, "Summer")  # the default one by now
    dashboards.set_default(ctx(db, ana), second.id, True)
    db.commit()
    assert mine.post(f"{BIN}/{seen['id']}/restore", json={}).status_code == 200
    db.expire_all()
    back = db.get_one(InsightsDashboard, entity_id)
    assert (back.name, back.description, back.icon, back.config) == (
        "Spring",
        "Three months",
        "chart",
        config,
    )
    assert not back.is_default and db.get_one(InsightsDashboard, second.id).is_default
    assert mine.get(f"{API}/insights/dashboards/{entity_id}").status_code == 200


def test_a_report_comes_back_paused_to_who_is_still_here(db: Session, people: dict[str, User]) -> None:
    from sonara.services.vault import recycle

    ana, ben, cleo, dan = people.values()
    row = report(db, ana, ben, cleo, dan)
    reports.answer_invitation(db, cleo, row.id, accept=False)
    kept, other = finished(db, row, keep=True).id, finished(db, row).id
    report_id, ids = row.id, [ben.id, cleo.id, dan.id]
    assert runs_at(db, report_id) is not None
    reports.delete(ctx(db, ana), report_id)
    db.commit()
    entry = entry_of(db, report_id)
    assert entry.relationships["recipients"] == 2 and entry.relationships["scheduled"]
    assert runs_at(db, report_id) is None
    db.execute(
        delete(User).where(User.id == dan.id)
    )  # an account that goes meanwhile doesn't keep it from coming back
    db.commit()

    recycle.restore(db, entry.id, actor=ana)
    db.commit()
    db.expire_all()
    back = reports.get(db, ana, report_id)
    assert recipients(db, report_id) == {ids[0]: "active", ids[1]: "declined"}
    assert not back.enabled and back.schedule == MONTHLY and runs_at(db, report_id) is None
    shown = reports.summary(db, back)
    assert shown["last_error"]["code"] == "restored" and shown["last_error"]["advice"].startswith("Look over")
    # a run that was kept is this report's again; the others are gone for good, they hold numbers
    assert db.get_one(InsightsReportRun, kept).report_id == report_id
    assert db.get(InsightsReportRun, other) is None

    on = reports.update_report(ctx(db, ana), report_id, version=back.version, enabled=True)
    db.commit()
    assert on.enabled and on.last_error is None and runs_at(db, report_id) is not None


def test_one_without_a_schedule_has_nothing_to_wait_for(db: Session, ana: User) -> None:
    from sonara.services.vault import recycle

    row = report(db, ana, schedule=None)
    reports.delete(ctx(db, ana), row.id)
    db.commit()
    recycle.restore(db, entry_of(db, row.id).id, actor=ana)
    db.commit()
    back = reports.get(db, ana, row.id)
    assert back.enabled and back.last_error is None


def test_no_more_come_back_than_the_server_allows(db: Session, ana: User) -> None:
    from sonara.services.vault import recycle

    h.set_settings(db, max_dashboards=1)
    first = board(db, ana)
    dashboards.delete(ctx(db, ana), first.id)
    db.commit()
    second = board(db, ana, "Another")
    with pytest.raises(Conflict, match="You can keep 1 dashboards"):
        recycle.restore(db, entry_of(db, first.id).id, actor=ana)
    db.rollback()
    db.execute(delete(InsightsDashboard).where(InsightsDashboard.id == second.id))
    recycle.restore(db, entry_of(db, first.id).id, actor=ana)
    db.commit()
    assert dashboards.get(db, ana, first.id).name == "Mine"


def test_the_vault_deletes_with_the_rules_of_insights(
    db: Session, ana: User, people: dict[str, User]
) -> None:
    """The Vault's own "move to the recycle bin" goes through Insights: no one else's, and the schedule goes along."""
    from sonara.services.vault import recycle

    row = report(db, ana)
    with pytest.raises(NotFound):
        recycle.trash(db, entity_type="insights_report", entity_ids=[str(row.id)], actor=people["ben"])
    db.rollback()
    recycle.trash(db, entity_type="insights_report", entity_ids=[str(row.id)], actor=ana)
    db.commit()
    assert runs_at(db, row.id) is None and entry_of(db, row.id).owner_id == ana.id


@pytest.mark.parametrize("ticked", [True, False])
def test_deleting_all_analytics_empties_the_bin_too(
    db: Session, people: dict[str, User], ticked: bool
) -> None:
    ana, ben = people["ana"], people["ben"]
    for user in (ana, ben):
        dashboards.delete(ctx(db, user), board(db, user).id)
        reports.delete(ctx(db, user), report(db, user).id)
    db.commit()
    privacy.delete_analytics(db, ana, dashboards=ticked)
    db.commit()
    left = dict(db.execute(select(VaultRecycleBin.owner_id, func.count()).where(VaultRecycleBin.snapshot_id.is_not(None))
                           .group_by(VaultRecycleBin.owner_id)).all())  # fmt: skip
    assert left == ({ben.id: 2} if ticked else {ana.id: 2, ben.id: 2})
    assert db.scalar(select(func.count()).select_from(VaultSnapshot)) == (2 if ticked else 4)


# --- one from a recovery point ----------------------------------------------------------------------------------------------


def test_the_explorer_lists_them_to_their_owner(
    db: Session, app: Any, client: Any, dispatched: list[Any], tmp_path: Path
) -> None:
    complete_setup(client)
    ana, _ = h.make_user(db, "ana"), h.make_user(db, "ben")
    old, weekly = board(db, ana, "Old"), report(db, ana, name="Weekly")
    listing = tmp_path / "catalog.jsonl"

    def point() -> Any:
        counts = engine_catalog.write_catalog(db, listing)["counts"]
        assert (counts["insights_dashboard"], counts["insights_report"]) == (1, 1)
        records = [json.loads(line) for line in listing.read_text(encoding="utf-8").splitlines()]
        made = catalog_point(db, builtin_destination(db), records)
        return f"{API}/vault/recovery-points/{made.id}/contents"

    url = point()
    mine, other = api_of(app, "ana"), api_of(app, "ben")
    assert mine.get(url).json()["state"] == "preparing"
    run_jobs_inline(dispatched)

    def names(api: ApiClient, kind: str) -> list[str]:
        return [i["name"] for i in api.get(url, params={"kind": kind}).json()["items"]]

    assert names(mine, "dashboards") == ["Old"] and names(mine, "reports") == ["Weekly"]
    assert names(other, "dashboards") == names(other, "reports") == []
    assert other.get(f"{url}/dashboards/{old.id}").status_code == 404
    shown = mine.get(f"{url}/reports/{weekly.id}").json()
    assert "history_days" not in json.dumps(shown)  # what it asks isn't in the catalog
    assert restore_index.ENTITY_TYPES["dashboards"] == "insights_dashboard"

    privacy.delete_analytics(db, ana, dashboards=True)  # for good: no longer offered
    db.commit()
    assert names(mine, "dashboards") == names(mine, "reports") == []
    assert mine.get(f"{url}/dashboards/{old.id}").status_code == 404


@pytest.mark.usefixtures("staging")
def test_a_report_from_a_point_goes_to_nobody_by_itself(
    db: Session, app: Any, people: dict[str, User], dispatched: list[Any]
) -> None:
    ana, ben, cleo, _ = people.values()
    row = report(db, ana, ben, cleo)
    reports.answer_invitation(db, cleo, row.id, accept=False)
    db.commit()
    report_id = row.id
    point = make_point(db, builtin_destination(db))
    reports.remove_recipient(ctx(db, ana), report_id, ben.id)  # he may not read it any more…
    reports.delete(ctx(db, ana), report_id)  # …and nothing says so once it's gone
    db.commit()
    refused = _restore(api_of(app, "ben"), dispatched, point.id, "insights_report", report_id, "missing_only")
    assert refused["item"]["status"] == "forbidden" and "Monthly" not in json.dumps(refused)
    done = _restore(api_of(app, "ana"), dispatched, point.id, "insights_report", report_id, "missing_only")
    assert (done["item"]["status"], done["outcome"]["outcome"]) == ("missing", "restored")
    db.expire_all()
    back = reports.get(db, ana, report_id)
    assert recipients(db, report_id) == {cleo.id: "declined"}  # what she said still counts
    assert (
        not back.enabled and (back.last_error or {})["code"] == "restored" and runs_at(db, report_id) is None
    )


@pytest.mark.usefixtures("staging")
def test_one_that_is_there_gets_its_content_back(
    db: Session, app: Any, people: dict[str, User], dispatched: list[Any]
) -> None:
    ana, ben, cleo, _ = people.values()
    row = report(db, ana, ben)
    report_id = row.id
    point = make_point(db, builtin_destination(db))
    reports.remove_recipient(ctx(db, ana), report_id, ben.id)
    reports.add_recipient(ctx(db, ana), report_id, cleo.id)
    weekly = {"mode": "weekly", "time": "07:00", "days": ["mon"]}
    reports.update_report(ctx(db, ana), report_id, version=1, name="Weekly", schedule=weekly)
    finished(db, row)
    db.commit()
    due = runs_at(db, report_id)
    api = api_of(app, "ana")

    kept = _restore(api, dispatched, point.id, "insights_report", report_id, "merge")
    assert kept["outcome"]["outcome"] == "kept_current"
    done = _restore(api, dispatched, point.id, "insights_report", report_id, "use_backup")
    assert done["outcome"]["outcome"] == "replaced"
    db.expire_all()
    back = reports.get(db, ana, report_id)
    assert (back.name, back.schedule, back.version) == ("Monthly", MONTHLY, 3)
    assert recipients(db, report_id) == {cleo.id: "active"}  # who gets it is as it is now
    assert not back.enabled and runs_at(db, report_id) is None
    assert db.scalar(select(func.count()).select_from(InsightsReportRun)) == 1

    assert api.post(f"{API}/vault/restores/{done['id']}/undo").status_code == 202
    run_jobs_inline(dispatched)
    db.expire_all()
    back = reports.get(db, ana, report_id)
    assert (back.name, back.schedule["mode"], back.enabled, back.last_error) == (  # type: ignore[index]
        "Weekly",
        "weekly",
        True,
        None,
    )
    assert runs_at(db, report_id) == due and recipients(db, report_id) == {cleo.id: "active"}


@pytest.mark.usefixtures("staging")
def test_a_copy_and_what_was_deleted_for_good(
    db: Session, app: Any, ana: User, dispatched: list[Any]
) -> None:
    row = board(db, ana)
    dashboards.set_default(ctx(db, ana), row.id, True)
    db.commit()
    first = row.id
    point = make_point(db, builtin_destination(db))
    api = api_of(app, "ana")
    done = _restore(api, dispatched, point.id, "insights_dashboard", first, "copy")
    assert done["outcome"]["outcome"] == "copied"
    db.expire_all()
    copy = dashboards.get(db, ana, uuid.UUID(done["outcome"]["live_id"]))
    assert copy.id != first and not copy.is_default and copy.config == dashboards.get(db, ana, first).config

    privacy.delete_analytics(db, ana, dashboards=True)
    db.commit()
    later = board(db, ana, "Later")
    done = _restore(api, dispatched, point.id, "insights_dashboard", first, "missing_only")
    assert done["item"]["status"] == "not_in_point" and "deleted" in done["item"]["reason"]
    db.expire_all()
    assert [r.id for r in db.scalars(select(InsightsDashboard))] == [later.id]


# --- a restored server -------------------------------------------------------------------------------------------------------


def a_share(db: Session, user: User, reader: User) -> InsightsShare:
    from sonara.models import InsightsShareRecipient

    row = InsightsShare(user_id=user.id, kind="card", title="March", data={"plays": 12})
    db.add(row)
    db.flush()
    db.add(InsightsShareRecipient(share_id=row.id, user_id=reader.id))
    db.commit()
    return row


def test_a_link_that_was_taken_back_stays_taken_back(db: Session) -> None:
    """The restored row is the old one: without ``revoke_all`` its address would open again. Also when other keys are kept."""
    ana = world(db).ana
    allow(db)
    row, token = make(db, ana)
    other, _ = make(db, ana, a_card("top_artists"))
    before = (row.revoked_at, row.snapshot)
    assert not gone(db, token)
    links.revoke(db, ana, row.id)
    db.commit()
    assert gone(db, token)
    db.execute(
        update(InsightsLink).where(InsightsLink.id == row.id).values(revoked_at=before[0], snapshot=before[1])
    )
    db.commit()
    db.expire_all()
    assert not gone(db, token)  # the old state: it works again

    counts = recovery_instance._revoke(db, keep=True)
    db.commit()
    assert counts["insights_links"] == 2 and gone(db, token)
    db.expire_all()
    assert all(r.revoked_at is not None and r.snapshot is None for r in (db.get_one(InsightsLink, i) for i in (row.id, other.id)))  # fmt: skip
    assert recovery_instance._revoke(db, keep=False)["insights_links"] == 0


def test_every_way_to_restore_closes_what_others_saw(db: Session, tmp_path: Path) -> None:
    w = world(db)
    ana, ben = w.ana, w.twin
    allow(db)
    link, _ = make(db, ana)
    taken, _ = make(db, ana)
    links.revoke(db, ana, taken.id)
    share = a_share(db, ana, ben)
    db.add(InsightsProfile(user_id=ana.id, visibility="public", config={"sections": ["top_artists"]}))
    db.add(TimeMachineShare(user_id=ana.id, subject_kind="memory", recipient_user_id=ben.id, title="An evening",
                            redactions={}, snapshot={"plays": 3}))  # fmt: skip
    handle = now_playing.profile(db, ana.id)
    handle.handle, handle.statistics, handle.history, handle.now_playing = "ana", True, True, True
    db.add(InsightsReportRun(user_id=ana.id, title="Month", status="ready", calculation_version=1,
                             data={"answers": [{"id": "w"}], "others": {"answers": [{"id": "w"}], "listening": True}}))  # fmt: skip
    db.commit()
    db.refresh(taken)
    at = taken.revoked_at
    archive, _ = backup.create(backup.Options(include_secret_key=False, include_artwork=False),
                               path=tmp_path / "sonara-backup-x.tar.gz")  # fmt: skip
    with temp_database() as url:
        backup.restore_database(archive, url=url)
        engine = create_engine(url, poolclass=NullPool)
        try:
            with engine.begin() as conn:
                found = {
                    r.id: r for r in conn.execute(text("SELECT id, revoked_at, snapshot FROM insights_links"))
                }
                shares = conn.execute(text("SELECT id, revoked_at, data FROM insights_shares")).all()
                older = conn.execute(text("SELECT revoked_at, snapshot FROM timemachine_shares")).one()
                page = conn.execute(text("SELECT visibility, config FROM insights_profiles")).one()
                run = conn.scalar(text("SELECT data FROM insights_report_runs"))
                old = conn.execute(text("SELECT handle, statistics, history, now_playing FROM public_profiles "
                                        "WHERE handle = 'ana'")).one()  # fmt: skip
        finally:
            engine.dispose()
    assert found[link.id].revoked_at is not None and found[link.id].snapshot is None
    assert found[taken.id].revoked_at == at
    assert [(s.id, s.revoked_at is not None, s.data) for s in shares] == [(share.id, True, {})]
    assert older.revoked_at is not None and older.snapshot == {}  # Time Machine's shares too
    # what they chose to show is kept: nobody sees it until they turn it on
    assert tuple(page) == ("private", {"sections": ["top_artists"]})
    assert tuple(old) == ("ana", False, False, True)  # what plays now isn't about what was
    # its owner keeps the run; who was taken off the report's list since can't open it
    assert run == {"answers": [{"id": "w"}]}


def test_reports_wait_after_a_restore(db: Session, people: dict[str, User]) -> None:
    ana, ben, cleo, dan = people.values()
    own, shared = report(db, ana), report(db, ana, ben)
    declined = report(db, ana, cleo)
    reports.answer_invitation(db, cleo, declined.id, accept=False)
    by_hand, off = report(db, ana, ben, schedule=None), report(db, ana, ben, enabled=False)
    left = report(db, dan)
    dan.is_active = False
    role = db.scalars(select(Role).where(Role.code == ADMIN_ROLE)).one()
    cleo.roles.append(role)
    db.commit()
    server = {"id": "s", "type": "stat", "query": {"dataset": "storage", "metrics": ["bytes"]}}
    administrative = reports.create(
        ctx(db, cleo), name="Storage", config={"widgets": [server]}, schedule=MONTHLY
    )
    cleo.roles.remove(role)
    db.commit()
    ids = {name: row.id for name, row in (("own", own), ("shared", shared), ("declined", declined), ("by_hand", by_hand),
                                          ("off", off), ("left", left), ("administrative", administrative))}  # fmt: skip

    assert insights_vault.after_recovery(db) == {"reports_paused": 3}
    db.commit()
    db.expire_all()
    state = {name: db.get_one(InsightsReport, i) for name, i in ids.items()}
    assert {name for name, row in state.items() if (row.last_error or {}).get("code") == "restored"} == {
        "shared",  # who was taken off its list since isn't known
        "left",  # an account that is off
        "administrative",  # a permission that is gone
    }
    assert {name for name, row in state.items() if row.enabled} == {"own", "declined", "by_hand"}
    assert {name for name in ids if runs_at(db, ids[name]) is not None} == {"own", "declined"}
    assert insights_vault.after_recovery(db) == {}


def test_applied_again_the_bin_of_a_backup_is_emptied(db: Session, ana: User) -> None:
    """A backup from before "delete all my analytics" brings back dashboards, and those that were in the bin then."""
    since = utcnow() - timedelta(minutes=1)
    row = board(db, ana)
    dashboards.delete(ctx(db, ana), board(db, ana, "In the bin").id)
    db.commit()
    copy = {c.name: getattr(row, c.name) for c in InsightsDashboard.__table__.columns}
    entry = db.scalars(select(VaultRecycleBin)).one()
    snapshot = db.get_one(VaultSnapshot, entry.snapshot_id)
    saved = {c.name: getattr(snapshot, c.name) for c in VaultSnapshot.__table__.columns}
    privacy.delete_analytics(db, ana, dashboards=True)
    db.commit()
    db.add(InsightsDashboard(**copy))
    db.add(VaultSnapshot(**saved))
    db.flush()
    db.execute(
        update(VaultRecycleBin).values(
            state="trashed", purged_at=None, restorable=True, snapshot_id=saved["id"]
        )
    )
    later = board(db, ana, "Later")
    deletions.reapply(db, since=since)
    db.commit()
    db.expire_all()
    assert [r.id for r in db.scalars(select(InsightsDashboard))] == [later.id]
    assert db.scalars(select(VaultRecycleBin.state)).all() == ["purged"]
    assert db.scalar(select(func.count()).select_from(VaultSnapshot)) == 0
