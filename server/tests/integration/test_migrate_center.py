"""Sonara Migration (Phase 38), the Migration center (builder MX) with a database: the center's routes and their
permissions, the dashboard and a job's metrics (an estimate only once enough measurements exist), the review queue
(ownership, every action, bulk resolution, decisions that stick to the source identity), the wizard's server-side
drafts (resume, validation per step, no skipping), user mapping conflicts, accounts made at approval and claim
invitations bound to them (the person sets the username and password; nothing from the other app counts as verified),
the ``users`` category end to end with its rollback, and credentials never in any answer."""

from __future__ import annotations

import io
import time
import uuid
from collections.abc import Iterator
from typing import Any, ClassVar

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.models import (
    AuditLog,
    Invite,
    MigrationJob,
    MigrationJobStage,
    MigrationJournalEntry,
    MigrationPlan,
    MigrationReviewItem,
    MigrationSource,
    MigrationUserMapping,
    Track,
    User,
    WishlistItem,
)
from sonara.services.migrate import (
    accounts,
    engine,
    mappings,
    overview,
    plans,
    reviews,
    sources,
    uploads,
    users,
)
from sonara.services.migrate.adapters import registry
from sonara.services.migrate.adapters.base import (
    AdapterContext,
    BaseAdapter,
    CategoryEstimate,
    ConnectionResult,
    Page,
    Scope,
    Support,
)
from sonara.services.migrate.categories import CATEGORIES
from sonara.services.migrate.records import UserRecord
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration
API = "/api/v1"
SECRET = "center-secret-api-key-QRST"
M3U = b"#EXTM3U\n#EXTINF:200,Artist - First\n/music/first.flac\n"
SOURCE_USERS = [
    UserRecord("u1", "alice", "Alice"),
    UserRecord("u2", "bob", "Bob Builder"),
    UserRecord("u3", "carol", "Carol"),
    UserRecord("u4", "erin", "Erin"),
]


@pytest.fixture
def app(app: Any) -> Any:
    """The application with the center's router (``api/v1/migrate_center``) mounted, as the merge registers it."""
    from sonara.api.v1 import migrate_center

    if not any(getattr(route, "path", None) == f"{API}/migration/categories" for route in app.routes):
        app.include_router(migrate_center.router, prefix=API)
    return app


class _Server(BaseAdapter):
    """A server source with four accounts that never contacts anything."""

    id: ClassVar[str] = "center_server"
    name: ClassVar[str] = "Center test server"
    scopes: ClassVar[tuple[Scope, ...]] = ("server",)
    auth_methods: ClassVar[tuple[str, ...]] = ("api_key",)
    categories: ClassVar[dict[str, Support]] = {
        "users": Support("full"),
        "playlists": Support("full", None, True),
    }

    def test(self, ctx: AdapterContext) -> ConnectionResult:
        return ConnectionResult(ok=True, detail="Connected.", version="2.0", installation_id="center-1")

    def estimate(self, ctx: AdapterContext, category: str, options: dict[str, Any]) -> CategoryEstimate:
        return CategoryEstimate(category=category, records=len(SOURCE_USERS) if category == "users" else 0)

    def iter_records(self, ctx: AdapterContext, category: str, cursor: dict[str, Any] | None, *,
                     source_user_id: str = "") -> Iterator[Page]:  # fmt: skip
        yield Page(records=list(SOURCE_USERS) if category == "users" else [], total=len(SOURCE_USERS))


@pytest.fixture
def server_adapter() -> Iterator[None]:
    registry.register(_Server())
    try:
        yield
    finally:
        registry.unregister("center_server")


@pytest.fixture
def playlists_handler() -> Iterator[None]:
    """A stand-in ``playlists`` handler (ML builds the real one) so plans can enable playlists here."""
    engine.handlers()
    previous = engine._HANDLERS.get("playlists")

    def estimate(pctx: engine.PreviewContext) -> CategoryEstimate:
        return pctx.adapter.estimate(pctx.adapter_ctx, pctx.category, pctx.options)

    def apply(sctx: engine.StageContext, records: list[Any]) -> engine.BatchResult:
        return engine.BatchResult(imported=len(records))

    engine.register_category("playlists", estimate=estimate, apply=apply)
    try:
        yield
    finally:
        if previous is not None:
            engine._HANDLERS["playlists"] = previous
        else:
            engine.unregister_category("playlists")


def _user(db: Session, username: str = "admin") -> User:
    user = db.scalar(select(User).where(User.username == username))
    assert user is not None
    return user


def _person(admin: ApiClient, name: str, role: str = "user") -> None:
    r = admin.post(f"{API}/users", json={"username": name, "password": f"{name}-password-1", "display_name": name.title(),
                                         "roles": [role]})  # fmt: skip
    assert r.status_code == 201, r.text


def _as(app: Any, name: str, password: str | None = None) -> ApiClient:
    raw = TestClient(app, base_url="http://testserver")
    raw.__enter__()
    return login(raw, name, password or f"{name}-password-1")


def _files_plan(db: Session, owner: User, *, name: str = "My playlists") -> MigrationPlan:
    upload = uploads.receive(db, owner, "mix.m3u", io.BytesIO(M3U))
    source = sources.create(db, owner, adapter="files", upload_ids=[upload.id])
    return plans.create(
        db, owner, source_id=source.id, name=name, categories={"playlists": {"enabled": True}}
    )


def _track(db: Session, title: str) -> Track:
    track = Track(title=title, title_normalized=title.lower(), search_text=title.lower())
    db.add(track)
    db.flush()
    return track


def _fresh(db: Session, model: Any, row_id: Any) -> Any:
    db.expire_all()
    row = db.get(model, row_id)
    assert row is not None
    return row


# --- routes -------------------------------------------------------------------------------------------------------


