"""Fixtures for integration tests that need a fake acquisition provider and a managed library."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import LibraryScan, User
from sonara.providers.acquisition import registry
from sonara.services.library import scanner
from tests.audio import make_mp3
from tests.helpers import ApiClient, complete_setup
from tests.integration.fakes import FakeProvider
from tests.integration.play_helpers import Clock
from tests.integration.subsonic_helpers import subsonic_library  # noqa: F401 - Phase 39 (Subsonic apps)


@pytest.fixture
def fake() -> Iterator[FakeProvider]:
    provider = FakeProvider()
    registry.reset()
    registry.register(provider)
    yield provider
    registry.reset()


@pytest.fixture
def setup(client: TestClient, music_dir: Path, db: Session, fake: FakeProvider) -> dict[str, Any]:
    managed = music_dir / "Managed"
    existing = music_dir / "Existing"
    make_mp3(existing / "m83.mp3", title="Midnight City", artist="M83", album="Hurry Up", seconds=200)
    admin = complete_setup(client)
    assert (
        admin.post(
            "/api/v1/library/roots", json={"name": "Existing", "path": str(existing), "read_only": True}
        ).status_code
        == 201
    )
    r = admin.post(
        "/api/v1/library/roots",
        json={"name": "Managed", "path": str(managed), "managed": True, "create": True},
    )
    assert r.status_code == 201, r.text
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        scanner.run_scan(scan_id)
    return {"admin": admin, "managed": managed}


# --- Phase 43: recorded plays (helpers in play_helpers.py) --------------------------------------------------------


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    """The time playback reports are taken at."""
    from sonara.services import playback

    clock = Clock()
    monkeypatch.setattr(playback, "utcnow", clock)
    return clock


@pytest.fixture
def api(client: TestClient) -> ApiClient:
    """Signed in as the administrator of a server without music."""
    return complete_setup(client)


@pytest.fixture
def me(api: ApiClient, db: Session) -> User:
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None
    return user
