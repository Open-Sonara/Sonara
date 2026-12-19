"""Phase 43: findings of the security review about what one may ask and what others can learn from it. What somebody listens to
and what they deleted of it is nobody else's business, an administrator's neither, and one person's questions don't keep
everybody else waiting."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    ListeningEvent,
    VaultDeletionRecord,
)
from tests import insights_helpers as h
from tests.helpers import ApiClient, complete_setup, login
from tests.integration.recycle_helpers import journal as journal
from tests.vault_helpers import builtin_destination
from tests.vault_helpers import vault_dir as vault_dir

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("journal")]

API = "/api/v1"


@pytest.fixture
def people(client: TestClient, app: Any, db: Session) -> dict[str, Any]:
    admin = complete_setup(client)
    ana = h.make_user(db, "ana")
    today = utcnow().date()
    track = h.song(db, "Alpha", artist="One")
    h.days(db, ana, {today - timedelta(days=n): 3 for n in (1, 2, 5)}, track=track)
    db.commit()
    return {"admin": admin, "ana": ana, "track": track, "api": login(TestClient(app), "ana", h.PASSWORD)}


def _delete_some(api: ApiClient, **chosen: Any) -> int:
    """Delete chosen plays; how many there were."""
    found = api.get(f"{API}/me/history/preview", params=chosen)
    assert found.status_code == 200, found.text
    events = int(found.json()["events"])
    done = api.delete(f"{API}/me/history", params={**chosen, "confirm": events})
    assert done.status_code == 200, done.text
    return events


# --- what somebody deleted --------------------------------------------------------------------------------------------------


def test_administrators_dont_see_what_somebody_deleted(people: dict[str, Any], db: Session) -> None:
    """The record of chosen plays names the recordings, the artists, the devices and the times: what a restore needs, and
    what the person wanted gone."""
    track = people["track"]
    artist = track.artist_links[0].artist_id
    since = (utcnow() - timedelta(days=3)).replace(microsecond=0)
    assert (
        _delete_some(people["api"], tracks=str(track.id), artists=str(artist), since=since.isoformat()) == 6
    )
    kept = db.scalars(
        select(VaultDeletionRecord).where(VaultDeletionRecord.kind == "listening_selection")
    ).one()
    assert {"tracks", "artists", "ids", "plays", "since"} <= set(kept.subject)  # what it is there for

    [shown] = people["admin"].get(f"{API}/vault/deletion-records").json()["items"]
    assert shown["kind"] == "listening_selection"
    assert set(shown["subject"]) == {"user_id", "before"}
    page = people["admin"].get(f"{API}/vault/privacy", params={"user_id": str(people["ana"].id)}).json()
    assert page["deletions"][0]["since"] is None
    own = people["api"].get(f"{API}/vault/privacy").json()
    assert own["deletions"][0]["since"] is not None


def test_a_long_record_comes_back_from_a_destination(
    people: dict[str, Any], db: Session, vault_dir: Path
) -> None:
    """Somebody deletes 20,000 plays they had imported. The server is lost, with the journal: the record on the destination is
    all that says these plays are gone."""
    from sonara.services.insights import selection as selections
    from sonara.services.vault import deletions

    builtin_destination(db)
    ana = people["ana"]
    start = datetime(2015, 1, 1, tzinfo=UTC)
    chosen = selections.Chosen(user_id=ana.id, until=utcnow())
    plays = [
        (start + timedelta(minutes=5 * n), f"{kind}:{n}") for n in range(20_000) for kind in ("t", "s", "x")
    ]
    subject = chosen.subject(before=utcnow(), sealed_before=None, complete=True, plays=plays,
                             ids=[uuid.UUID(int=n) for n in range(20_000)])  # fmt: skip
    record = deletions.record(db, kind="listening_selection", subject=subject, actor_id=ana.id)
    db.commit()
    assert deletions.mirror_pending()["written"] == 1
    assert [d["id"] for d in deletions._destination_documents(db, set())] == [str(record.id)]


def test_names_of_apps_that_look_like_paths(people: dict[str, Any], db: Session) -> None:
    """The record holds nothing that looks like a path of the server. No app and no device is called like one; an app of
    somebody's with a slash in its name is deleted like any other."""
    api, ana = people["api"], people["ana"]
    for chosen in (
        {"clients": "/x"},
        {"devices": "c:/x"},
        {"devices": "d:/x"},
        {"clients": ["web", "c:\\x"]},
    ):
        answer = api.delete(f"{API}/me/history", params={**chosen, "confirm": 0})
        assert answer.status_code == 422, answer.text
    first = db.scalars(select(ListeningEvent).where(ListeningEvent.user_id == ana.id)).first()
    assert first is not None
    first.client = "subsonic:My/App"
    db.commit()
    assert _delete_some(api, devices="l:/mnt/radio") == 0
    assert _delete_some(api, clients="subsonic:My/App") == 1