def test_center_routes_need_migration_use(client: TestClient, app: Any) -> None:
    admin = complete_setup(client)
    _person(admin, "listener")
    _person(admin, "guest", "restricted")
    listener, guest = _as(app, "listener"), _as(app, "guest")

    for url in (
        "/migration/categories",
        "/migration/overview",
        "/migration/reviews",
        "/migration/reviews/counts",
    ):
        assert guest.get(f"{API}{url}").status_code == 403, url

    cats = listener.get(f"{API}/migration/categories")
    assert cats.status_code == 200, cats.text
    items = cats.json()["items"]
    assert [c["key"] for c in items] == list(CATEGORIES)
    by_key = {c["key"]: c for c in items}
    assert by_key["users"]["built"] is True and by_key["users"]["manage_only"] is True
    assert by_key["users"]["personal"] is False and by_key["playlists"]["personal"] is True
    assert all(isinstance(c["label"], str) and c["label"] for c in items)

    # the dashboard and the queue answer now (they were 501 until built)
    overview_answer = listener.get(f"{API}/migration/overview")
    assert overview_answer.status_code == 200, overview_answer.text
    assert overview_answer.json()["counts"]["active"] == 0 and overview_answer.json()["everyone"] is False
    assert listener.get(f"{API}/migration/reviews").json() == {"items": [], "next_cursor": None}
    assert listener.get(f"{API}/migration/reviews/counts").json() == {"open": 0, "deferred": 0, "kinds": {}}

    # everyone's view is for administrators
    assert listener.get(f"{API}/migration/overview", params={"everyone": True}).status_code == 403
    assert listener.get(f"{API}/migration/reviews/counts", params={"everyone": True}).status_code == 403
    assert admin.get(f"{API}/migration/overview", params={"everyone": True}).json()["everyone"] is True


# --- the dashboard and metrics ------------------------------------------------------------------------------------


def test_dashboard_and_job_metrics_with_an_estimate_only_once_measured(
    client: TestClient, app: Any, db: Session, playlists_handler: None, dispatched: list[Any]
) -> None:
    admin = complete_setup(client)
    _person(admin, "listener")
    _person(admin, "other")
    listener, other = _as(app, "listener"), _as(app, "other")
    me = _user(db, "listener")
    plan = _files_plan(db, me)
    job = engine.create_job(db, plan, me)
    db.commit()
    assert engine.run(job.id) == "ready"

    data = listener.get(f"{API}/migration/overview").json()
    assert data["counts"]["awaiting_approval"] == 1 and data["counts"]["active"] == 0
    waiting = data["awaiting_approval"][0]
    assert waiting["job_id"] == str(job.id) and waiting["plan_name"] == "My playlists"
    assert waiting["source"]["adapter"] == "files" and waiting["source"]["adapter_name"]
    assert data["active"] == [] and data["sources"]["active"] + data["sources"]["error"] >= 0
    assert other.get(f"{API}/migration/overview").json()["counts"]["awaiting_approval"] == 0
    assert other.get(f"{API}/migration/jobs/{job.id}/metrics").status_code == 404

    metrics = listener.get(f"{API}/migration/jobs/{job.id}/metrics").json()
    assert (
        metrics["state"] == "ready"
        and metrics["eta_seconds"] is None
        and metrics["eta_reason"] == "not_running"
    )
    assert metrics["speed"] is None and metrics["plan"]["name"] == "My playlists"
    assert [c["category"] for c in metrics["categories"]] == ["playlists"]
    assert metrics["categories"][0]["expected"] == 1 and metrics["progress"]["expected"] == 1

    # running, with a thousand records ahead
    row = _fresh(db, MigrationJob, job.id)
    row.state, row.step = "running", "apply"
    row.preview = {**(row.preview or {}), "categories": {"playlists": {"records": 1000}}}
    stage = MigrationJobStage(job_id=job.id, category="playlists", stage="fetch", position=0, state="running",
                              counters={"discovered": 400})  # fmt: skip
    db.add(stage)
    db.commit()
    overview.forget_samples(job.id)

    first = listener.get(f"{API}/migration/jobs/{job.id}/metrics").json()
    assert first["eta_seconds"] is None and first["eta_reason"] == "measuring" and first["speed"] is None
    assert first["current"] == {
        "category": "playlists",
        "label": first["categories"][0]["label"],
        "stage": "fetch",
    }
    assert first["progress"]["processed"] == 400 and first["remaining"]["records"] == 600

    # five measurements over 100 seconds, with work done between them: now there is an estimate
    overview.forget_samples(job.id)
    now = time.time()
    for ago, processed in ((100, 0), (80, 100), (60, 200), (40, 300), (20, 350)):
        overview.record_sample(job.id, processed, 0, at=now - ago)
    measured = listener.get(f"{API}/migration/jobs/{job.id}/metrics").json()
    assert measured["eta_reason"] is None, measured
    assert measured["speed"]["samples"] == 6 and 3.5 < measured["speed"]["records_per_s"] < 4.5
    assert 130 <= measured["eta_seconds"] <= 170 and measured["eta_at"]

    # a transfer still ahead that wasn't measured: no estimate rather than a wrong one
    row = _fresh(db, MigrationJob, job.id)
    row.preview = {**row.preview, "categories": {"playlists": {"records": 1000, "bytes": 50_000_000}}}
    db.commit()
    transfer = listener.get(f"{API}/migration/jobs/{job.id}/metrics").json()
    assert transfer["eta_seconds"] is None and transfer["eta_reason"] == "transfer_not_measured"
    assert transfer["remaining"]["bytes"] == 50_000_000

    # an unknown total: speed, but no estimate
    row = _fresh(db, MigrationJob, job.id)
    row.preview = {**row.preview, "categories": {"playlists": {}}}
    db.commit()
    unknown = listener.get(f"{API}/migration/jobs/{job.id}/metrics").json()
    assert unknown["eta_seconds"] is None and unknown["eta_reason"] == "unknown_total" and unknown["speed"]

    # the dashboard lists it as active, with its metrics
    data = listener.get(f"{API}/migration/overview").json()
    assert data["counts"]["active"] == 1 and data["active"][0]["job_id"] == str(job.id)

    # paused: measurements are dropped, so a resumed job measures again
    row = _fresh(db, MigrationJob, job.id)
    row.state = "paused"
    db.commit()
    paused = listener.get(f"{API}/migration/jobs/{job.id}/metrics").json()
    assert paused["eta_reason"] == "not_running" and overview.samples(job.id) == []


