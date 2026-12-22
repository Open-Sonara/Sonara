"""Lights with the live hub and the stored analysis together: live frames first, the stored analysis once they stop, the lamps put back when the player goes."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.orm import Session

from sonara.services.quality import decoding
from sonara.services.visualizer import envelope
from sonara.services.visualizer.lights import runtime, session
from tests import lights_fakes as fakes
from tests import visualizer_helpers as v
from tests import visualizer_sound as sounds
from tests.helpers import ApiClient
from tests.lights_fakes import Net, wait_for
from tests.visualizer_files import recorded
from tests.visualizer_live_helpers import FakeSource

LIGHTS = f"{v.API}/lights"

# The stored analysis decodes the track, which takes FFmpeg.
pytestmark = pytest.mark.skipif(not decoding.available(), reason="FFmpeg isn't installed")


@pytest.fixture(autouse=True)
def _cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(envelope, "cache_dir", lambda: tmp_path / "envelopes")
    monkeypatch.setattr(session, "GONE_S", 2.0)
    monkeypatch.setattr(session, "CHECK_S", 0.5)


def test_live_then_stored_then_gone(
    app: Any, api: ApiClient, db: Session, lights_net: Net, music_dir: Path
) -> None:
    ana = v.make_user(db, "ana")
    as_ana = v.as_user(app, "ana")
    device = v.make_device(db, ana, "Kitchen")
    v.set_settings(db, lights_enabled=True)
    strip = fakes.Wled((30,))
    ip = lights_net.add(strip)
    made = api.post(f"{LIGHTS}/devices", json={"name": "Shelf", "kind": "wled", "address": ip, "allowed": "everyone",
                                               "zones": [{"id": "z1", "name": "All", "targets": ["seg:0"]}]})  # fmt: skip
    assert made.status_code == 201, made.text
    track = recorded(db, music_dir, "Loop", sounds.four_on_the_floor(124, 30).samples)
    try:
        source = FakeSource(ana.id, device.id)
        source.state(track.id, position=1.0, duration=30)
        source.palette(["#1f7a6d", "#e0a030"])
        sending = threading.Event()
        sending.set()
        over = threading.Event()

        def frames() -> None:
            n = 0
            while not over.is_set():
                if sending.is_set():
                    n += 1
                    source.frame(
                        position=1 + n / 15, bass=0.9 if n % 8 < 2 else 0.2, energy=0.6, beats=n // 8
                    )
                time.sleep(1 / 15)

        thread = threading.Thread(target=frames, daemon=True)
        thread.start()
        on = as_ana.put(f"{LIGHTS}/session", json={"device_id": str(device.id)})
        assert on.status_code == 200, on.text
        wait_for(lambda: (runtime.current(ana.id) or {}).get("basis") == "live", 10)
        wait_for(lambda: len(strip.shown) > 30, 10)
        print("live ok", (runtime.current(ana.id) or {}))

        sending.clear()  # the page is hidden: no frames, only where it is
        source.state(track.id, position=5.0, duration=30)
        wait_for(
            lambda: envelope.run()["ready"] == 1 or (runtime.current(ana.id) or {}).get("basis") == "stored",
            20,
        )
        wait_for(lambda: (runtime.current(ana.id) or {}).get("basis") == "stored", 20)
        shown = len(strip.shown)
        wait_for(lambda: len(strip.shown) > shown + 20, 10)
        print("stored ok", (runtime.current(ana.id) or {}))

        source.gone()
        wait_for(lambda: runtime.current(ana.id) is None, 20)
        print("ended", runtime.ended(ana.id))
        assert (runtime.ended(ana.id) or {})["reason"] == "player_gone"
        wait_for(lambda: not strip.live, 5)
    finally:
        over.set()
        runtime.finish()
