"""Last.fm's error 33 (since 1 December 2026 the API key's owner needs Last.fm Pro for tag lookups; decisions §19):
the provider stops asking for a day without a request, says why in a notice, and starts again once the pause ends or
a request works. No database, no real requests."""

from __future__ import annotations

from collections.abc import Iterator

import httpx
import pytest

from sonara.core.redis import get_redis
from sonara.providers.metadata import lastfm

KEY = "a" * 32


class Fake:
    def __init__(self) -> None:
        self.calls = 0
        self.error: int | None = 33

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        if self.error is not None:
            return httpx.Response(403, json={"error": self.error, "message": "Pro required"})
        return httpx.Response(200, json={"toptags": {"tag": [{"name": "trip hop", "count": 100}]}})


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[Fake]:
    stub = Fake()
    monkeypatch.setattr(lastfm, "transport", httpx.MockTransport(stub.handler))
    monkeypatch.setattr(lastfm, "MIN_INTERVAL_MS", 0)
    monkeypatch.setattr("sonara.providers.metadata.lastfm.time.sleep", lambda _s: None)
    get_redis().delete("lastfm:pro_required")
    yield stub
    get_redis().delete("lastfm:pro_required")


def test_error_33_pauses_lookups_for_a_day_without_another_request(fake: Fake) -> None:
    assert lastfm.status_notice() is None
    with pytest.raises(lastfm.ProRequired) as caught:
        lastfm.top_tags("Portishead", "Roads", KEY)
    assert isinstance(caught.value, lastfm.Unavailable)  # every caller that handles Unavailable handles it
    assert str(caught.value) == lastfm.PRO_REQUIRED_MESSAGE
    assert fake.calls == 1 and lastfm.pro_required() is True
    ttl = get_redis().ttl("lastfm:pro_required")
    assert 0 < ttl <= lastfm.PRO_PAUSE_S == 24 * 3600

    # the next lookup (tags, Discover's Last.fm source) raises at once: no request for the rest of the day
    with pytest.raises(lastfm.ProRequired):
        lastfm._get({"method": "track.gettoptags", "artist": "Air", "track": "Alone in Kyoto"}, KEY)
    assert fake.calls == 1

    notice = lastfm.status_notice()
    assert notice is not None and notice.startswith(lastfm.PRO_REQUIRED_MESSAGE)
    assert "Last.fm Pro" in notice and "1 December 2026" in notice and KEY not in notice

    # the pause ends (or a request worked again): lookups go on
    lastfm.clear_pro_required()
    fake.error = None
    assert lastfm.status_notice() is None
    tags, scope = lastfm.top_tags("Portishead", "Roads", KEY)
    assert scope == "track" and tags[0].name == "trip hop" and fake.calls == 2


def test_other_errors_keep_their_meaning(fake: Fake) -> None:
    fake.error = 10
    with pytest.raises(lastfm.LastfmError) as caught:
        lastfm.top_tags("Air", "Venus", KEY)
    assert not isinstance(caught.value, lastfm.Unavailable)
    assert lastfm.pro_required() is False
    fake.error = 6  # not found: no tags, not an error
    assert lastfm._get({"method": "track.gettoptags", "artist": "x", "track": "y"}, KEY) == {}
    assert lastfm.error_code({"error": "33"}) == 33 and lastfm.error_code({"toptags": {}}) is None