def test_waiting_jobs_show_the_limit_they_wait_for(client: TestClient, app: Any, db: Session,
                                                   playlists_handler: None, dispatched: list[Any]) -> None:  # fmt: skip
    complete_setup(client)
    admin = _user(db)
    job = engine.create_job(db, _files_plan(db, admin), admin)
    job.state, job.step, job.waiting_for = "waiting", "apply", "budget"
    job.preview = {"categories": {"playlists": {"records": 3, "details": {"quotas": [
        {"kind": "storage_quota", "text": "Uses 2 GB of your 5 GB allowance."}]}}}}  # fmt: skip
    db.commit()
    metrics = overview.job_metrics(db, job)
    assert [q["kind"] for q in metrics["quotas"]] == ["budget", "storage_quota"]
    assert metrics["quotas"][0]["active"] is True and metrics["eta_reason"] == "not_running"


# --- the review queue ---------------------------------------------------------------------------------------------


def _item(db: Session, job: MigrationJob | None, source_id: uuid.UUID, owner: User, key: str, *,
          kind: str = "unmatched_recording", category: str | None = "playlists",
          payload: dict[str, Any] | None = None, actions: list[str] | None = None) -> uuid.UUID:  # fmt: skip
    return reviews.add(db, job=job, source_id=source_id, owner_id=owner.id, kind=kind, source_key=key,
                       category=category, payload=payload or {"title": key.title(), "artists": ["Artist"]},
                       actions=actions or ["confirm", "choose", "search", "keep_separate", "skip",
                                           "create_wishlist", "defer"])  # fmt: skip


def test_reviews_are_private_and_every_action_writes_a_sticky_decision(
    client: TestClient, app: Any, db: Session, playlists_handler: None, dispatched: list[Any]
) -> None:
    admin_api = complete_setup(client)
    _person(admin_api, "listener")
    _person(admin_api, "other")
    listener, other = _as(app, "listener"), _as(app, "other")
    me, them = _user(db, "listener"), _user(db, "other")
    plan = _files_plan(db, me)
    job = engine.create_job(db, plan, me)
    source_id = plan.source_id
    assert source_id is not None
    first = _track(db, "First Light")
    a = _item(db, job, source_id, me, "rec-a", payload={"title": "First Light", "artists": ["Artist"],
                                                         "candidate": {"track_id": str(first.id)}})  # fmt: skip
    b = _item(db, job, source_id, me, "rec-b", payload={"title": "Second", "artists": ["Artist"]})
    c = _item(db, job, source_id, me, "dup-c", kind="duplicate_candidate", category=None,
              actions=["keep_separate", "skip", "defer"])  # fmt: skip
    theirs_plan = _files_plan(db, them, name="Theirs")
    assert theirs_plan.source_id is not None
    d = _item(db, None, theirs_plan.source_id, them, "rec-d")
    db.commit()

    listed = listener.get(f"{API}/migration/reviews").json()
    assert {i["id"] for i in listed["items"]} == {str(a), str(b), str(c)}
    assert [i["id"] for i in other.get(f"{API}/migration/reviews").json()["items"]] == [str(d)]
    assert other.post(f"{API}/migration/reviews/{a}/resolve", json={"action": "skip"}).status_code == 404
    assert listener.get(f"{API}/migration/jobs/{job.id}/reviews").json()["items"][0]["job_id"] == str(job.id)
    counts = listener.get(f"{API}/migration/reviews/counts").json()
    assert counts == {"open": 3, "deferred": 0, "kinds": {"unmatched_recording": 2, "duplicate_candidate": 1}}
    page = listener.get(f"{API}/migration/reviews", params={"limit": 2}).json()
    assert len(page["items"]) == 2 and page["next_cursor"]
    rest = listener.get(f"{API}/migration/reviews", params={"limit": 2, "cursor": page["next_cursor"]}).json()
    assert len(rest["items"]) == 1 and rest["next_cursor"] is None
    assert listener.get(f"{API}/migration/reviews", params={"kind": "nope"}).status_code == 422
    assert listener.get(f"{API}/migration/reviews", params={"state": "nope"}).status_code == 422

    # confirm the suggestion: the mapping points at the recording, decided by a person
    r = listener.post(f"{API}/migration/reviews/{a}/resolve", json={"action": "confirm"})
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "resolved" and r.json()["resolution"] == "confirm"
    mapping = mappings.get(db, source_id, "track", "rec-a")
    assert mapping is not None and mapping.decision == "confirmed" and mapping.dest_id == first.id
    again = listener.post(f"{API}/migration/reviews/{a}/resolve", json={"action": "confirm"})
    assert again.status_code == 409 and again.json()["error"]["details"]["reason"] == "decided"

    # choose needs a recording; search fills the candidates and leaves the item open; then choose one
    assert listener.post(f"{API}/migration/reviews/{b}/resolve", json={"action": "choose"}).status_code == 422
    found = listener.post(f"{API}/migration/reviews/{b}/resolve", json={"action": "search",
                                                                         "data": {"query": "First Light"}})  # fmt: skip
    assert found.status_code == 200, found.text
    assert found.json()["state"] == "open"
    candidates = found.json()["payload"]["candidates"]
    assert [x["dest_id"] for x in candidates] == [str(first.id)] and candidates[0]["title"] == "First Light"
    unknown = listener.post(f"{API}/migration/reviews/{b}/resolve",
                            json={"action": "choose", "data": {"track_id": str(uuid.uuid4())}})  # fmt: skip
    assert unknown.status_code == 422
    chosen = listener.post(f"{API}/migration/reviews/{b}/resolve",
                           json={"action": "choose", "data": {"track_id": str(first.id)}})  # fmt: skip
    assert chosen.status_code == 200 and chosen.json()["state"] == "resolved"
    db.expire_all()
    picked = mappings.get(db, source_id, "track", "rec-b")
    assert picked is not None and picked.decision == "confirmed" and picked.dest_id == first.id

    # an action the item doesn't offer
    assert (
        listener.post(f"{API}/migration/reviews/{c}/resolve", json={"action": "confirm"}).status_code == 422
    )

    # defer keeps it in the queue, as deferred
    deferred = listener.post(f"{API}/migration/reviews/{c}/resolve", json={"action": "defer"})
    assert deferred.status_code == 200 and deferred.json()["state"] == "deferred"
    assert listener.get(f"{API}/migration/reviews/counts").json()["deferred"] == 1
    assert listener.get(f"{API}/migration/reviews", params={"state": "deferred"}).json()["items"][0][
        "id"
    ] == str(c)

    # create a wishlist entry: kept apart, and wished for in the owner's wishlist
    g = _item(db, job, source_id, me, "rec-g", payload={"title": "Gone Song", "artists": ["Someone"]})
    db.commit()
    wished = listener.post(f"{API}/migration/reviews/{g}/resolve", json={"action": "create_wishlist"})
    assert wished.status_code == 200, wished.text
    db.expire_all()
    entry = db.scalar(select(WishlistItem).where(WishlistItem.user_id == me.id))
    assert entry is not None and entry.title == "Gone Song" and entry.origin == "migration"
    kept = mappings.get(db, source_id, "track", "rec-g")
    assert kept is not None and kept.decision == "separate"


