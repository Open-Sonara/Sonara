"""What a process loaded at its start isn't looked through for garbage again (``core/garbage.py``)."""

from __future__ import annotations

import gc

import pytest

from sonara.core import garbage


def test_what_is_loaded_is_set_aside_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(garbage, "_settled", False)
    before = gc.get_freeze_count()
    try:
        garbage.settle()
        settled = gc.get_freeze_count()
        assert settled > before + 10_000
        later = [[n] for n in range(1000)]  # what comes after the start is collected as ever
        garbage.settle()
        assert gc.get_freeze_count() <= settled and gc.is_tracked(later[0])
    finally:
        gc.unfreeze()


def test_the_worker_settles_before_it_makes_its_pool() -> None:
    from celery.signals import worker_init

    from sonara.worker import app

    assert any(receiver() is app._settle for _, receiver in worker_init.receivers if callable(receiver))
