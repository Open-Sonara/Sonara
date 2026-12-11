"""Phase 39 B1 (Subsonic apps): people and scans on ``/rest`` — getUser (oneself, or anyone with ``users.manage``),
getUsers (``users.manage``), getScanStatus and startScan (``library.scan``: an incremental scan of every enabled
library folder, reusing active ones, audited like the website's scan button), in JSON and XML."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.models import AuditLog, LibraryRoot, LibraryScan, Permission, Role, User
from sonara.services.library import scanner
from tests.integration.subsonic_helpers import Library, Subsonic, find, find_all, make_account

pytestmark = pytest.mark.integration


def user_doc(**changes: Any) -> dict[str, Any]:
    """What a standard user ("user" role) looks like, with ``changes``."""
    return {"username": "fan", "email": "fan@example.com", "scrobblingEnabled": True, "maxBitRate": 0,
            "adminRole": False, "settingsRole": True, "downloadRole": True, "uploadRole": False,
            "playlistRole": True, "coverArtRole": False, "commentRole": False, "podcastRole": False,
            "streamRole": True, "jukeboxRole": False, "shareRole": False, "videoConversionRole": False,
            "folder": [1, 2], **changes}  # fmt: skip


def test_get_user_and_get_users(client: TestClient, subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    assert (lib.roots["Main"].folder_number, lib.roots["Kids"].folder_number) == (1, 2)
    fan_account = make_account(db, "fan")
    db.execute(update(User).where(User.id == fan_account.user_id).values(email="fan@example.com"))
    db.commit()
    boss_account = make_account(db, "boss", roles=("admin",))
    make_account(db, "mainonly", restrictions_={"library_root_ids": [str(lib.roots["Main"].id)]})
    fan, boss = Subsonic(client, fan_account), Subsonic(client, boss_account)

    doc, root = fan.both("getUser", {"username": "fan"})
    assert doc["user"] == user_doc()
    xml_user = find(root, "user")
    assert xml_user is not None and [f.text for f in find_all(xml_user, "folder")] == ["1", "2"]
    assert fan.ok("getUser", {"username": "FAN"})["user"] == user_doc()  # any case
    assert fan.error("getUser", {"username": "boss"}) == (50, "You can only see your own account.")
    assert fan.error("getUser", {"username": "nobody"})[0] == 50  # doesn't tell who exists
    assert fan.ok("getUser")["user"] == user_doc()  # without username: the person signed in

    doc, _ = boss.both("getUser", {"username": "fan"})
    assert doc["user"] == user_doc()
    assert boss.ok("getUser", {"username": "mainonly"})["user"]["folder"] == [1]
    me = boss.ok("getUser", {"username": "boss"})["user"]
    assert me["adminRole"] is True and me["uploadRole"] is True and me["coverArtRole"] is True
    assert "email" not in me  # none set: left out
    assert boss.error("getUser", {"username": "nobody"}) == (70, "User not found.")

    assert fan.error("getUsers")[0] == 50
    doc, root = boss.both("getUsers")
    assert [u["username"] for u in doc["users"]["user"]] == ["admin", "boss", "fan", "mainonly"]
    assert doc["users"]["user"][2] == user_doc()
    assert len(find_all(find(root, "users"), "user")) == 4  # type: ignore[arg-type]

    # what the roles follow: the downloads setting, listening history
    current = lib.admin.get("/api/v1/settings/audio").json()
    r = lib.admin.put("/api/v1/settings/audio", json={**current, "offline_downloads": False})
    assert r.status_code == 200, r.text
    db.execute(update(User).where(User.id == fan_account.user_id).values(history_enabled=False))
    db.commit()
    assert fan.ok("getUser", {"username": "fan"})["user"] == user_doc(
        downloadRole=False, scrobblingEnabled=False
    )


def test_scan_status(client: TestClient, subsonic_library: Library, db: Session) -> None:
    lib = subsonic_library
    fan = Subsonic(client, make_account(db, "fan"))
    clean = Subsonic(client, make_account(db, "clean", restrictions_={"hide_explicit": True}))
    main = Subsonic(
        client, make_account(db, "mainonly", restrictions_={"library_root_ids": [str(lib.roots["Main"].id)]})
    )
    kids = Subsonic(
        client, make_account(db, "kidsonly", restrictions_={"library_root_ids": [str(lib.roots["Kids"].id)]})
    )
    doc, root = fan.both("getScanStatus")
    assert doc["scanStatus"] == {"scanning": False, "count": 5}  # the songs the person can see
    status = find(root, "scanStatus")
    assert status is not None and status.get("scanning") == "false" and status.get("count") == "5"
    assert clean.ok("getScanStatus")["scanStatus"]["count"] == 4
    assert main.ok("getScanStatus")["scanStatus"]["count"] == 4
    assert kids.ok("getScanStatus")["scanStatus"]["count"] == 1

    # while scans run: the files they've looked at, of the folders the person may see
    for name, seen in (("Main", 7), ("Kids", 3)):
        scan, created = scanner.request_scan(db, root_id=lib.roots[name].id, kind="incremental", trigger="manual",
                                             enqueue=False)  # fmt: skip
        assert created
        scan.state, scan.files_seen = "running", seen
    db.commit()
    assert fan.both("getScanStatus")[0]["scanStatus"] == {"scanning": True, "count": 10}
    assert main.ok("getScanStatus")["scanStatus"] == {"scanning": True, "count": 7}
    assert kids.ok("getScanStatus")["scanStatus"] == {"scanning": True, "count": 3}

    db.add(Role(code="blind", name="blind", permissions=[db.get(Permission, "subsonic.use")]))
    db.commit()
    assert Subsonic(client, make_account(db, "blind", roles=("blind",))).error("getScanStatus")[0] == 50


def test_start_scan(
    client: TestClient, subsonic_library: Library, db: Session, dispatched: list[tuple[str, dict[str, Any]]]
) -> None:
    lib = subsonic_library
    fan = Subsonic(client, make_account(db, "fan"))
    boss_account = make_account(db, "boss", roles=("admin",))
    boss = Subsonic(client, boss_account)
    assert fan.error("startScan") == (50, "You don't have permission to do that.")
    assert not db.scalars(select(LibraryScan).where(LibraryScan.state.in_(scanner.ACTIVE_STATES))).all()

    def active() -> list[LibraryScan]:
        db.expire_all()
        return list(db.scalars(select(LibraryScan).where(LibraryScan.state.in_(scanner.ACTIVE_STATES))))

    def audits() -> list[AuditLog]:
        return list(
            db.scalars(select(AuditLog).where(AuditLog.action == "library.scan").order_by(AuditLog.id))
        )

    sent_before = len(dispatched)
    doc, _ = boss.both("startScan")  # the XML call finds the JSON call's scans and reuses them
    assert doc["scanStatus"] == {"scanning": True, "count": 0}
    scans = active()
    assert sorted(s.library_root_id for s in scans) == sorted(r.id for r in lib.roots.values())  # type: ignore[type-var]
    assert {(s.kind, s.trigger, s.requested_by_id) for s in scans} == {
        ("incremental", "manual", boss_account.user_id)
    }
    assert [(name, kw["scan_id"]) for name, kw in dispatched[sent_before:]] == [
        ("library.scan", str(s.id)) for s in sorted(scans, key=lambda s: s.library_root_id == lib.roots["Kids"].id)]  # fmt: skip
    logged = audits()
    assert len(logged) == 2 and {a.target_id for a in logged} == {str(s.id) for s in scans}
    assert all(a.actor_id == boss_account.user_id and a.details["via"] == "subsonic" for a in logged)
    assert {a.details["root_id"] for a in logged} == {str(r.id) for r in lib.roots.values()}

    boss.ok("startScan")  # reused: no new scans, nothing new audited
    assert len(active()) == 2 and len(audits()) == 2

    # a disabled folder isn't scanned
    db.execute(update(LibraryScan).values(state="completed"))
    db.execute(update(LibraryRoot).where(LibraryRoot.id == lib.roots["Kids"].id).values(enabled=False))
    db.commit()
    boss.ok("startScan")
    assert [s.library_root_id for s in active()] == [lib.roots["Main"].id]

    # while a scan of every folder runs, nothing new starts
    db.execute(update(LibraryScan).values(state="completed"))
    db.commit()
    everything, _ = scanner.request_scan(db, root_id=None, kind="full", trigger="manual", enqueue=False)
    db.commit()
    assert boss.ok("startScan")["scanStatus"]["scanning"] is True
    assert [s.id for s in active()] == [everything.id] and len(audits()) == 3

    viewer_role = Role(code="scanner", name="scanner", permissions=[
        db.get(Permission, code) for code in ("subsonic.use", "library.view", "library.scan")])  # fmt: skip
    db.add(viewer_role)
    db.commit()
    assert Subsonic(client, make_account(db, "scanner", roles=("scanner",))).ok("startScan")["status"] == "ok"