def test_bulk_resolution_skips_what_it_cannot_decide(
    client: TestClient, app: Any, db: Session, playlists_handler: None, dispatched: list[Any]
) -> None:
    admin_api = complete_setup(client)
    _person(admin_api, "listener")
    _person(admin_api, "other")
    listener = _as(app, "listener")
    me, them = _user(db, "listener"), _user(db, "other")
    plan = _files_plan(db, me)
    job = engine.create_job(db, plan, me)
    source_id = plan.source_id
    assert source_id is not None
    e = _item(db, job, source_id, me, "rec-e")
    f = _item(db, job, source_id, me, "rec-f")
    narrow = _item(db, job, source_id, me, "rec-n", actions=["defer"])
    done = _item(db, job, source_id, me, "rec-done")
    theirs = _files_plan(db, them, name="Theirs")
    assert theirs.source_id is not None
    foreign = _item(db, None, theirs.source_id, them, "rec-x")
    db.commit()
    assert (
        listener.post(f"{API}/migration/reviews/{done}/resolve", json={"action": "dismiss"}).status_code
        == 422
    )
    assert (
        listener.post(f"{API}/migration/reviews/{done}/resolve", json={"action": "skip"}).status_code == 200
    )

    refused = listener.post(f"{API}/migration/reviews/resolve", json={"ids": [str(e)], "action": "choose"})
    assert refused.status_code == 422

    r = listener.post(f"{API}/migration/reviews/resolve", json={"ids": [str(e), str(f), str(narrow), str(done),
                                                                         str(foreign)], "action": "skip"})  # fmt: skip
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["resolved"] == 2
    reasons = {s["id"]: s["reason"] for s in body["skipped"]}
    assert reasons == {str(narrow): "This action isn't available for this item.", str(done): "Already decided.",
                       str(foreign): "Not found."}  # fmt: skip

    # decisions stick to the source identity: the next run's handler sees them and leaves the items alone
    db.expire_all()
    for key in ("rec-e", "rec-f", "rec-done"):
        assert mappings.skipped(mappings.get(db, source_id, "track", key)), key
    assert mappings.get(db, source_id, "track", "rec-n") is None
    states = dict(
        db.execute(select(MigrationReviewItem.source_key, MigrationReviewItem.state)).tuples().all()
    )
    assert states["rec-e"] == states["rec-f"] == "resolved" and states["rec-n"] == "open"
    assert states["rec-x"] == "open"

    # a confirm in bulk without a suggestion is skipped with the reason, the others are decided
    g = _item(db, job, source_id, me, "rec-g")
    first = _track(db, "Known")
    h = _item(
        db, job, source_id, me, "rec-h", payload={"title": "Known", "candidate": {"track_id": str(first.id)}}
    )
    db.commit()
    mixed = listener.post(
        f"{API}/migration/reviews/resolve", json={"ids": [str(g), str(h)], "action": "confirm"}
    )
    assert mixed.status_code == 200 and mixed.json()["resolved"] == 1
    assert [s["id"] for s in mixed.json()["skipped"]] == [str(g)]
    assert _fresh(db, MigrationReviewItem, g).state == "open"


def test_administrators_decide_library_items_but_never_someone_elses_personal_ones(
    client: TestClient, app: Any, db: Session, playlists_handler: None, dispatched: list[Any]
) -> None:
    admin_api = complete_setup(client)
    _person(admin_api, "listener")
    me = _user(db, "listener")
    plan = _files_plan(db, me)
    assert plan.source_id is not None
    personal = _item(db, None, plan.source_id, me, "rec-p")
    library = _item(db, None, plan.source_id, me, "dup-l", kind="duplicate_candidate", category=None,
                    actions=["keep_separate", "skip", "defer"])  # fmt: skip
    db.commit()
    everyone = admin_api.get(f"{API}/migration/reviews", params={"everyone": True}).json()
    assert [i["id"] for i in everyone["items"]] == [str(library)]
    assert admin_api.get(f"{API}/migration/reviews").json()["items"] == []  # their own queue
    assert (
        admin_api.post(f"{API}/migration/reviews/{personal}/resolve", json={"action": "skip"}).status_code
        == 404
    )
    r = admin_api.post(f"{API}/migration/reviews/{library}/resolve", json={"action": "keep_separate"})
    assert r.status_code == 200 and r.json()["state"] == "resolved"
    assert admin_api.get(f"{API}/migration/reviews/counts", params={"everyone": True}).json()["open"] == 0


