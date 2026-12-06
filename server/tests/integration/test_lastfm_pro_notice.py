"""Last.fm's error 33 end to end (decisions §19): since 1 December 2026 the API key's owner needs Last.fm Pro for tag
lookups. The enrichment run stops for the day without marking any track as failed, Settings → Integrations → API keys
says why, and lookups go on once the pause is lifted."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import TrackEnrichment
from sonara.providers.metadata import lastfm
from sonara.services.metadata import enrichment
from tests.helpers import ApiClient
from tests.integration.test_enrichment import FakeLastfm, fake_lastfm, fake_mb, lib  # noqa: F401 - fixtures

pytestmark = pytest.mark.integration


def test_error_33_pauses_tag_lookups_and_the_api_keys_page_says_why(
    lib: ApiClient,  # noqa: F811
    db: Session,
    fake_lastfm: FakeLastfm,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = lib.get("/api/v1/settings/library").json()
    settings["enrichment"]["providers"] = ["embedded", "lastfm"]
    assert lib.put("/api/v1/settings/library", json=settings).status_code == 200
    calls: list[str] = []

    def pro_only(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.params["method"])
        return httpx.Response(403, json={"error": 33, "message": "Last.fm Pro required"})

    monkeypatch.setattr(lastfm, "transport", httpx.MockTransport(pro_only))
    assert enrichment.run_pending() == {"lastfm_pro_required": 1}
    assert len(calls) == 1  # the first answer stops the run
    db.expire_all()
    states = list(db.scalars(select(TrackEnrichment).where(TrackEnrichment.provider == "lastfm")))
    assert all(s.status != "error" and s.attempts == 0 for s in states)  # no track is marked as failed

    def service(listing: dict[str, Any], service_id: str) -> dict[str, Any]:
        return next(s for s in listing["services"] if s["id"] == service_id)

    listing = lib.get("/api/v1/settings/service-keys").json()
    notice = service(listing, "lastfm")["notice"]
    assert notice.startswith(lastfm.PRO_REQUIRED_MESSAGE) and "a" * 32 not in notice
    assert all(s["notice"] is None for s in listing["services"] if s["id"] != "lastfm")

    # for the rest of the day nobody asks Last.fm
    assert enrichment.run_pending() == {"lastfm_pro_required": 1}
    assert len(calls) == 1

    # the pause is lifted (a day later, or a request worked again): lookups go on
    lastfm.clear_pro_required()
    monkeypatch.setattr(lastfm, "transport", httpx.MockTransport(fake_lastfm.handler))
    assert enrichment.run_pending()["lastfm_matched"] == 3
    assert service(lib.get("/api/v1/settings/service-keys").json(), "lastfm")["notice"] is None
