"""Phase 39 (Subsonic apps): live transcodes from an offset hold slots of their own pool, at most two per person (a
newer pipe ends the oldest), and a full pool refuses at once."""

from __future__ import annotations

import threading
import uuid

import pytest

from sonara.core.errors import ServiceUnavailable
from sonara.services.library import transcode
from sonara.services.subsonic import media


class _Proc:
    def __init__(self) -> None:
        self.killed = False

    def poll(self) -> int | None:
        return 0 if self.killed else None

    def kill(self) -> None:
        self.killed = True


def test_live_pipes_per_person_and_their_own_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = threading.BoundedSemaphore(3)
    monkeypatch.setattr(transcode, "_live_slots", pool)
    monkeypatch.setattr(transcode, "acquire_slot", lambda timeout=0: pool.acquire(timeout=0))
    website = transcode._transcode_slots()
    website_free = website._value  # type: ignore[attr-defined]
    me, other = uuid.uuid4(), uuid.uuid4()
    first, second = media._Cleanup(None, me), media._Cleanup(None, me)
    media._claim(first)
    media._claim(second)
    first.proc = _Proc()  # type: ignore[assignment]
    third = media._Cleanup(None, me)
    media._claim(third)  # a third pipe of the same person: the oldest ends and gives its slot back
    assert first.stopped and first.proc.killed  # type: ignore[union-attr]
    assert not second.stopped and media._pipes[me] == [second, third]
    theirs = media._Cleanup(None, other)
    media._claim(theirs)  # the pool (3) is now full: second, third, theirs
    late = media._Cleanup(None, uuid.uuid4())
    with pytest.raises(ServiceUnavailable):
        media._claim(late)
    assert late.user_id not in media._pipes and not late.slot
    assert website._value == website_free  # type: ignore[attr-defined]  # the website's transcodes untouched
    for cleanup in (second, third, theirs):
        cleanup()
        cleanup()  # once only
    assert me not in media._pipes and other not in media._pipes
    assert pool._value == 3  # type: ignore[attr-defined]


def test_live_slot_count() -> None:
    assert transcode.live_slot_count() >= 4
