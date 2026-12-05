"""Sonara Quality (Phase 36), QC with a database: Collections judging owned recordings through Quality (ownership
untouched, "Not applicable" without a profile, acceptable and temporary apart, the rename, legacy keys, the silent
first count, filters, upgrade requests, re-pointing), quality notifications (severities, digests that hold only what
they summarize), reports, the Flow actions (stubs for the parts other builders deliver), permissions and scopes,
recursion through upgrades, entities, and Rewind's quality insights."""

from __future__ import annotations

import uuid
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    AudioBackup,
    AudioFile,
    Collection,
    CollectionHistory,
    CollectionRequirement,
    FlowExecution,
    FlowStep,
    ListeningEvent,
    Notification,
    QualityHistory,
    QualityJob,
    QualityProfile,
    QualityUpgradeCandidate,
    Role,
    RolePermission,
    Track,
    User,
)
from sonara.services.collections import completeness, keys, requirements
from sonara.services.flow.entities import Entities
from sonara.services.quality import collections as qc
from sonara.services.quality import digest, jobs, status
from sonara.services.quality.base import QualityConflict
from tests.helpers import ApiClient, complete_setup
from tests.integration.flow_action_helpers import (
    FLOW,
    action_graph,
    build_library,
    dry_run,
    make_user,
    one_action,
)
from tests.integration.flow_helpers import create, drain, graph, node, run, steps

pytestmark = pytest.mark.integration
API = "/api/v1"
BASE = f"{API}/collections"


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


@pytest.fixture
def lib(admin: ApiClient, db: Session, music_dir: Path) -> dict[str, Any]:
    return build_library(admin, db, music_dir)


def _user(db: Session, name: str = "admin") -> User:
    found = db.scalar(select(User).where(User.username == name))
    assert found is not None
    return found


def _tid(lib: dict[str, Any], title: str) -> uuid.UUID:
    return uuid.UUID(lib["tracks"][title]["id"])


def _collection(api: ApiClient, name: str = "Favorites", **body: Any) -> uuid.UUID:
    r = api.post(BASE, json={"kind": "custom", "name": name, **body})
    assert r.status_code == 201, r.text
    return uuid.UUID(r.json()["id"])


def _own(db: Session, collection_id: uuid.UUID, track_ids: list[uuid.UUID]) -> list[CollectionRequirement]:
    """Requirements the library satisfies with these (chosen) tracks, then a satisfaction pass and a recount."""
    rows = []
    for i, track_id in enumerate(track_ids):
        identity = keys.identity_key(track_id=track_id)
        row = CollectionRequirement(collection_id=collection_id, kind="recording", identity_key=identity,
                                    requirement_key=keys.requirement_key("recording", identity=identity),
                                    title=f"Song {i}", track_id=track_id, sort_key=i, source="user")  # fmt: skip
        db.add(row)
        rows.append(row)
    db.flush()
    _refresh(db, collection_id)
    return rows


def _refresh(db: Session, collection_id: uuid.UUID) -> None:
    collection = db.get(Collection, collection_id)
    assert collection is not None
    requirements.satisfy(db, collection)
    completeness.recompute(db, collection)
    db.commit()


def _cprofile(api: ApiClient, quality: dict[str, Any], name: str = "Quality wanted") -> str:
    r = api.post(f"{API}/collection-profiles", json={"name": name, "settings": {"quality": quality}})
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def _use_profile(api: ApiClient, collection_id: uuid.UUID, profile_id: str) -> None:
    r = api.patch(f"{BASE}/{collection_id}", json={"profile_id": profile_id})
    assert r.status_code == 200, r.text


def _qprofile(db: Session, name: str = "Wanted", **kw: Any) -> QualityProfile:
    profile = QualityProfile(name=name, scope=kw.pop("scope", "system"), settings={}, **kw)
    db.add(profile)
    db.commit()
    return profile


def _without(db: Session, permission: str) -> Role:
    role = db.scalar(select(Role).where(Role.code == "user"))
    assert role is not None
    db.execute(delete(RolePermission).where(RolePermission.role_id == role.id,
                                            RolePermission.permission_code == permission))  # fmt: skip
    db.commit()
    db.expire_all()  # role.permissions is cached in this session
    return role


def _restore(db: Session, role: Role, permission: str) -> None:
    db.rollback()  # roles are seed data the database cleanup keeps: put the grant back
    db.add(RolePermission(role_id=role.id, permission_code=permission))
    db.commit()


def _unbuilt(*_: Any, **__: Any) -> Any:
    """A part another builder delivers, as the foundation's stub answers before the merge."""
    from sonara.services.quality.base import NotSupported

    raise NotSupported("Not built here.")


# --- Collections ---------------------------------------------------------------------------------------------------


def test_owned_recordings_below_the_quality_wanted_stay_owned(admin: ApiClient, db: Session,
                                                               lib: dict[str, Any]) -> None:  # fmt: skip
    cid = _collection(admin, "Road trip")
    tracks = [_tid(lib, "Alpha"), _tid(lib, "Bravo")]
    _own(db, cid, tracks)
    # without a quality profile, quality is "Not applicable", never 100 %
    stats = admin.get(f"{BASE}/{cid}/statistics").json()
    assert stats["quality"] == {"eligible": 0, "satisfied": 0, "percent": None}
    assert (
        stats["quality_profile"]["applicable"] is False and stats["quality_coverage"]["not_applicable"] == 2
    )
    assert "quality_strict" not in stats
    items = admin.get(f"{BASE}/{cid}/requirements").json()["items"]
    assert {(r["quality_state"], r["quality_label"]) for r in items} == {("not_applicable", "Not applicable")}
    # a profile asking for lossless (legacy keys): the MP3s stay owned, and are below the quality wanted
    _use_profile(admin, cid, _cprofile(admin, {"lossless": True}))
    _refresh(db, cid)
    stats = admin.get(f"{BASE}/{cid}/statistics").json()
    assert stats["ownership"]["percent"] == 100 and stats["satisfied"] == stats["ownership"]
    assert stats["quality"] == {"eligible": 2, "satisfied": 0, "percent": 0.0}
    assert (
        stats["quality_coverage"]["below_quality"] == 2
        and stats["quality_fail"] == 2
        and stats["missing"] == 0
    )
    assert stats["quality_profile"]["source"] == "legacy" and stats["quality_profile"]["legacy"] == {
        "lossless": True
    }
    collection = admin.get(f"{BASE}/{cid}").json()
    assert collection["stats"]["completion"] == 100 and collection["stats"]["extra"]["quality_semantics"] == 2
    assert collection["stats"]["extra"]["quality"]["below_quality"] == 2
    rows = admin.get(f"{BASE}/{cid}/requirements", params={"quality": "below_minimum"}).json()["items"]
    assert len(rows) == 2 and all(r["quality_state"] == "below_quality" and r["satisfaction"] == "owned_quality_fail"
                                  and r["track"] is not None for r in rows)  # fmt: skip
    assert admin.get(f"{BASE}/{cid}/requirements", params={"quality": "preferred"}).json()["items"] == []
    assert admin.get(f"{BASE}/{cid}/requirements", params={"quality": "strict"}).status_code == 422
    # the matrix calls it "below the quality wanted"; "Upgrade available" is kept for real candidates
    matrix = admin.get(f"{BASE}/{cid}/matrix").json()
    states = [c["state"] for row in matrix["rows"] for c in row["cells"]]
    assert states == ["below_quality", "below_quality"]
    assert matrix["states"]["below_quality"] == "Below the quality wanted"
    assert matrix["states"]["upgrade_available"] == "Upgrade available"
    # a requirement's own constraint can only lower its state
    _use_profile(admin, cid, _cprofile(admin, {"min_bitrate_kbps": 64}, name="Low bar"))
    first = db.scalar(select(CollectionRequirement).where(CollectionRequirement.collection_id == cid)
                      .order_by(CollectionRequirement.sort_key).limit(1))  # fmt: skip
    assert first is not None
    first.quality_constraint = {"lossless": True}
    db.commit()
    _refresh(db, cid)
    by_sort = {r.sort_key: r.quality_state for r in db.scalars(
        select(CollectionRequirement).where(CollectionRequirement.collection_id == cid))}  # fmt: skip
    assert by_sort == {0: "below_quality", 1: "preferred"}


