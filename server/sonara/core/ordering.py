"""Fractional index keys for cheap reordering.

Keys are base-62 strings that sort lexicographically (byte order, i.e. ``COLLATE "C"``). A key can
always be generated between any two keys, so moving an item updates one row. Appending stays short
(``a0``, ``a1``, … ``az``, ``b00`` …) thanks to a variable-length integer head; this is the scheme
popularized by Figma and the ``fractional-indexing`` library.
"""

from __future__ import annotations

DIGITS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
_INDEX = {ch: i for i, ch in enumerate(DIGITS)}
_SMALLEST_INTEGER = "A" + "0" * 26


class OrderKeyError(ValueError):
    pass


def _midpoint(a: str, b: str | None) -> str:
    """Return a fraction string strictly between ``a`` and ``b`` (``b`` None = +infinity)."""
    if b is not None and a >= b:
        raise OrderKeyError(f"{a!r} >= {b!r}")
    if a.endswith("0") or (b is not None and b.endswith("0")):
        raise OrderKeyError("fractional part has a trailing zero")
    if b is not None:
        n = 0
        while n < len(b) and (a[n] if n < len(a) else "0") == b[n]:
            n += 1
        if n > 0:
            return b[:n] + _midpoint(a[n:], b[n:])
    digit_a = _INDEX[a[0]] if a else 0
    digit_b = _INDEX[b[0]] if b is not None else len(DIGITS)
    if digit_b - digit_a > 1:
        return DIGITS[(digit_a + digit_b) // 2]
    if b is not None and len(b) > 1:
        return b[0]
    return DIGITS[digit_a] + _midpoint(a[1:], None)


def _integer_length(head: str) -> int:
    if "a" <= head <= "z":
        return ord(head) - ord("a") + 2
    if "A" <= head <= "Z":
        return ord("Z") - ord(head) + 2
    raise OrderKeyError(f"invalid order key head {head!r}")


def _split(key: str) -> tuple[str, str]:
    if not key:
        raise OrderKeyError("empty order key")
    length = _integer_length(key[0])
    if length > len(key):
        raise OrderKeyError(f"invalid order key {key!r}")
    integer, fraction = key[:length], key[length:]
    if fraction.endswith("0"):
        raise OrderKeyError(f"invalid order key {key!r}")
    return integer, fraction


def validate(key: str) -> None:
    if key == _SMALLEST_INTEGER:
        raise OrderKeyError("reserved order key")
    integer, _ = _split(key)
    if any(ch not in _INDEX for ch in key[1:]) or not integer:
        raise OrderKeyError(f"invalid order key {key!r}")


def _increment(integer: str) -> str | None:
    head, digits = integer[0], list(integer[1:])
    for i in range(len(digits) - 1, -1, -1):
        value = _INDEX[digits[i]] + 1
        if value < len(DIGITS):
            digits[i] = DIGITS[value]
            return head + "".join(digits)
        digits[i] = "0"
    if head == "Z":
        return "a0"
    if head == "z":
        return None
    new_head = chr(ord(head) + 1)
    if new_head > "a":
        digits.append("0")
    else:
        digits.pop()
    return new_head + "".join(digits)


def _decrement(integer: str) -> str | None:
    head, digits = integer[0], list(integer[1:])
    for i in range(len(digits) - 1, -1, -1):
        value = _INDEX[digits[i]] - 1
        if value >= 0:
            digits[i] = DIGITS[value]
            return head + "".join(digits)
        digits[i] = DIGITS[-1]
    if head == "a":
        return "Z" + DIGITS[-1]
    if head == "A":
        return None
    new_head = chr(ord(head) - 1)
    if new_head < "Z":
        digits.append(DIGITS[-1])
    else:
        digits.pop()
    return new_head + "".join(digits)


def key_between(a: str | None, b: str | None) -> str:
    """Generate a key strictly between ``a`` and ``b`` (either may be None for an open end)."""
    if a is not None:
        validate(a)
    if b is not None:
        validate(b)
    if a is not None and b is not None and a >= b:
        raise OrderKeyError(f"{a!r} >= {b!r}")
    if a is None and b is None:
        return "a0"
    if a is None:
        assert b is not None
        integer_b, fraction_b = _split(b)
        if integer_b == _SMALLEST_INTEGER:
            return integer_b + _midpoint("", fraction_b)
        if integer_b < b:
            return integer_b
        lower = _decrement(integer_b)
        if lower is None:
            raise OrderKeyError("cannot decrement any more")
        return lower
    if b is None:
        integer_a, fraction_a = _split(a)
        higher = _increment(integer_a)
        return integer_a + _midpoint(fraction_a, None) if higher is None else higher
    integer_a, fraction_a = _split(a)
    integer_b, fraction_b = _split(b)
    if integer_a == integer_b:
        return integer_a + _midpoint(fraction_a, fraction_b)
    higher = _increment(integer_a)
    if higher is None:
        raise OrderKeyError("cannot increment any more")
    if higher < b:
        return higher
    return integer_a + _midpoint(fraction_a, None)


def keys_after(a: str | None, count: int, before: str | None = None) -> list[str]:
    """``count`` ascending keys after ``a`` (and before ``before`` if given)."""
    keys: list[str] = []
    if before is None:
        current = a
        for _ in range(count):
            current = key_between(current, None)
            keys.append(current)
        return keys

    # Bounded on both sides: bisect recursively to keep keys short.
    def fill(low: str | None, high: str | None, n: int) -> None:
        if n <= 0:
            return
        mid = key_between(low, high)
        left = (n - 1) // 2
        fill(low, mid, left)
        keys.append(mid)
        fill(mid, high, n - 1 - left)

    fill(a, before, count)
    return keys
