from __future__ import annotations

import random

import pytest

from sonara.core.ordering import OrderKeyError, key_between, keys_after, validate


def test_basic_sequence() -> None:
    assert key_between(None, None) == "a0"
    assert key_between("a0", None) == "a1"
    assert key_between(None, "a0") == "Zz"
    assert key_between("a0", "a1") == "a0V"
    assert key_between("az", None) == "b00"


def test_appends_stay_short() -> None:
    keys = keys_after(None, 10_000)
    assert keys == sorted(keys)
    assert len(set(keys)) == 10_000
    assert max(len(k) for k in keys) <= 4


def test_bounded_bulk_insert_is_ordered_and_between() -> None:
    keys = keys_after("a0", 500, before="a1")
    assert keys == sorted(keys)
    assert all("a0" < k < "a1" for k in keys)
    assert len(set(keys)) == 500
    assert max(len(k) for k in keys) <= 6


def test_random_insertions_preserve_order() -> None:
    rng = random.Random(1234)
    keys = ["a0"]
    for _ in range(2000):
        i = rng.randrange(len(keys) + 1)
        low = keys[i - 1] if i > 0 else None
        high = keys[i] if i < len(keys) else None
        new = key_between(low, high)
        if low is not None:
            assert low < new
        if high is not None:
            assert new < high
        keys.insert(i, new)
    assert keys == sorted(keys)


@pytest.mark.parametrize("bad", ["", "a", "a00", "!x", "A00000000000000000000000000"])
def test_invalid_keys(bad: str) -> None:
    with pytest.raises(OrderKeyError):
        validate(bad)


def test_reversed_bounds_rejected() -> None:
    with pytest.raises(OrderKeyError):
        key_between("a1", "a0")