# --- the wizard ---------------------------------------------------------------------------------------------------


def test_wizard_drafts_resume_and_validate_every_step(
    client: TestClient, app: Any, db: Session, playlists_handler: None, dispatched: list[Any]
) -> None:
    admin_api = complete_setup(client)
    _person(admin_api, "listener")
    _person(admin_api, "other")
    listener, other = _as(app, "listener"), _as(app, "other")
    up = listener.post(f"{API}/migration/uploads", files={"file": ("mix.m3u", M3U, "audio/x-mpegurl")}).json()
    source = listener.post(
        f"{API}/migration/sources", json={"adapter": "files", "upload_ids": [up["id"]]}
    ).json()
    created = listener.post(f"{API}/migration/plans", json={"source_id": source["id"]})
    assert created.status_code == 201, created.text
    plan_id = created.json()["id"]
    url = f"{API}/migration/plans/{plan_id}/wizard"

    state = listener.get(url).json()
    assert state["current"] is None and state["next"] == "discovery" and state["complete"] is False
    steps = {s["key"]: s for s in state["steps"]}
    assert list(steps) == list(plans.WIZARD_STEPS)
    assert steps["connection"]["done"] is True and steps["source"]["done"] is True
    assert steps["users"]["applies"] is False and steps["users"]["reason"]
    assert steps["libraries"]["applies"] is False and steps["matching"]["applies"] is False
    assert steps["sync"]["applies"] is False

    def step(name: str, data: dict[str, Any] | None = None, who: ApiClient = listener) -> Any:
        return who.post(url, json={"step": name, "data": data or {}})

    skipped = step("categories", {"categories": {"playlists": {"enabled": True}}})
    assert skipped.status_code == 422 and "first" in str(skipped.json()["error"]["details"])
    assert step("users").status_code == 422  # doesn't apply to this draft
    assert step("nonsense").status_code == 422

    # discovery needs the capability report first
    db.expire_all()
    stored = _fresh(db, MigrationSource, uuid.UUID(source["id"]))
    if stored.capabilities:
        stored.capabilities = None
        db.commit()
    assert step("discovery").status_code == 422
    assert listener.get(f"{API}/migration/sources/{source['id']}/capabilities").status_code == 200
    assert step("discovery").status_code == 200

    # categories: what the source doesn't offer is refused with the reason; at least one; then saved
    refused = step("categories", {"categories": {"favorites": {"enabled": True}}})
    assert (
        refused.status_code == 422 and "categories.favorites" in refused.json()["error"]["details"]["fields"]
    )
    assert step("categories", {"categories": {"playlists": {"enabled": False}}}).status_code == 422
    assert (
        step("categories", {"categories": {"playlists": {"enabled": True, "options": []}}}).status_code == 422
    )
    saved = step("categories", {"categories": {"playlists": {"enabled": True}}})
    assert saved.status_code == 200, saved.text
    assert (
        saved.json()["wizard_step"] == "categories"
        and saved.json()["categories"]["playlists"]["enabled"] is True
    )

    # resumed in another session: the draft is on the server, next is the preview
    again = _as(app, "listener")
    resumed = again.get(url).json()
    assert resumed["current"] == "categories" and resumed["next"] == "preview"
    assert step("warnings", {"acknowledged": True}, who=again).status_code == 422  # preview first

    # someone else's draft is not found
    assert other.get(url).status_code == 404 and step("preview", who=other).status_code == 404

    assert step("preview").status_code == 200
    assert listener.get(f"{API}/migration/plans/{plan_id}").json()["state"] == "ready"
    # going back before the preview makes it a draft again
    assert step("categories", {"categories": {"playlists": {"enabled": True}}}).status_code == 200
    assert listener.get(f"{API}/migration/plans/{plan_id}").json()["state"] == "draft"
    assert step("preview").status_code == 200

    job = listener.post(f"{API}/migration/jobs", json={"plan_id": plan_id})
    assert job.status_code == 202, job.text
    job_id = job.json()["id"]
    assert step("warnings", {"job_id": job_id, "acknowledged": True}).status_code == 422  # no preview yet
    assert engine.run(uuid.UUID(job_id)) == "ready"
    assert step("warnings", {"job_id": job_id}).status_code == 422  # not acknowledged
    assert step("warnings", {"job_id": str(uuid.uuid4()), "acknowledged": True}).status_code == 422
    assert step("warnings", {"job_id": job_id, "acknowledged": True}).status_code == 200
    assert step("confirm", {"job_id": job_id}).status_code == 422  # not approved yet
    state = listener.get(url).json()
    assert state["current"] == "warnings" and state["next"] == "confirm" and state["job_id"] == job_id


# --- user mapping, accounts and claim invitations -----------------------------------------------------------------


def _server_plan(admin: ApiClient, name: str = "Server move") -> tuple[dict[str, Any], dict[str, Any]]:
    source = admin.post(f"{API}/migration/sources", json={"adapter": "center_server",
                                                          "base_url": "https://music.example.org",
                                                          "credential": {"kind": "api_key", "secret": SECRET}})  # fmt: skip
    assert source.status_code == 201, source.text
    plan = admin.post(f"{API}/migration/plans", json={"source_id": source.json()["id"], "name": name,
                                                      "categories": {"users": {"enabled": True}}})  # fmt: skip
    assert plan.status_code == 201, plan.text
    return source.json(), plan.json()