def test_changing_the_quality_wanted_recounts(admin: ApiClient, db: Session, lib: dict[str, Any]) -> None:
    cid = _collection(admin, "Switched")
    _own(db, cid, [_tid(lib, "Alpha")])
    # switching the collection's profile judges its recordings again at once
    profile_id = _cprofile(admin, {"lossless": True})
    _use_profile(admin, cid, profile_id)
    stats = admin.get(f"{BASE}/{cid}/statistics").json()
    assert stats["quality_coverage"]["below_quality"] == 1 and stats["quality_profile"]["source"] == "legacy"
    # editing the profile is picked up by the reconcile pass
    r = admin.patch(
        f"{API}/collection-profiles/{profile_id}", json={"settings": {"quality": {"min_bitrate_kbps": 64}}}
    )
    assert r.status_code == 200, r.text
    db.expire_all()
    assert qc.refresh_stale(db) == 1
    db.commit()
    stats = admin.get(f"{BASE}/{cid}/statistics").json()
    assert stats["quality_coverage"]["preferred"] == 1 and stats["quality_profile"]["legacy"] == {
        "min_bitrate_kbps": 64
    }
    assert qc.refresh_stale(db) == 0  # once


def test_a_collections_quality_profile_assignment_and_its_edits_recount(admin: ApiClient, db: Session,
                                                                        lib: dict[str, Any],
                                                                        monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.services.quality import assign, tiers

    profile = _qprofile(db, "Shared wanted")
    cid = _collection(admin, "Assigned")
    _own(db, cid, [_tid(lib, "Alpha")])
    monkeypatch.setattr(tiers, "evaluate", lambda facts, p: qc._ev("below_minimum" if p.name == "Strict now"
                                                                   else "preferred"))  # fmt: skip
    # assigning a quality profile to the collection judges its recordings at once
    assign.assign(db, _user(db), profile.id, "collection", cid)
    db.commit()
    stats = admin.get(f"{BASE}/{cid}/statistics").json()
    assert stats["quality_profile"]["source"] == "assignment" and stats["quality_coverage"]["preferred"] == 1
    # editing that profile is picked up by the reconcile pass, once
    profile.name = "Strict now"
    db.commit()
    db.expire_all()
    assert qc.refresh_stale(db) == 1
    db.commit()
    assert admin.get(f"{BASE}/{cid}/statistics").json()["quality_coverage"]["below_quality"] == 1
    assert qc.refresh_stale(db) == 0
    # removing the assignment recounts at once too
    assign.assign(db, _user(db), None, "collection", cid)
    db.commit()
    stats = admin.get(f"{BASE}/{cid}/statistics").json()
    assert (
        stats["quality_profile"]["applicable"] is False and stats["quality_coverage"]["not_applicable"] == 1
    )


def test_acceptable_and_temporary_fallbacks_are_reported_apart(admin: ApiClient, db: Session, lib: dict[str, Any],
                                                               monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.services.quality import tiers

    profile = _qprofile(db, "Mine")
    cid = _collection(admin, "Judged")
    _use_profile(admin, cid, _cprofile(admin, {"profile_id": str(profile.id)}))
    alpha, bravo, charlie = _tid(lib, "Alpha"), _tid(lib, "Bravo"), _tid(lib, "Charlie")
    # while QP's evaluator isn't available: not assessable (never a guess) …
    monkeypatch.setattr(tiers, "evaluate", _unbuilt)
    _own(db, cid, [alpha, bravo, charlie])
    coverage = admin.get(f"{BASE}/{cid}/statistics").json()["quality_coverage"]
    assert coverage["not_assessable"] == 3 and coverage["applicable"] == 3
    # … and once it is, its verdicts are stored per recording
    verdict = {alpha: "temporary", bravo: "acceptable", charlie: "preferred"}
    monkeypatch.setattr(tiers, "evaluate", lambda facts, p: qc._ev(verdict[facts.track_id]))
    _refresh(db, cid)
    stats = admin.get(f"{BASE}/{cid}/statistics").json()
    assert {k: stats["quality_coverage"][k] for k in ("preferred", "acceptable", "temporary")} == {
        "preferred": 1, "acceptable": 1, "temporary": 1}  # fmt: skip
    assert (
        stats["quality"]["percent"] == pytest.approx(33.33, abs=0.01) and stats["ownership"]["percent"] == 100
    )
    assert stats["quality_profile"] == {"applicable": True, "id": str(profile.id), "name": "Mine", "source": "profile",
                                        "legacy": None}  # fmt: skip
    # a temporary fallback accepted permanently counts as acceptable
    status.ensure(db, alpha).accepted_permanently = True
    db.commit()
    _refresh(db, cid)
    coverage = admin.get(f"{BASE}/{cid}/statistics").json()["quality_coverage"]
    assert (coverage["acceptable"], coverage["temporary"]) == (2, 0)
    temporary = admin.get(f"{BASE}/{cid}/requirements", params={"quality": "temporary"}).json()["items"]
    assert temporary == []


def test_official_profiles_reference_quality_officials_and_profile_ids_are_checked(
    admin: ApiClient, client: TestClient, db: Session, lib: dict[str, Any]
) -> None:
    official = _qprofile(db, "Flexible Audiophile", official_key="flexible_audiophile")
    profiles = {p["official_key"]: p for p in admin.get(f"{API}/collection-profiles").json()["items"]}
    assert profiles["audiophile"]["settings"]["quality"]["profile_key"] == "flexible_audiophile"
    assert "future phase" not in profiles["audiophile"]["description"]
    cid = _collection(admin, "Hi-fi")
    _use_profile(admin, cid, profiles["audiophile"]["id"])
    _own(db, cid, [_tid(lib, "Alpha")])
    described = admin.get(f"{BASE}/{cid}/statistics").json()["quality_profile"]
    assert described == {"applicable": True, "id": str(official.id), "name": "Flexible Audiophile",
                         "source": "official", "legacy": None}  # fmt: skip
    # an assignment to the collection wins over its monitoring profile's
    assigned = _qprofile(db, "Assigned")
    collection = db.get(Collection, cid)
    assert collection is not None
    from sonara.models import QualityProfileAssignment

    db.add(QualityProfileAssignment(profile_id=assigned.id, target_kind="collection", target_id=cid))
    db.commit()
    assert qc.describe(db, collection)["source"] == "assignment"
    # someone else's personal quality profile can't be named, an unknown key is refused
    sam, sam_id = make_user(admin, client, "sam")
    theirs = _qprofile(db, "Sam's", scope="personal", owner_id=uuid.UUID(sam_id))
    r = admin.post(
        f"{API}/collection-profiles",
        json={"name": "Nope", "settings": {"quality": {"profile_id": str(theirs.id)}}},
    )
    assert r.status_code == 422 and "settings.quality.profile_id" in str(r.json())
    r = admin.post(
        f"{API}/collection-profiles", json={"name": "Nope", "settings": {"quality": {"profile_key": "loud"}}}
    )
    assert r.status_code == 422
    assert sam.post(f"{API}/collection-profiles", json={"name": "Mine", "settings": {"quality": {
        "profile_id": str(theirs.id), "preserve_masterings": True}}}).status_code == 201  # fmt: skip
    # exports never carry this server's quality profile ids
    mine = sam.get(f"{API}/collection-profiles").json()["items"]
    exported = sam.get(
        f"{API}/collection-profiles/{next(p for p in mine if p['name'] == 'Mine')['id']}/export"
    ).json()
    assert "profile_id" not in str(exported.get("settings", {}).get("quality", {}))


def test_real_upgrades_and_reviews_filter_and_show_apart(
    admin: ApiClient, db: Session, lib: dict[str, Any]
) -> None:
    cid = _collection(admin, "Upgrades")
    _use_profile(admin, cid, _cprofile(admin, {"min_bitrate_kbps": 64}))
    alpha, bravo = _tid(lib, "Alpha"), _tid(lib, "Bravo")
    _own(db, cid, [alpha, bravo])
    status.ensure(db, alpha).upgrade_available = True
    db.add(QualityUpgradeCandidate(track_id=bravo, source="provider", source_key="x:1", state="review",
                                   claimed={"codec": "flac", "lossless": True}))  # fmt: skip
    db.commit()
    upgradable = admin.get(f"{BASE}/{cid}/requirements", params={"quality": "upgrade_available"}).json()[
        "items"
    ]
    assert [r["track"]["id"] for r in upgradable] == [str(alpha)] and upgradable[0][
        "upgrade_available"
    ] is True
    reviewing = admin.get(f"{BASE}/{cid}/requirements", params={"quality": "review"}).json()["items"]
    assert [r["track"]["id"] for r in reviewing] == [str(bravo)] and reviewing[0][
        "upgrade_available"
    ] is False
    cells = {
        c["track_id"]: c for row in admin.get(f"{BASE}/{cid}/matrix").json()["rows"] for c in row["cells"]
    }
    assert cells[str(alpha)]["state"] == "upgrade_available" and cells[str(bravo)]["state"] == "owned"
    assert cells[str(alpha)]["quality_state"] == "preferred"
    assert admin.get(f"{BASE}/{cid}/requirements", params={"quality": "unknown"}).json()["items"] == []


def test_the_first_count_with_quality_states_is_silent(admin: ApiClient, db: Session, lib: dict[str, Any],
                                                       monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.services.collections import events

    emitted: list[str] = []
    real = events.emit
    monkeypatch.setattr(
        events, "emit", lambda db, event, *a, **kw: emitted.append(event) or real(db, event, *a, **kw)
    )
    cid = _collection(admin, "Before 1.8.0")
    _own(db, cid, [_tid(lib, "Alpha"), _tid(lib, "Bravo")])
    collection = db.get(Collection, cid)
    assert collection is not None
    # as counted by 1.7: nothing owned yet, and no marker
    collection.stats = {k: v for k, v in (collection.stats or {}).items() if k != "quality_semantics"}
    collection.satisfied_count = collection.owned_count = collection.playable_count = 0
    db.commit()
    emitted.clear()
    assert qc.recompute_silently(db) >= 1
    db.commit()
    db.refresh(collection)
    assert collection.stats["quality_semantics"] == 2 and collection.satisfied_count == 2
    assert not {"collection.threshold_reached", "collection.completed"} & set(emitted)
    assert qc.recompute_silently(db) == 0  # once only
    # afterwards, changes are announced as before
    collection.satisfied_count = collection.owned_count = collection.playable_count = 0
    db.commit()
    completeness.recompute(db, collection)
    db.commit()
    assert "collection.threshold_reached" in emitted or "collection.completed" in emitted


def test_collection_upgrade_requests_go_to_the_one_watchlist(admin: ApiClient, client: TestClient, db: Session,
                                                             lib: dict[str, Any],
                                                             monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.services.quality import watch

    cid = _collection(admin, "Wanted")
    alpha, bravo, delta = _tid(lib, "Alpha"), _tid(lib, "Bravo"), _tid(lib, "Delta")
    _own(db, cid, [alpha, bravo])
    route = f"{BASE}/{cid}/quality/upgrade-requests"
    r = admin.post(route, json={})
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "no_profile"
    _use_profile(admin, cid, _cprofile(admin, {"lossless": True}))
    _refresh(db, cid)
    # the watchlist is QU's: while it isn't available the route says so
    monkeypatch.setattr(watch, "request", _unbuilt)
    assert admin.post(route, json={}).status_code == 501
    asked: list[dict[str, Any]] = []

    def request(db: Session, user: Any, track_id: uuid.UUID, **kw: Any) -> Any:
        if track_id == bravo:
            raise QualityConflict("Accepted permanently.", details={"reason": "accepted_permanently"})
        asked.append({"track_id": track_id, **kw})
        return SimpleNamespace(id=uuid.uuid4(), request_only=False)

    monkeypatch.setattr(watch, "request", request)
    body = admin.post(route, json={}).json()
    assert body["requested"] == 1
    assert {i["track_id"]: (i["ok"], i["reason"]) for i in body["items"]} == {
        str(alpha): (True, None), str(bravo): (False, "accepted_permanently")}  # fmt: skip
    assert asked[0]["reason"] == "collection" and asked[0]["collection_id"] == cid
    named = admin.post(route, json={"track_ids": [str(delta)]}).json()
    assert named["items"][0]["reason"] == "not_owned" and named["requested"] == 0
    # people without quality.use can't ask
    sam, _ = make_user(admin, client, "sam")
    role = _without(db, "quality.use")
    try:
        assert sam.post(route, json={}).status_code == 403
    finally:
        _restore(db, role, "quality.use")


def test_use_this_one_for_my_collection_repoints_without_merging(admin: ApiClient, db: Session,
                                                                 lib: dict[str, Any]) -> None:  # fmt: skip
    cid = _collection(admin, "Masterings")
    alpha, bravo = _tid(lib, "Alpha"), _tid(lib, "Bravo")
    [row] = _own(db, cid, [alpha])
    me = _user(db)
    assert qc.repoint(db, me, cid, alpha, alpha) == 0
    assert qc.repoint(db, me, cid, alpha, bravo) == 1
    db.commit()
    db.refresh(row)
    assert row.track_id == bravo and row.satisfied_track_id == bravo and row.satisfaction == "owned"
    assert db.get(Track, alpha) is not None  # nothing merged
    entry = db.scalar(select(CollectionHistory).where(CollectionHistory.collection_id == cid,
                                                      CollectionHistory.action == "requirement_matched")
                      .order_by(CollectionHistory.created_at.desc()).limit(1))  # fmt: skip
    assert entry is not None and entry.details["repointed"] == 1
    collection = db.get(Collection, cid)
    assert collection is not None
    from sonara.core.errors import NotFound

    with pytest.raises(NotFound):
        qc.request_upgrade(db, me, collection, alpha)  # no longer one the collection owns


def test_use_for_collection_in_the_review_leaves_the_candidate_open(admin: ApiClient, client: TestClient,
                                                                     db: Session, lib: dict[str, Any]) -> None:  # fmt: skip
    """Decisions 4 through the review: it changes that one collection (edit access needed) and nothing about the
    shared recording, so the candidate stays open for everyone else."""
    cid = _collection(admin, "Masterings")
    alpha, bravo = _tid(lib, "Alpha"), _tid(lib, "Bravo")
    [row] = _own(db, cid, [alpha])
    candidate = QualityUpgradeCandidate(track_id=alpha, source="duplicate", source_key=f"duplicate:{bravo}",
                                        related_track_id=bravo, state="review", claimed={}, measured={},
                                        improvement={}, match={"verdict": "same"})  # fmt: skip
    db.add(candidate)
    db.commit()
    decide = f"{API}/quality/reviews/{candidate.id}"
    sam, _ = make_user(admin, client, "sam")
    assert (
        sam.post(decide, json={"decision": "use_for_collection", "collection_id": str(cid)}).status_code
        == 404
    )
    r = admin.post(decide, json={"decision": "use_for_collection", "collection_id": str(cid)})
    assert r.status_code == 200, r.text
    assert r.json()["candidate"]["state"] == "review" and r.json()["job"] is None
    db.expire_all()
    assert db.get(QualityUpgradeCandidate, candidate.id).state == "review"  # type: ignore[union-attr]
    assert db.get(CollectionRequirement, row.id).track_id == bravo  # type: ignore[union-attr]
    assert sam.get(f"{API}/quality/reviews").json()["items"][0]["id"] == str(candidate.id)


def test_acquisitions_follow_the_collections_quality_profile(admin: ApiClient, db: Session, lib: dict[str, Any],
                                                             monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.models import MissingRecording
    from sonara.services.collections import acquire
    from sonara.services.external_discovery import wishlist
    from sonara.services.quality import candidates

    profile = _qprofile(db, "Lossless wanted")
    cid = _collection(admin, "Wanted lossless")
    _use_profile(admin, cid, _cprofile(admin, {"profile_id": str(profile.id)}))
    collection = db.get(Collection, cid)
    assert collection is not None
    source = {"url": "https://www.youtube.com/watch?v=qcfallback1", "authorized": True, "score": 95, "fits": True,
              "title": "Mirage"}  # fmt: skip
    m = MissingRecording(identity_key="ext:qc-acquire", title="Mirage", artist_name="Desert Lights",
                         source_candidates=[source], last_searched_at=utcnow())  # fmt: skip
    db.add(m)
    db.commit()
    asked: list[dict[str, Any]] = []
    monkeypatch.setattr(
        wishlist, "acquire", lambda db, user, item, url, **kw: asked.append({"url": url, **kw})
    )
    answer: dict[str, Any] = {"decision": "ask", "entry": None, "alternatives": [{"entry": source, "tier": None}],
                              "reason": "The profile asks before accepting less than its preferred quality."}  # fmt: skip
    monkeypatch.setattr(candidates, "select_for_acquisition", lambda found, p: answer, raising=False)
    me = _user(db)
    # "ask before a fallback": a person chooses; nothing is requested
    result = acquire.request(db, me, m, collection=collection)
    assert result["outcome"] == "review" and m.status == "review" and m.failure["quality"] is True
    assert m.failure["url"] == source["url"]  # the person sees the source it would take
    assert asked == []
    # the person confirms: the best alternative is taken as a temporary fallback, and the download says so
    acquire.request(db, me, m, collection=collection, confirmed=True)
    assert asked[0]["url"] == source["url"] and asked[0]["origin"]["quality_fallback"] is True
    assert asked[0]["origin"]["collection_id"] == str(cid)
    # nothing the profile accepts: the requirement stays unresolved, with Quality's reason
    answer.update(decision="none", alternatives=[], reason="No authorized source meets the quality profile.")
    m.status = "missing"
    result = acquire.request(db, me, m, collection=collection)
    assert (
        result["outcome"] == "no_source"
        and result["message"] == "No authorized source meets the quality profile."
    )
    assert len(asked) == 1


def test_temporary_fallbacks_that_arrive_go_on_the_watchlist(admin: ApiClient, db: Session, lib: dict[str, Any],
                                                             monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.services.quality import tiers, watch

    alpha, bravo = _tid(lib, "Alpha"), _tid(lib, "Bravo")
    profile = _qprofile(db, "Temporary fallbacks")
    profile.settings = {"fallback": {"mode": "temporary"}}
    db.commit()
    cid = _collection(admin, "Arrivals")
    _use_profile(admin, cid, _cprofile(admin, {"profile_id": str(profile.id)}))
    collection = db.get(Collection, cid)
    assert collection is not None
    origin = {"kind": "collection", "collection_id": str(cid), "quality_fallback": True}
    # without QU's watch.fallback_acquired (before its part is merged): nothing happens, nothing fails
    monkeypatch.delattr(watch, "fallback_acquired", raising=False)
    assert qc.after_acquired(db, collection, [alpha], fallbacks={alpha: origin}) == 0
    calls: list[tuple[uuid.UUID, Any, Any]] = []

    def fallback_acquired(
        db: Session, track_id: uuid.UUID, *, collection_id: Any = None, origin: Any = None
    ) -> Any:
        calls.append((track_id, collection_id, origin))
        return SimpleNamespace(id=uuid.uuid4())

    monkeypatch.setattr(watch, "fallback_acquired", fallback_acquired, raising=False)
    # chosen as a temporary fallback, and measured as one under a profile that settles for temporary fallbacks
    monkeypatch.setattr(
        tiers, "evaluate", lambda facts, p: qc._ev("temporary" if facts.track_id == bravo else "preferred")
    )
    assert qc.after_acquired(db, collection, [alpha, bravo], fallbacks={alpha: origin}) == 2
    assert calls == [(alpha, cid, origin), (bravo, cid, None)]
    # a strict profile takes no fallback by itself: only what the acquisition chose
    profile.settings = {"fallback": {"mode": "strict"}}
    db.commit()
    calls.clear()
    assert qc.after_acquired(db, collection, [bravo]) == 0 and calls == []


# --- notifications and reports ---------------------------------------------------------------------------------------


def _set_quality(admin: ApiClient, **values: Any) -> None:
    current = admin.get(f"{API}/settings/quality").json()
    r = admin.put(f"{API}/settings/quality", json={**current, **values})
    assert r.status_code == 200, r.text


def _notes(db: Session) -> list[Notification]:
    db.expire_all()
    return list(db.scalars(select(Notification).where(Notification.category == "quality")
                           .order_by(Notification.created_at)))  # fmt: skip


def test_severities_and_digests_never_swallow_a_notification(admin: ApiClient, client: TestClient,
                                                             db: Session) -> None:  # fmt: skip
    me = _user(db)
    settings = admin.get(f"{API}/quality/notifications").json()
    assert settings["frequency"] == "instant" and settings["digests_available"] is False
    assert {e["event"]: e["severity"] for e in settings["events"]}["quality.integrity_failed"] == "error"
    _set_quality(admin, digest_frequency="daily")
    settings = admin.get(f"{API}/quality/notifications").json()
    assert settings["frequency"] == "daily" and settings["digests_available"] is True
    # held for the digest only when the digest counts it
    assert digest.notify(db, me.id, "quality.upgrade_completed", "Upgraded") is False
    assert digest.notify(db, me.id, "quality.backup_quota_reached", "Backup quota reached") is True
    db.commit()
    assert [n.title for n in _notes(db)] == ["Backup quota reached"]
    assert (
        _notes(db)[0].data["severity"] == "error"
        and _notes(db)[0].data["event"] == "quality.backup_quota_reached"
    )
    # a threshold: nothing below it is sent
    r = admin.put(f"{API}/quality/notifications", json={"frequency": "instant", "min_severity": "error"})
    assert r.status_code == 200 and r.json()["min_severity"] == "error" and r.json()["frequency"] == "instant"
    assert digest.notify(db, me.id, "quality.suspected_transcode", "Suspected") is False
    assert digest.notify(db, me.id, "quality.upgrade_failed", "Failed") is True
    db.commit()
    assert [n.title for n in _notes(db)][-1] == "Failed" and len(_notes(db)) == 2
    assert admin.put(f"{API}/quality/notifications", json={"min_severity": "loud"}).status_code == 422
    r = admin.put(f"{API}/quality/notifications", json={"min_severity": None, "frequency": "daily"})
    assert r.json()["chosen_min_severity"] is None and r.json()["chosen_frequency"] == "daily"
    # the digest counts what the history says happened, once per period, and an empty period sends nothing
    db.add(
        QualityHistory(
            action="asset_replaced",
            verified=True,
            track_title="Song",
            created_at=utcnow() - timedelta(hours=1),
        )
    )
    db.add(
        QualityHistory(
            action="integrity_failed", track_title="Other", created_at=utcnow() - timedelta(hours=2)
        )
    )
    db.commit()
    from sonara.worker import tasks_quality

    _qprofile(db, "In use")  # the scheduler's guard: Quality is in use (history alone doesn't count)
    # the scheduled pass itself (inside the scheduler's savepoint: the digest never commits on that session)
    result = tasks_quality.digest.run()
    assert result["sent"] >= 1
    sent = [n for n in _notes(db) if n.data.get("digest")]
    assert len(sent) == 1 and sent[0].data["counts"] == {"upgrades_completed": 1, "integrity_failed": 1}
    assert "1 verified quality upgrade completed" in sent[0].body
    assert tasks_quality.digest.run()["sent"] == 0  # not due again
    # people without quality.use get none of it
    sam, _ = make_user(admin, client, "sam")
    role = _without(db, "quality.use")
    try:
        assert sam.get(f"{API}/quality/notifications").status_code == 403
    finally:
        _restore(db, role, "quality.use")


def test_digests_and_reports_count_only_what_a_person_may_see(admin: ApiClient, client: TestClient, db: Session,
                                                              lib: dict[str, Any]) -> None:  # fmt: skip
    alpha, bravo = _tid(lib, "Alpha"), _tid(lib, "Bravo")
    explicit = db.get(Track, alpha)
    assert explicit is not None
    explicit.explicit = True
    me = _user(db)
    for track_id in (alpha, bravo):
        db.add(QualityHistory(action="asset_replaced", verified=True, track_id=track_id, track_title="Song",
                              created_at=utcnow() - timedelta(hours=1)))  # fmt: skip
    db.add(QualityUpgradeCandidate(track_id=alpha, source="library", source_key=f"library:{uuid.uuid4()}",
                                   state="review", claimed={}, measured={}, improvement={}, match={}))  # fmt: skip
    db.add(
        QualityJob(
            kind="upgrade", state="waiting", waiting_for="approval", track_id=alpha, created_by_id=me.id
        )
    )
    db.commit()
    kid_api, kid_id = make_user(admin, client, "kid")
    kid = _user(db, "kid")
    kid.restrictions = {"hide_explicit": True, "library_root_ids": []}
    db.commit()
    since = utcnow() - timedelta(days=1)
    everything = digest.build(db, me.id, since=since)
    assert everything is not None
    assert everything["counts"]["upgrades_completed"] == 2 and everything["counts"]["reviews_waiting"] == 2
    theirs = digest.build(db, uuid.UUID(kid_id), since=since)
    assert theirs is not None and theirs["counts"] == {"upgrades_completed": 1}
    # the session's own scope again afterwards
    assert digest.counts(db, since=since)["upgrades_completed"] == 2
    report = kid_api.get(f"{API}/quality/report", params={"period": "day"}).json()
    assert report["counts"] == {"upgrades_completed": 1}
    assert (
        admin.get(f"{API}/quality/report", params={"period": "day"}).json()["counts"]["upgrades_completed"]
        == 2
    )


def test_quality_reports_now_and_as_jobs(admin: ApiClient, db: Session, dispatched: list[Any]) -> None:
    db.add(QualityHistory(action="asset_replaced", verified=True, track_title="Song", count=3,
                          created_at=utcnow() - timedelta(days=2)))  # fmt: skip
    db.add(QualityHistory(action="asset_replaced", verified=False, track_title="Unverified",
                          created_at=utcnow() - timedelta(days=2)))  # fmt: skip
    db.commit()
    week = admin.get(f"{API}/quality/report", params={"period": "week"}).json()
    assert (
        week["counts"]["upgrades_completed"] == 3 and "3 verified quality upgrades completed" in week["text"]
    )
    day = admin.get(f"{API}/quality/report", params={"period": "day"}).json()
    assert day["counts"] == {} and day["text"] == "Nothing changed in quality."
    assert admin.get(f"{API}/quality/report", params={"period": "year"}).status_code == 422
    r = admin.post(f"{API}/quality/reports", json={"period": "week", "send": True})
    assert r.status_code == 202, r.text
    job_id = uuid.UUID(r.json()["job"]["id"])
    assert r.json()["job"]["kind"] == "report"
    assert jobs.run(job_id) == "completed"
    db.expire_all()
    job = db.get(QualityJob, job_id)
    assert (
        job is not None
        and job.result["sent"] == 1
        and job.result["report"]["counts"]["upgrades_completed"] == 3
    )
    note = _notes(db)[-1]
    assert note.title == "Weekly quality report" and note.data["report"] is True


# --- Sonara Flow ---------------------------------------------------------------------------------------------------


def _on(lib: dict[str, Any], title: str = "Alpha") -> dict[str, Any]:
    return {"body": {"entity_type": "track", "entity_id": lib["tracks"][title]["id"]}, "entity": "track"}


def test_asking_actions_delegate_and_keep_the_workflows_origin(admin: ApiClient, db: Session, lib: dict[str, Any],
                                                               dispatched: list[Any],
                                                               monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.services.quality import analysis, candidates, integrity, monitor, watch

    alpha = _tid(lib, "Alpha")

    def job(kind: str) -> Any:
        def make(db: Session, user: Any, *a: Any, track_id: uuid.UUID | None = None, origin: Any = None,
                 **kw: Any) -> QualityJob:  # fmt: skip
            track = track_id or (a[0] if a and isinstance(a[0], uuid.UUID) else None)
            return jobs.create(db, kind, user=user, track_id=track, params={k: str(v) for k, v in kw.items()},
                               origin=origin, enqueue=False)[0]  # fmt: skip

        return make

    monkeypatch.setattr(analysis, "request", job("analyze"))
    monkeypatch.setattr(integrity, "request", job("verify"))
    monkeypatch.setattr(candidates, "request_search", job("search"))
    step = one_action(admin, dispatched, "action.quality.analyze", **_on(lib))
    assert step["state"] == "completed", step
    made = db.get(QualityJob, uuid.UUID(step["output"]["quality_job_id"]))
    assert made is not None and made.track_id == alpha and made.origin is not None
    assert made.origin["workflow_id"] == step["workflow"]["id"]
    step = one_action(admin, dispatched, "action.quality.verify", level="checksum", **_on(lib))
    assert step["output"]["level"] == "checksum" and step["output"]["kind"] == "verify"
    # searches spend Quality's own budget (QD17), not the workflow's acquisitions
    monkeypatch.setattr(monitor, "budget", lambda db: {"searches_left": 0})
    step = one_action(admin, dispatched, "action.quality.search_upgrade", **_on(lib))
    assert step["state"] == "failed" and step["error"]["code"] == "limit_reached:quality_searches"
    monkeypatch.setattr(monitor, "budget", lambda db: {"searches_left": 5})
    step = one_action(admin, dispatched, "action.quality.search_upgrade", **_on(lib))
    assert step["state"] == "completed" and step["output"]["searches_left"] == 4
    # requests go to the watchlist with the step's origin; refusals keep their reason as the step's code
    asked: list[dict[str, Any]] = []

    def request(db: Session, user: Any, track_id: uuid.UUID, **kw: Any) -> Any:
        if kw.get("profile_id"):
            raise QualityConflict("Accepted permanently.", details={"reason": "accepted_permanently"})
        asked.append({"user": user.username, "track_id": track_id, **kw})
        return SimpleNamespace(id=uuid.uuid4(), status="active", request_only=True)

    monkeypatch.setattr(watch, "request", request)
    step = one_action(admin, dispatched, "action.quality.request_upgrade", **_on(lib))
    assert step["output"]["request_only"] is True and asked[0]["reason"] == "flow"
    assert asked[0]["origin"]["workflow_id"] == step["workflow"]["id"] and asked[0]["user"] == "admin"
    step = one_action(
        admin, dispatched, "action.quality.request_upgrade", profile_id=str(uuid.uuid4()), **_on(lib)
    )
    assert step["state"] == "failed" and step["error"]["code"] == "accepted_permanently"
    monitored: list[tuple[str, Any]] = []
    monkeypatch.setattr(watch, "enable_monitoring",
                        lambda db, user, track_id, mode, origin: monitored.append((mode, origin)))  # fmt: skip
    step = one_action(admin, dispatched, "action.quality.monitor", **_on(lib))
    assert step["output"]["monitoring"] == "manual" and [mode for mode, _ in monitored] == ["manual"]
    assert monitored[0][1]["workflow_id"] == step["workflow"]["id"]  # the entry keeps the step's origin
    # a report from the history, sent to the person it acts for
    db.add(QualityHistory(action="asset_replaced", verified=True, track_title="Song",
                          created_at=utcnow() - timedelta(hours=3)))  # fmt: skip
    db.commit()
    step = one_action(admin, dispatched, "action.quality.report", period="day", send=True)
    assert step["output"]["report"]["counts"]["upgrades_completed"] == 1 and step["output"]["sent"] == 1


def test_shared_asset_actions_are_for_managers_in_system_workflows(admin: ApiClient, client: TestClient,
                                                                   db: Session, lib: dict[str, Any],
                                                                   dispatched: list[Any],
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.services.quality import assign, candidates, rollback

    me = _user(db)
    # personal workflows can't change shared assets (QD18)
    g = graph(
        [node("start", "trigger.manual", entity="track"), node("act", "action.quality.backup")],
        [("start", "act")],
    )
    wf = admin.post(f"{FLOW}/workflows", json={"name": "Mine", "scope": "personal", "graph": g}).json()
    assert admin.post(f"{FLOW}/workflows/{wf['id']}/publish").status_code == 422
    # system workflows name the person for actions that need one
    g = graph([node("start", "trigger.manual"), node("act", "action.quality.accept_fallback",
                                                     track_id=lib["tracks"]["Alpha"]["id"])], [("start", "act")])  # fmt: skip
    wf = admin.post(f"{FLOW}/workflows", json={"name": "Sys", "scope": "system", "graph": g}).json()
    assert admin.post(f"{FLOW}/workflows/{wf['id']}/publish").status_code == 422
    calls: list[Any] = []
    monkeypatch.setattr(status, "accept_permanently", lambda db, user, track_id, accepted: calls.append(("accept", user.username, track_id, accepted)))  # fmt: skip
    step = one_action(admin, dispatched, "action.quality.accept_fallback", scope="system", permanent=True,
                      as_user=str(me.id), track_id=lib["tracks"]["Alpha"]["id"])  # fmt: skip
    assert step["state"] == "completed", step
    assert calls == [("accept", "admin", _tid(lib, "Alpha"), True)]
    monkeypatch.setattr(
        assign, "assign", lambda db, user, profile_id, target, target_id: SimpleNamespace(id=uuid.uuid4())
    )
    step = one_action(admin, dispatched, "action.quality.assign_profile", scope="system", as_user=str(me.id),
                      profile_id=str(uuid.uuid4()), target="server")  # fmt: skip
    assert step["output"]["target"] == "server" and step["output"]["assignment_id"]
    candidate = SimpleNamespace(id=uuid.uuid4(), track_id=_tid(lib, "Bravo"), source="provider")
    monkeypatch.setattr(candidates, "get", lambda db, user, candidate_id: candidate)
    monkeypatch.setattr(candidates, "approve", lambda db, user, c: SimpleNamespace(id=uuid.uuid4()))
    step = one_action(admin, dispatched, "action.quality.decide_candidate", scope="system", as_user=str(me.id),
                      candidate_id=str(candidate.id))  # fmt: skip
    assert step["output"]["decision"] == "approve" and step["output"]["quality_job_id"]
    # Sonara itself may restore (no person): the rollback job keeps the step's origin
    started: list[Any] = []

    def start(db: Session, user: Any, *, track_id: uuid.UUID, backup_id: Any, retire_current: bool,
              origin: Any) -> QualityJob:  # fmt: skip
        started.append((user, origin))
        return jobs.create(db, "rollback", user=user, track_id=track_id, origin=origin, enqueue=False)[0]

    monkeypatch.setattr(rollback, "start", start)
    step = one_action(admin, dispatched, "action.quality.restore", scope="system",
                      track_id=lib["tracks"]["Alpha"]["id"])  # fmt: skip
    assert step["state"] == "completed" and step["output"]["kind"] == "rollback"
    assert started[0][0] is None and started[0][1]["workflow_id"] == step["workflow"]["id"]
    # people without quality.manage see these actions as unavailable
    sam, _ = make_user(admin, client, "sam")
    nodes = {n["type"]: n for n in sam.get(f"{FLOW}/nodes").json()["nodes"]}
    assert nodes["action.quality.backup"]["available"] is False
    assert nodes["action.quality.analyze"]["available"] is True


def test_a_workflow_approving_a_download_counts_toward_its_downloads_per_day(
    admin: ApiClient, db: Session, lib: dict[str, Any], dispatched: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Approving a candidate that downloads counts toward the workflow's downloads per day, like the acquisition
    actions; approving a file already here and rejecting don't."""
    from sonara.services.quality import candidates

    me = _user(db)
    bravo = _tid(lib, "Bravo")
    found = {name: SimpleNamespace(id=uuid.uuid4(), track_id=bravo, source=source)
             for name, source in (("first", "provider"), ("second", "module"), ("here", "library"))}  # fmt: skip
    by_id = {str(c.id): c for c in found.values()}
    approved: list[str] = []

    def approve(db: Session, user: User, c: Any) -> Any:
        approved.append(str(c.id))
        return SimpleNamespace(id=uuid.uuid4())

    monkeypatch.setattr(candidates, "get", lambda db, user, candidate_id: by_id[str(candidate_id)])
    monkeypatch.setattr(candidates, "approve", approve)
    monkeypatch.setattr(candidates, "reject", lambda db, user, c, *, permanently, reason: None)

    def flow(decision: str) -> dict[str, Any]:
        return create(admin, action_graph("action.quality.decide_candidate", decision=decision, as_user=str(me.id),
                                          candidate_id="{{trigger.input.candidate}}"),
                      scope="system", options={"daily_acquisitions": 1})  # fmt: skip

    approving, rejecting = flow("approve"), flow("reject")
    for name in ("here", "first"):  # a file already in the library doesn't count; the first download does
        ex = run(admin, approving["id"], dispatched, input={"candidate": str(found[name].id)})
        assert ex["state"] == "completed", ex
    ex = run(admin, approving["id"], dispatched, input={"candidate": str(found["second"].id)})
    act = steps(ex)["act"]
    assert ex["state"] == "failed" and act["error"]["code"] == "limit_reached:daily_acquisitions"
    assert approved == [str(found["here"].id), str(found["first"].id)]
    for name in ("first", "second"):  # rejecting never counts
        ex = run(admin, rejecting["id"], dispatched, input={"candidate": str(found[name].id)})
        assert ex["state"] == "completed", ex
    quotas = db.execute(select(FlowStep.quota, func.count()).where(FlowStep.node_type == "action.quality.decide_candidate",
                                                                   FlowStep.state == "completed")
                        .group_by(FlowStep.quota)).all()  # fmt: skip
    assert dict(quotas) == {None: 3, "acquisition": 1}


def test_backups_are_queued_and_a_failed_restore_fails_the_step(
    admin: ApiClient, db: Session, lib: dict[str, Any], dispatched: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The action "Back up audio file" queues a backup job (a worker copies and verifies it, never the step's
    transaction) and is refused at once without a backup location. "Restore previous audio file" with "Wait until it finishes" fails the
    step when the restore fails, so the workflow doesn't go on as if the file had come back."""
    from sqlalchemy import update

    from sonara.models import AudioBackup
    from sonara.services.flow import engine
    from sonara.services.quality import backups, rollback
    from tests.integration.flow_helpers import execution

    step = one_action(admin, dispatched, "action.quality.backup", scope="system", **_on(lib))
    assert step["state"] == "failed" and step["error"]["code"] == "no_backup_location", step
    monkeypatch.setattr(backups, "_route", lambda db, audio: (SimpleNamespace(id=uuid.uuid4()), None))
    step = one_action(admin, dispatched, "action.quality.backup", scope="system", **_on(lib))
    assert step["state"] == "completed" and step["output"]["kind"] == "backup", step
    job = db.get(QualityJob, uuid.UUID(step["output"]["quality_job_id"]))
    assert job is not None and job.state == "queued" and job.track_id == _tid(lib, "Alpha")
    assert job.origin["workflow_id"] == step["workflow"]["id"] and job.params["reason"] == "manual"
    assert db.scalar(select(func.count()).select_from(AudioBackup)) == 0  # nothing copied inside the step

    def start(db: Session, user: Any, *, track_id: uuid.UUID, backup_id: Any, retire_current: bool,
              origin: Any) -> QualityJob:  # fmt: skip
        return jobs.create(db, "rollback", user=user, track_id=track_id, origin=origin, enqueue=False)[0]

    monkeypatch.setattr(rollback, "start", start)
    wf = create(admin, action_graph("action.quality.restore", entity="track", wait=True, wait_timeout=3600),
                scope="system")  # fmt: skip
    ex = run(admin, wf["id"], dispatched, entity_type="track", entity_id=lib["tracks"]["Alpha"]["id"])
    assert ex["state"] == "waiting", ex
    restore = db.scalar(select(QualityJob).where(QualityJob.kind == "rollback"))
    assert restore is not None
    restore.state, restore.error = "failed", "The backup copy didn't match the file."
    db.execute(update(FlowStep).where(FlowStep.execution_id == uuid.UUID(ex["id"]), FlowStep.state == "waiting")
               .values(wake_at=utcnow() - timedelta(seconds=1)))  # fmt: skip
    db.commit()
    engine.wake_due()
    drain(dispatched)
    ex = execution(admin, ex["id"])
    act = steps(ex)["act"]
    assert ex["state"] == "failed" and act["error"]["code"] == "job_failed", act
    assert "didn't match" in act["error"]["message"]


def test_unbuilt_parts_fail_the_step_and_test_runs_simulate(admin: ApiClient, db: Session, lib: dict[str, Any],
                                                            dispatched: list[Any],
                                                            monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.services.quality import analysis

    monkeypatch.setattr(analysis, "request", _unbuilt)  # QA's part, as before the merge
    step = one_action(admin, dispatched, "action.quality.analyze", **_on(lib))
    assert step["state"] == "failed" and step["error"]["code"] == "not_supported"
    for type_name, config in (("action.quality.analyze", {}), ("action.quality.verify", {"level": "container"}),
                              ("action.quality.request_upgrade", {}), ("action.quality.report", {"send": True})):  # fmt: skip
        sim = dry_run(admin, dispatched, type_name, entity="track",
                      sample={"entity_type": "track", "entity_id": lib["tracks"]["Alpha"]["id"]}, **config)  # fmt: skip
        assert sim["state"] == "completed" and sim["simulated"] is True, (type_name, sim)
    assert db.scalar(select(func.count()).select_from(QualityJob)) == 0
    assert (
        db.scalar(select(func.count()).select_from(Notification).where(Notification.category == "quality"))
        == 0
    )


def test_upgrades_completing_inside_a_workflow_cannot_loop(admin: ApiClient, db: Session, lib: dict[str, Any],
                                                           dispatched: list[Any],
                                                           monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.services.quality import analysis, events

    alpha = _tid(lib, "Alpha")
    monkeypatch.setattr(analysis, "request", lambda db, user, files, *, track_id=None, origin=None: jobs.create(
        db, "analyze", user=user, track_id=track_id, origin=origin, enqueue=False)[0])  # fmt: skip
    # every completed upgrade makes this workflow analyze the recording again
    g = graph([node("start", "trigger.quality.upgrade_completed"), node("act", "action.quality.analyze")],
              [("start", "act")])  # fmt: skip
    wf = create(admin, g, options={"chain_events": True})
    events.emit(db, "quality.upgrade_completed", {"track_id": alpha})  # Sonara's own upgrade, no workflow
    db.commit()
    drain(dispatched)
    db.expire_all()
    job = db.scalar(select(QualityJob).where(QualityJob.kind == "analyze"))
    assert job is not None and job.origin is not None and job.origin["workflow_id"] == wf["id"]
    # the job finishes inside its origin and reports an upgrade: the chain is stopped, not run again
    jobs._load_handlers()

    def handler(db: Session, j: QualityJob) -> dict[str, Any]:
        events.emit(db, "quality.upgrade_completed", {"track_id": j.track_id})
        return {}

    monkeypatch.setitem(jobs._HANDLERS, "analyze", handler)
    assert jobs.run(job.id) == "completed"
    drain(dispatched)
    db.expire_all()
    runs = list(db.scalars(select(FlowExecution).where(FlowExecution.workflow_id == uuid.UUID(wf["id"]))
                           .order_by(FlowExecution.created_at)))  # fmt: skip
    assert [r.state for r in runs] == ["completed", "skipped"] and runs[1].reason == "loop_prevented"
    assert db.scalar(select(func.count()).select_from(QualityJob)) == 1


def test_quality_entity_fields(
    admin: ApiClient, client: TestClient, db: Session, lib: dict[str, Any]
) -> None:
    alpha = _tid(lib, "Alpha")
    row = status.ensure(db, alpha)
    row.compliance, row.tier_key, row.tier_kind, row.temporary = "temporary", "lossy_high", "temporary", True
    row.upgrade_available, row.monitoring, row.dirty = True, "manual", False  # as QP's refresher left it
    candidate = QualityUpgradeCandidate(track_id=alpha, source="provider", source_key="x:2", state="found",
                                        claimed={"codec": "flac", "lossless": True},
                                        improvement={"eligible": True, "requires_approval": False})  # fmt: skip
    db.add(candidate)
    db.commit()
    me = _user(db)
    track = Entities(db, me).get("track", alpha)
    assert track is not None
    assert (track["quality_compliance"], track["quality_tier"], track["temporary_fallback"]) == (
        "temporary", "lossy_high", True)  # fmt: skip
    assert track["quality_upgrade_available"] is True and track["quality_monitoring"] == "manual"
    assert track["integrity_status"] == "unknown" and track["verified_lossless"] is False
    assert track["has_verified_backup"] is False and track["quality_watched"] is False
    assert track["audio_quality"] in ("high_lossy", "low_lossy")
    found = Entities(db, me).get("quality_candidate", candidate.id)
    assert (
        found is not None
        and found["eligible"] is True
        and found["lossless"] is True
        and found["codec"] == "flac"
    )
    assert Entities(db, me).get("quality_candidate", uuid.uuid4()) is None
    # quality information needs quality.use, as in the API
    make_user(admin, client, "sam")
    role = _without(db, "quality.use")
    try:
        sam = _user(db, "sam")
        hidden = Entities(db, sam).get("track", alpha)
        assert hidden is not None and hidden["quality_compliance"] is None and hidden["title"] == "Alpha"
        assert Entities(db, sam).get("quality_candidate", candidate.id) is None
    finally:
        _restore(db, role, "quality.use")


def test_the_quality_backup_entity_names_its_location_only_for_managers(
    admin: ApiClient, client: TestClient, db: Session, lib: dict[str, Any]
) -> None:
    alpha = _tid(lib, "Alpha")
    audio = db.scalar(select(AudioFile).where(AudioFile.track_id == alpha))
    assert audio is not None
    backup = AudioBackup(audio_file_id=audio.id, track_id=alpha, size_bytes=1000, source_sha256=b"1" * 32,
                         state="verified", protection="standard", location_name="Backup disk")  # fmt: skip
    db.add(backup)
    db.commit()
    seen = Entities(db, _user(db)).get("quality_backup", backup.id)
    assert seen is not None and seen["location_name"] == "Backup disk"
    system = Entities(db, None).get("quality_backup", backup.id)  # a system workflow acting as Sonara
    assert system is not None and system["location_name"] == "Backup disk"
    make_user(admin, client, "kim")  # quality.use, not quality.manage or storage.manage
    hidden = Entities(db, _user(db, "kim")).get("quality_backup", backup.id)
    assert hidden is not None and hidden["location_name"] is None and hidden["state"] == "verified"


def test_quality_entity_assesses_a_new_or_changed_recording_first(admin: ApiClient, db: Session,
                                                                   lib: dict[str, Any]) -> None:  # fmt: skip
    """A workflow's conditions never judge a recording on a stale assessment: a track the housekeeping pass hasn't
    assessed yet, or whose file changed since (dirty), is assessed first, as the track page does."""
    from sonara.models import AudioFile, QualityProfileAssignment, RecordingQualityStatus
    from sonara.services.quality import profiles

    me = _user(db)
    alpha = _tid(lib, "Alpha")
    audio = db.scalar(select(AudioFile).where(AudioFile.track_id == alpha))
    assert audio is not None
    audio.codec, audio.bitrate_kbps, audio.lossless = "mp3", 128, False
    db.commit()
    # no profile applies: nothing to assess, nothing written
    track = Entities(db, me).get("track", alpha)
    assert track is not None and track["quality_compliance"] is None
    assert db.get(RecordingQualityStatus, alpha) is None
    ladder = [{"key": "lossless", "label": "Lossless", "kind": "preferred", "rules": [{"lossless": True}]},
              {"key": "high", "label": "High lossy", "kind": "acceptable",
               "rules": [{"codecs": ["mp3"], "min_bitrate_kbps": {"mp3": 256}}]},
              {"key": "low", "label": "Low lossy", "kind": "temporary", "rules": [{"codecs": ["mp3"]}]}]  # fmt: skip
    house = profiles.create(db, me, name="House", scope="system", settings={"tiers": ladder})
    db.add(QualityProfileAssignment(profile_id=house.id, target_kind="server", target_id=None, priority=0))
    db.commit()
    # a new recording under a shared profile, before housekeeping ever saw it
    track = Entities(db, me).get("track", alpha)
    assert track is not None
    assert (track["quality_compliance"], track["quality_tier"], track["temporary_fallback"],
            track["quality_profile_id"]) == ("temporary", "low", True, str(house.id))  # fmt: skip
    row = db.get(RecordingQualityStatus, alpha)
    assert row is not None and row.dirty is False
    # its file changed (QA marks it dirty): assessed again before the condition reads it
    audio.bitrate_kbps = 320
    status.mark_dirty(db, [alpha])
    db.commit()
    track = Entities(db, me).get("track", alpha)
    assert track is not None
    assert (track["quality_compliance"], track["quality_tier"], track["temporary_fallback"]) == (
        "acceptable", "high", False)  # fmt: skip
    db.expire_all()
    assert db.get(RecordingQualityStatus, alpha).dirty is False  # type: ignore[union-attr]


# --- Rewind --------------------------------------------------------------------------------------------------------


def test_rewind_quality_insights_are_honest_about_periods(
    admin: ApiClient, db: Session, lib: dict[str, Any]
) -> None:
    from sonara.services.quality import insights

    me = _user(db)
    alpha = _tid(lib, "Alpha")
    now = utcnow()
    # plays from before 1.8.0 recorded nothing about what was delivered
    for i in range(3):
        db.add(ListeningEvent(user_id=me.id, track_id=alpha, client_event_id=f"old-{i}", played_ms=60_000,
                              started_at=now - timedelta(days=20, minutes=i), counted=True))  # fmt: skip
    db.commit()
    old = insights.for_period(db, me, now - timedelta(days=30), now - timedelta(days=10))
    assert old["listening"]["available"] is False and "1.8.0" in old["listening"]["reason"]
    assert old["listening"]["total_plays"] == 3 and not [
        c for c in old["cards"] if c["type"] == "quality_listening"
    ]
    assert old["library"] == {
        "available": False,
        "reason": "Nothing changed in the library's quality in this period.",
    }
    # newer plays did, and the card covers only those (said so)
    delivered = [{"lossless": True, "bit_depth": 24, "sample_rate_hz": 96000, "transcoded": False, "network": "local"},
                 {"lossless": False, "transcoded": True, "network": "remote", "fallback": True}]  # fmt: skip
    for i, d in enumerate(delivered):
        db.add(ListeningEvent(user_id=me.id, track_id=alpha, client_event_id=f"new-{i}", played_ms=60_000,
                              started_at=now - timedelta(days=2, minutes=i), counted=True, delivered=d))  # fmt: skip
    db.add(QualityHistory(action="asset_replaced", verified=True, track_id=alpha, track_title="Alpha",
                          before={"codec": "mp3", "lossless": False, "tier_kind": "temporary"},
                          after={"codec": "flac", "lossless": True}, created_at=now - timedelta(days=1)))  # fmt: skip
    db.add(QualityHistory(action="asset_replaced", verified=False, track_id=alpha, track_title="Alpha",
                          created_at=now - timedelta(days=1)))  # not verified: not an upgrade  # fmt: skip
    db.commit()
    everything = insights.for_period(db, me, None, now)
    cards = {c["type"]: c for c in everything["cards"]}
    assert cards["quality_listening"]["plays"] == 2 and cards["quality_listening"]["lossless_share"] == 50.0
    assert (
        cards["quality_listening"]["hires_share"] == 50.0
        and cards["quality_listening"]["fallback_plays"] == 1
    )
    assert everything["listening"]["covered_plays"] == 2 and everything["listening"]["total_plays"] == 5
    assert "Only 2 of 5 plays" in everything["listening"]["reason"]
    assert cards["quality_upgrades"]["count"] == 1 and cards["quality_upgrades"]["lossless"] == 1
    assert cards["quality_upgrades"]["fallbacks_replaced"] == 1
    assert cards["quality_formats"]["formats"] == [{"codec": "flac", "count": 1}]
    # the report carries them, and hidden cards stay hidden
    report = admin.get(f"{API}/rewind/all").json()
    assert "quality_insights" in report and {c["type"] for c in report["quality_insights"]["cards"]} >= {
        "quality_upgrades", "quality_listening"}  # fmt: skip
    prefs = admin.get(f"{API}/me/preferences").json()
    hide = {**prefs, "preferences": {**prefs["preferences"], "rewind": {"hidden_cards": ["quality_formats"]}}}
    assert admin.put(f"{API}/me/preferences", json=hide).status_code == 200
    report = admin.get(f"{API}/rewind/all").json()
    assert "quality_formats" not in {c["type"] for c in report["quality_insights"]["cards"]}
