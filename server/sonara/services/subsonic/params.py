"""Request parameters: the query string merged with a form body (``formPost``; the body wins for a name it carries).

Subsonic parameter names are case-sensitive. Repeatable parameters (``id``, ``songId``, ``songIdToAdd``,
``songIndexToRemove``, ``albumId``, ``artistId``) are read with :meth:`Params.list`.
"""

from __future__ import annotations

import builtins
import re
from collections.abc import Iterable

from sonara.services.subsonic.errors import invalid, missing

_INT = re.compile(r"^[+-]?\d{1,18}$")
MAX_VALUES = 5000  # values of one repeatable parameter (the play queue keeps 2000; this bounds a call's work)
_TRUE = frozenset({"true", "1"})
_FALSE = frozenset({"false", "0"})


class Params:
    def __init__(
        self,
        query: Iterable[tuple[builtins.str, builtins.str]],
        body: Iterable[tuple[builtins.str, builtins.str]] = (),
    ) -> None:
        merged: dict[builtins.str, builtins.list[builtins.str]] = {}
        for name, value in query:
            merged.setdefault(name, []).append(value)
        from_body: dict[builtins.str, builtins.list[builtins.str]] = {}
        for name, value in body:
            from_body.setdefault(name, []).append(value)
        merged.update(from_body)  # the body wins for every name it carries
        self._values = merged

    def has(self, name: builtins.str) -> builtins.bool:
        """The parameter is present with a non-empty value."""
        return any(v != "" for v in self._values.get(name, ()))

    def names(self) -> builtins.set[builtins.str]:
        return set(self._values)

    def str(self, name: builtins.str, default: builtins.str | None = None) -> builtins.str | None:
        """The first value as sent (an empty string when sent empty), else ``default``."""
        values = self._values.get(name)
        return values[0] if values else default

    def required(self, name: builtins.str) -> builtins.str:
        """The first value; missing or empty → code 10 ``Required parameter is missing: <name>``."""
        value = self.str(name)
        if value is None or value == "":
            raise missing(name)
        return value

    def int(
        self,
        name: builtins.str,
        default: builtins.int | None = None,
        *,
        min: builtins.int | None = None,
        max: builtins.int | None = None,
    ) -> builtins.int | None:
        """A whole number clamped to ``min``/``max`` (apps ask for more than the protocol's maximum: they get the
        maximum). Missing or empty → ``default``; not a whole number → code 10."""
        raw = self.str(name)
        if raw is None or raw.strip() == "":
            return default
        if not _INT.match(raw.strip()):
            raise invalid(name, "must be a whole number")
        value = builtins.int(raw.strip())
        if min is not None and value < min:
            value = min
        if max is not None and value > max:
            value = max
        return value

    def required_int(
        self,
        name: builtins.str,
        *,
        min: builtins.int | None = None,
        max: builtins.int | None = None,
    ) -> builtins.int:
        value = self.int(name, None, min=min, max=max)
        if value is None:
            raise missing(name)
        return value

    def bool(self, name: builtins.str, default: builtins.bool = False) -> builtins.bool:
        """``true``/``false``/``1``/``0`` (any case). Missing or empty → ``default``; anything else → code 10."""
        raw = self.str(name)
        if raw is None or raw.strip() == "":
            return default
        folded = raw.strip().lower()
        if folded in _TRUE:
            return True
        if folded in _FALSE:
            return False
        raise invalid(name, "must be true or false")

    def list(self, name: builtins.str) -> builtins.list[builtins.str]:
        """Every value of a repeatable parameter, in order, without empty values; more than :data:`MAX_VALUES` →
        code 10."""
        values = [v for v in self._values.get(name, ()) if v != ""]
        if len(values) > MAX_VALUES:
            raise invalid(name, f"can be sent at most {MAX_VALUES} times")
        return values

    def int_list(self, name: builtins.str) -> builtins.list[builtins.int]:
        """Every value of a repeatable whole-number parameter (``songIndexToRemove``); a malformed one → code 10."""
        out = []
        for raw in self.list(name):
            if not _INT.match(raw.strip()):
                raise invalid(name, "must be a whole number")
            out.append(builtins.int(raw.strip()))
        return out