def _map(admin: ApiClient, plan_id: str, source_user_id: str, action: str, user_id: Any = None,
         name: str | None = None) -> None:  # fmt: skip
    r = admin.put(f"{API}/migration/plans/{plan_id}/user-mappings",
                  json={"source_user_id": source_user_id, "action": action,
                        "user_id": str(user_id) if user_id else None, "source_user_name": name})  # fmt: skip
    assert r.status_code == 200, r.text


def test_user_mapping_conflicts_are_shown_and_block_only_when_they_must(
    client: TestClient, app: Any, db: Session, server_adapter: None
) -> None:
    admin = complete_setup(client)
    _person(admin, "listener")
    _person(admin, "gone")
    listener_id, gone_id, admin_id = _user(db, "listener").id, _user(db, "gone").id, _user(db).id
    source, plan = _server_plan(admin)
    _map(admin, plan["id"], "u1", "existing", listener_id, "alice")
    _map(admin, plan["id"], "u5", "existing", listener_id, "alice-two")
    _map(admin, plan["id"], "u6", "existing", gone_id, "dave")
    _map(admin, plan["id"], "u3", "exclude", name="carol")
    db.execute(User.__table__.delete().where(User.id == gone_id))
    # something earlier migrations imported for the excluded account
    mappings.upsert(db, uuid.UUID(source["id"]), "playlist", "p-1", source_user_id="u3", dest_type="playlist",
                    dest_id=uuid.uuid4(), state="exact", method="manual")  # fmt: skip
    db.commit()
    # another plan of the same source sends alice somewhere else
    other_plan = admin.post(f"{API}/migration/plans", json={"source_id": source["id"], "name": "Earlier try",
                                                            "categories": {"users": {"enabled": True}}}).json()  # fmt: skip
    _map(admin, other_plan["id"], "u1", "existing", admin_id, "alice")

    answer = admin.get(f"{API}/migration/plans/{plan['id']}/user-mappings")
    assert answer.status_code == 200, answer.text
    found = {(c["kind"], c["severity"]) for c in answer.json()["conflicts"]}
    assert found == {("missing_account", "blocking"), ("same_account", "warning"), ("mapped_elsewhere", "warning"),
                     ("excluded_with_data", "warning")}  # fmt: skip
    same = next(c for c in answer.json()["conflicts"] if c["kind"] == "same_account")
    assert set(same["source_user_ids"]) == {"u1", "u5"} and same["user_id"] == str(listener_id)
    elsewhere = next(c for c in answer.json()["conflicts"] if c["kind"] == "mapped_elsewhere")
    assert "Earlier try" in elsewhere["text"]

    # the wizard's accounts step refuses blocking conflicts (and the approval check names them)
    wizard_url = f"{API}/migration/plans/{plan['id']}/wizard"
    assert admin.get(f"{API}/migration/sources/{source['id']}/capabilities").status_code == 200
    plan_row = _fresh(db, MigrationPlan, uuid.UUID(plan["id"]))
    plan_row.wizard_step = "categories"
    db.commit()
    blocked = admin.post(wizard_url, json={"step": "users", "data": {}})
    assert blocked.status_code == 422 and "user_mappings" in blocked.json()["error"]["details"]["fields"]
    assert accounts.blocking(db, plan_row)
    assert admin.delete(f"{API}/migration/plans/{plan['id']}/user-mappings/u6").status_code == 204
    assert admin.post(wizard_url, json={"step": "users", "data": {}}).status_code == 200

    # suggestions: read from the source (MS; 501 until built), never applied
    pending = admin.get(f"{API}/migration/plans/{plan['id']}/user-suggestions")
    assert pending.status_code in (200, 501)
    if pending.status_code == 501:
        assert pending.json()["error"]["code"] == "not_supported"


def test_suggestions_name_matching_accounts_without_applying_them(
    client: TestClient, app: Any, db: Session, server_adapter: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = complete_setup(client)
    _person(admin, "alice")
    _source, plan = _server_plan(admin)
    _map(admin, plan["id"], "u2", "create", name="bob")
    monkeypatch.setattr(users, "discover", lambda db, user, source: [
        users.SourceUser("u1", "Alice", "Alice A.", readable={"playlists": "full"}),
        users.SourceUser("u2", "bob", "Bob Builder", is_admin=True)])  # fmt: skip
    r = admin.get(f"{API}/migration/plans/{plan['id']}/user-suggestions")
    assert r.status_code == 200, r.text
    rows = {row["source_user_id"]: row for row in r.json()["items"]}
    assert [s["username"] for s in rows["u1"]["suggestions"]] == ["alice"]
    assert rows["u1"]["suggestions"][0]["reason"] == "same username" and rows["u1"]["mapping"] is None
    assert rows["u1"]["readable"] == {"playlists": "full"}
    assert rows["u2"]["suggestions"] == [] and rows["u2"]["mapping"] == {"action": "create", "user_id": None}
    assert rows["u2"]["is_admin"] is True
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(MigrationUserMapping)) == 1  # nothing was applied


