"""Phase 43: parts of a compilation stream like every other song. Their traffic counts and is limited, and their plays say
what was sent, on the website and in Subsonic apps (a stream, a download and a live transcode)."""

from __future__ import annotations

import shutil
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import ListeningEvent, Track
from sonara.services.library import transcode
from sonara.services.storage import enforce
from tests.integration.play_helpers import event_of, send
from tests.integration.subsonic_helpers import Library, Subsonic, make_account

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg is not installed"),
]
API = "/api/v1"
Caller = Callable[[], httpx.Response]


@pytest.fixture(autouse=True)
def _fresh() -> Iterator[None]:
    enforce.invalidate()
    yield
    enforce.invalidate()
    transcode.clear()  # the cut parts are in the cache the whole session shares


@pytest.fixture
def rest(client: Any, subsonic_library: Library, db: Session) -> Subsonic:
    return Subsonic(client, make_account(db, "fan"))


@pytest.fixture
def callers(subsonic_library: Library, rest: Subsonic) -> dict[str, Caller]:
    """Everything that sends a part, by name."""
    part = {"id": str(subsonic_library.virtual)}
    return {
        "the website": lambda: subsonic_library.admin.get(f"{API}/tracks/{subsonic_library.virtual}/stream"),
        "an app's stream": lambda: rest.request("stream", part, fmt=None),
        "an app's download": lambda: rest.request("download", part, fmt=None),
        "an app's live transcode": lambda: rest.request("stream", {**part, "timeOffset": "0.5"}, fmt=None),
    }


def _allowance(lib: Library, bytes_: int) -> Callable[[], int]:
    """An allowance over everything Sonara sends; returns a function reading what was used of it."""
    r = lib.admin.post(f"{API}/storage/allowances", json={"name": "Daily", "scope": "installation", "period": "day",
                                                          "deliveries": "all", "traffic_class": "all",
                                                          "transfer_bytes": bytes_, "actions": []})  # fmt: skip
    assert r.status_code == 201, r.text
    enforce.invalidate()
    url = f"{API}/storage/allowances/{r.json()['id']}/usage"

    def used() -> int:
        items = lib.admin.get(url).json()["items"]
        return int(items[0]["used_bytes"]) if items else 0

    return used


@pytest.mark.parametrize("caller", ["the website", "an app's stream", "an app's download", "an app's live transcode"])  # fmt: skip
def test_the_traffic_of_a_part_counts_and_is_limited(
    subsonic_library: Library, callers: dict[str, Caller], caller: str
) -> None:
    call = callers[caller]
    first = call()
    assert first.status_code == 200
    size = len(first.content)
    assert size > 1000
    used = _allowance(subsonic_library, size + size // 2)
    assert len(call().content) == size
    assert used() == size
    assert len(call().content) <= size // 2 + 1  # cut where the allowance ends
    refused = call()
    if caller == "the website":
        assert refused.status_code == 403 and refused.json()["error"]["code"] == "quota_exhausted"
    else:
        assert "<error" in refused.text


@pytest.mark.parametrize("caller", ["the website", "an app's stream", "an app's live transcode"])
def test_a_play_of_a_part_says_what_was_sent(
    client: Any,
    subsonic_library: Library,
    rest: Subsonic,
    callers: dict[str, Caller],
    db: Session,
    caller: str,
) -> None:
    lib = subsonic_library
    assert callers[caller]().status_code == 200
    part, original = str(lib.virtual), db.get(Track, lib.tracks["Charlie"])
    assert original is not None
    if caller == "the website":
        send(lib.admin, part, "p1", utcnow(), 800)
        event = event_of(db, "p1")
    else:
        Subsonic(client, make_account(db, "other")).ok("scrobble", {"id": part})
        rest.ok("scrobble", {"id": part})
        other, event = db.scalars(select(ListeningEvent).order_by(ListeningEvent.id))
        assert other.delivered is None  # what someone else was sent says nothing about this play
    sent = event.delivered
    assert sent is not None
    assert sent["audio_file_id"] == str(original.primary_audio_file_id)
    assert (sent["codec"], sent["lossless"]) == ("mp3", False)
