"""Insights isn't needed for anything else (spec 58.59): with it turned off, for the server or by the person, plays are
recorded and reach modules and scrobbling accounts, and Statistics, Rewind, Time Machine and Blends go on. With it on, other
services get the same."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core import outbound
from sonara.core.timeutil import utcnow
from sonara.models import BlendEntry, BlendJob, ModuleEventSubscription, User
from sonara.services import hooks
from sonara.services.blend import jobs as blend_jobs
from sonara.services.modules import client as module_client
from tests import blend_helpers as bh
from tests import insights_helpers as ih
from tests import scrobble_helpers as sh
from tests.blend_generation_helpers import generate
from tests.helpers import ApiClient, complete_setup
from tests.insights_automation_helpers import MODULE_ID, install
from tests.timemachine_helpers import run_jobs_inline as summarize

pytestmark = pytest.mark.integration

API = "/api/v1"
Dispatched = list[tuple[str, dict[str, Any]]]


class Outside(sh.FakeServices):
    """The scrobbling services, and a module that listens to plays."""

    def __init__(self) -> None:
        super().__init__()
        self.told: list[dict[str, Any]] = []

    def resolve(self, host: str, port: int, **kwargs: Any) -> list[Any]:
        return super().resolve("nas.lan" if host == "insight" else host, port, **kwargs)

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.headers["host"].split(":")[0] != "insight":
            return super().handle(request)
        assert request.url.path == "/sonara/v1/hooks", request.url
        signed = module_client.signature("s" * 40, request.headers["x-sonara-timestamp"], "POST", request.url.path,
                                         request.content)  # fmt: skip
        assert signed == request.headers["x-sonara-signature"]
        self.told.append(json.loads(request.content))
        return httpx.Response(200, json={"ok": True})


@pytest.fixture
def outside(monkeypatch: pytest.MonkeyPatch) -> Outside:
    services = Outside()
    monkeypatch.setattr(outbound, "resolver", services.resolve)
    monkeypatch.setattr(outbound, "transport", httpx.MockTransport(services.handle))
    hooks.forget_targets()
    return services


@pytest.mark.parametrize("off", ["for the server", "by the person", "not at all"])
def test_everything_else_goes_on(
    off: str, client: TestClient, db: Session, dispatched: Dispatched, outside: Outside
) -> None:
    api: ApiClient = complete_setup(client)
    ana = db.scalars(select(User).where(User.username == "admin")).one()
    if off == "for the server":
        ih.set_settings(db, enabled=False)
    elif off == "by the person":
        ih.set_preferences(db, ana, enabled=False)
    status = api.get(f"{API}/insights/status").status_code
    assert status == (200 if off == "not at all" else 409)

    # a module for other statistics, a scrobbling account
    install(db, granted=("events:subscribe", "playback:read"))
    db.add(ModuleEventSubscription(module_id=MODULE_ID, event_type="playback.completed"))
    db.commit()
    hooks.forget_targets()
    hooks.set_sharing(db, ana, True)
    db.commit()
    r = api.post(f"{API}/scrobbling/listenbrainz", json={"token": "token-of-ana"})
    assert r.status_code == 201, r.text
    sh.earlier(db, ana, dispatched, outside)

    song = bh.song(db, "Roads", artist="Portishead", genres=["Trip hop"])
    began = datetime.now(UTC) - timedelta(minutes=4)
    r = api.post(f"{API}/playback/events", json={"client_event_id": "one", "track_id": str(song.id), "final": True,
                                                 "started_at": began.isoformat(), "played_ms": 200_000})  # fmt: skip
    assert r.status_code == 200 and r.json()["counted"], r.text
    sh.work(dispatched)
    for name, kwargs in [t for t in dispatched if t[0] == "hooks.deliver"]:
        assert hooks.deliver(uuid.UUID(kwargs["delivery_id"])) == "delivered", name
    assert outside.titles() == ["Roads"]
    (told,) = outside.told
    assert told["type"] == "playback.completed" and told["payload"]["track_id"] == str(song.id)

    # Sonara's own pages: one play, the same everywhere
    assert api.get(f"{API}/statistics/overview", params={"range": "30d"}).json()["plays"] == 1
    rewind = api.get(f"{API}/rewind/{began.year}").json()
    assert rewind["totals"]["plays"] == 1, rewind
    month = api.get(f"{API}/timemachine/periods/statistics", params={"period": f"month:{began:%Y-%m}"}).json()
    assert month["totals"]["plays"] == 1

    # a Blend from both people's plays
    ben = bh.make_user(db, "ben")
    ours = [bh.song(db, f"Song {n}", artist=f"Band {n % 4}", genres=["Trip hop"]) for n in range(16)]
    for person in (ana, ben):
        for at, track in enumerate(ours):
            bh.plays(db, person, track, 4, days_ago=3 + at)
    blend = bh.make_blend(db, ana, ben, settings={"rules": {"length": {"unit": "tracks", "value": 10}}})
    summarize(dispatched)
    job = generate(db, blend, dispatched)
    assert job.waiting_for == "profiles"  # what each of them likes is worked out first
    db.execute(update(BlendJob).where(BlendJob.id == job.id).values(next_attempt_at=utcnow()))
    blend_jobs.reconcile(db)
    db.commit()
    bh.run_jobs_inline(dispatched)
    db.refresh(job)
    assert job.status == "completed", (job.waiting_for, job.error)
    db.refresh(blend)
    made = db.scalars(select(BlendEntry).where(BlendEntry.snapshot_id == blend.current_snapshot_id)).all()
    assert {e.track_id for e in made} <= {t.id for t in (*ours, song)} and len(made) >= 8