def test_accounts_made_at_approval_are_claimed_through_their_invitation(
    client: TestClient, app: Any, db: Session, server_adapter: None, dispatched: list[Any]
) -> None:
    admin = complete_setup(client)
    _person(admin, "listener")
    listener_id = _user(db, "listener").id
    source, plan = _server_plan(admin)
    _map(admin, plan["id"], "u1", "existing", listener_id, "alice")
    _map(admin, plan["id"], "u2", "create", name="Bob Builder")
    _map(admin, plan["id"], "u3", "exclude", name="carol")
    answers: list[str] = []

    # the preview says what the accounts step would do; writes nothing
    job = admin.post(f"{API}/migration/jobs", json={"plan_id": plan["id"]})
    assert job.status_code == 202, job.text
    job_id = uuid.UUID(job.json()["id"])
    assert engine.run(job_id) == "ready"
    preview = admin.get(f"{API}/migration/jobs/{job_id}/preview")
    answers.append(preview.text)
    line = preview.json()["preview"]["categories"]["users"]
    assert line["details"]["mappings"] == {"existing": 1, "create": 1, "historical": 0, "exclude": 1}
    assert line["details"]["new_accounts"] == 1 and line["unmatched"] == 1  # erin isn't mapped
    assert any("1 new account will be created" in w for w in line["warnings"])
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(User).where(User.is_active.is_(False))) == 0

    # approval creates the account: disabled, no password, no address, a claim invitation bound to it
    approved = admin.post(f"{API}/migration/jobs/{job_id}/approve",
                          json={"preview_fingerprint": preview.json()["fingerprint"]})  # fmt: skip
    assert approved.status_code == 202, approved.text
    db.expire_all()
    row = db.scalar(select(MigrationUserMapping).where(MigrationUserMapping.source_user_id == "u2"))
    assert row is not None and row.user_id is not None and row.invite_id is not None
    account = db.get(User, row.user_id)
    assert account is not None and account.username == "bob.builder" and account.display_name == "Bob Builder"
    assert (account.is_active, account.password_set, account.email, account.email_verified) == (False, False, None,
                                                                                                False)  # fmt: skip
    first_invite = db.get(Invite, row.invite_id)
    assert first_invite is not None and first_invite.user_id == account.id and first_invite.email is None
    assert db.scalar(select(AuditLog).where(AuditLog.action == "migration.account_created")) is not None
    entry = db.scalar(select(MigrationJournalEntry).where(MigrationJournalEntry.target_table == "users"))
    assert entry is not None and entry.target_id == str(account.id) and entry.job_id == job_id
    # nobody can sign in to it yet
    raw = TestClient(app, base_url="http://testserver")
    raw.__enter__()
    assert raw.post(f"{API}/auth/login", json={"username": "bob.builder", "password": "anything-at-all"}
                    ).status_code in (401, 403)  # fmt: skip

    states = admin.get(f"{API}/migration/plans/{plan['id']}/accounts")
    answers.append(states.text)
    by_source = {s["source_user_id"]: s for s in states.json()["items"]}
    assert by_source["u2"]["active"] is False and by_source["u2"]["claimed"] is False
    assert by_source["u2"]["invite"]["status"] == "pending" and by_source["u1"]["invite"] is None
    assert by_source["u1"]["username"] == "listener" and by_source["u3"]["user_id"] is None

    # a claim link: only for accounts the migration made; the token is in that answer only, the old link stops
    claim_url = f"{API}/migration/plans/{plan['id']}/user-mappings/{{}}/claim-link"
    assert admin.post(claim_url.format("u1"), json={}).status_code == 422
    assert admin.post(claim_url.format("nobody"), json={}).status_code == 404
    _person(admin, "helper")
    assert _as(app, "helper").post(claim_url.format("u2"), json={}).status_code == 403
    link = admin.post(claim_url.format("u2"), json={"expires_in_hours": 48})
    assert link.status_code == 200, link.text
    token = link.json()["token"]
    assert link.json()["path"] == f"/register?invite={token}" and link.json()["user_id"] == str(account.id)
    assert token not in admin.get(f"{API}/migration/plans/{plan['id']}/accounts").text
    db.expire_all()
    assert _fresh(db, Invite, first_invite.id).revoked_at is not None

    # registering with it claims the account: the person's username and password; the address isn't verified
    claimer = ApiClient(TestClient(app, base_url="http://testserver").__enter__())
    taken = claimer.post(f"{API}/auth/register", json={"username": "listener", "password": "bobs-own-password-1",
                                                       "invite_token": token})  # fmt: skip
    assert taken.status_code == 409, taken.text
    claimed = claimer.post(f"{API}/auth/register", json={"username": "bobby", "password": "bobs-own-password-1",
                                                         "display_name": "Bobby", "email": "bob@example.org",
                                                         "invite_token": token})  # fmt: skip
    assert claimed.status_code == 201, claimed.text
    assert claimed.json()["user"]["id"] == str(account.id)
    db.expire_all()
    account = _fresh(db, User, account.id)
    assert (account.username, account.display_name, account.email) == ("bobby", "Bobby", "bob@example.org")
    assert account.is_active and account.password_set and account.email_verified is False
    assert db.scalar(select(func.count()).select_from(User).where(User.username == "bobby")) == 1
    assert _fresh(db, Invite, uuid.UUID(link.json()["invite_id"])).used_by_id == account.id
    assert _as(app, "bobby", "bobs-own-password-1").get(f"{API}/auth/me").status_code == 200
    reused = ApiClient(TestClient(app, base_url="http://testserver").__enter__()).post(
        f"{API}/auth/register",
        json={"username": "bobby2", "password": "another-password-12", "invite_token": token},
    )
    assert reused.status_code == 403
    assert admin.post(claim_url.format("u2"), json={}).status_code == 422  # already claimed

    # the run records what each account became; erin, unmapped, waits for a decision
    assert engine.run(job_id) in ("completed", "completed_with_errors")
    db.expire_all()
    source_id = uuid.UUID(source["id"])
    alice = mappings.get(db, source_id, "user", "u1")
    bob = mappings.get(db, source_id, "user", "u2")
    carol = mappings.get(db, source_id, "user", "u3")
    assert alice is not None and alice.dest_id == listener_id and alice.state == "verified"
    assert bob is not None and bob.dest_id == account.id
    assert carol is not None and carol.state == "skipped" and carol.dest_id is None
    queue = admin.get(f"{API}/migration/reviews").json()["items"]
    assert [(i["kind"], i["source_key"]) for i in queue] == [("user_mapping_conflict", "u4")]
    assert queue[0]["payload"]["name"] == "erin" and "correct_mapping" in queue[0]["actions"]

    # correcting it changes the plan's mapping and keeps the decision for the next run
    fixed = admin.post(f"{API}/migration/reviews/{queue[0]['id']}/resolve",
                       json={"action": "correct_mapping", "data": {"action": "existing",
                                                                    "user_id": str(listener_id)}})  # fmt: skip
    assert fixed.status_code == 200, fixed.text
    db.expire_all()
    erin_row = db.scalar(select(MigrationUserMapping).where(MigrationUserMapping.plan_id == uuid.UUID(plan["id"]),
                                                            MigrationUserMapping.source_user_id == "u4"))  # fmt: skip
    assert erin_row is not None and erin_row.action == "existing" and erin_row.user_id == listener_id
    erin = mappings.get(db, source_id, "user", "u4")
    assert erin is not None and erin.decision == "confirmed" and erin.dest_id == listener_id

    # the center's answers never carry the credential
    for url in ("/migration/overview?everyone=true", f"/migration/jobs/{job_id}/metrics",
                f"/migration/plans/{plan['id']}/wizard", f"/migration/plans/{plan['id']}/accounts",
                f"/migration/plans/{plan['id']}/user-mappings", "/migration/reviews?everyone=true"):  # fmt: skip
        answers.append(admin.get(f"{API}{url}").text)
    assert all(SECRET not in text for text in answers)


def test_claim_invitations_sent_to_an_address_verify_only_that_address(
    client: TestClient, app: Any, db: Session, server_adapter: None, dispatched: list[Any]
) -> None:
    admin = complete_setup(client)
    _source, plan = _server_plan(admin)
    _map(admin, plan["id"], "u2", "historical", name="bob")
    plan_row = _fresh(db, MigrationPlan, uuid.UUID(plan["id"]))
    done = accounts.materialize(db, plan_row, _user(db))
    assert [r.source_user_id for r in done] == ["u2"] and done[0].invite_id is None  # a profile until invited
    db.commit()
    link = admin.post(f"{API}/migration/plans/{plan['id']}/user-mappings/u2/claim-link",
                      json={"email": "Bob@Example.org"})  # fmt: skip
    assert link.status_code == 200, link.text
    claimer = ApiClient(TestClient(app, base_url="http://testserver").__enter__())
    wrong = claimer.post(f"{API}/auth/register", json={"username": "bob", "password": "bobs-own-password-1",
                                                       "email": "someone@example.org",
                                                       "invite_token": link.json()["token"]})  # fmt: skip
    assert wrong.status_code == 422
    right = claimer.post(f"{API}/auth/register", json={"username": "bob", "password": "bobs-own-password-1",
                                                       "email": "bob@example.org",
                                                       "invite_token": link.json()["token"]})  # fmt: skip
    assert right.status_code == 201, right.text
    account = _fresh(db, User, done[0].user_id)
    assert account.email == "bob@example.org" and account.email_verified is True and account.is_active


def test_rollback_removes_only_accounts_nobody_claimed(
    client: TestClient, app: Any, db: Session, server_adapter: None, dispatched: list[Any]
) -> None:
    admin_api = complete_setup(client)
    admin = _user(db)
    _source, plan = _server_plan(admin_api)
    _map(admin_api, plan["id"], "u2", "create", name="bob")
    _map(admin_api, plan["id"], "u3", "create", name="carol")
    plan_row = _fresh(db, MigrationPlan, uuid.UUID(plan["id"]))
    job = engine.create_job(db, plan_row, admin)
    job.state = "ready"
    db.flush()
    rows = accounts.materialize(db, plan_row, admin)
    assert len(rows) == 2
    bob = db.get(User, rows[0].user_id)
    carol = db.get(User, rows[1].user_id)
    assert bob is not None and carol is not None
    db.commit()
    from sonara.services import accounts as people

    people.claim_user(db, carol, username="carol", password="carols-own-password-1", display_name=None, email=None,
                      email_verified=False)  # fmt: skip
    db.commit()
    entries = list(db.scalars(select(MigrationJournalEntry).where(MigrationJournalEntry.job_id == job.id)))
    assert len(entries) == 2

    preview = accounts.rollback(db, job, entries, True)
    assert len(preview.reverted) == 1 and len(preview.kept_modified) == 1
    assert any("carol" in note for note in preview.notes)
    assert db.get(User, bob.id) is not None  # a dry run removes nothing

    outcome = accounts.rollback(db, job, entries, False)
    db.commit()
    db.expire_all()
    assert len(outcome.reverted) == 1 and db.get(User, bob.id) is None and db.get(User, carol.id) is not None
    assert db.scalar(select(func.count()).select_from(Invite).where(Invite.user_id == bob.id)) == 0


def test_only_administrators_create_accounts_and_claiming_is_refused_for_accounts_in_use(
    client: TestClient, app: Any, db: Session, server_adapter: None
) -> None:
    from sonara.core.errors import Forbidden, ValidationFailed
    from sonara.services import accounts as people
    from sonara.services import auth

    admin_api = complete_setup(client)
    _person(admin_api, "listener")
    _source, plan = _server_plan(admin_api)
    _map(admin_api, plan["id"], "u2", "create", name="bob")
    plan_row = _fresh(db, MigrationPlan, uuid.UUID(plan["id"]))
    with pytest.raises(Forbidden):
        accounts.materialize(db, plan_row, _user(db, "listener"))
    listener = _user(db, "listener")
    with pytest.raises(ValidationFailed):
        auth.create_claim_invite(db, actor=_user(db), user=listener)  # an account in use
    with pytest.raises(Forbidden):
        people.claim_user(db, listener, username="listener", password="a-new-password-123", display_name=None,
                          email=None, email_verified=True)  # fmt: skip

    # usernames made from other apps' names are valid and free
    assert people.free_username(db, "Ångström Fan!") == "angstrom.fan"
    assert people.free_username(db, "listener") == "listener-2"
    assert people.free_username(db, "!!!").startswith("migrated-")
