"""How a preset is named: ``builtin:<id>`` for one that comes with Sonara, ``preset:<uuid>`` for a row of
``visualizer_presets``. Text, because collections, rules, marks, themes and other people's screens name both kinds, and a
file that leaves the server can only name the first."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from typing import Annotated, Any

from pydantic import AfterValidator, Field

from sonara.core.errors import ValidationFailed

BUILTIN, PRESET = "builtin", "preset"
LENGTH = 100  # of one that is sent (stored columns have room for more)
BUILTIN_ID = r"[a-z0-9][a-z0-9_-]{0,39}"
_UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
PATTERN = rf"^(?:{BUILTIN}:{BUILTIN_ID}|{PRESET}:{_UUID})$"
_REF = re.compile(PATTERN)

__all__ = [
    "BUILTIN",
    "BUILTIN_ID",
    "LENGTH",
    "PATTERN",
    "PRESET",
    "PresetRef",
    "Ref",
    "builtin",
    "parse",
    "preset_id",
    "read",
    "to_row",
]


@dataclass(frozen=True, slots=True)
class Ref:
    """A reference taken apart. ``preset_id``: only for a row."""

    kind: str
    id: str

    @property
    def is_builtin(self) -> bool:
        return self.kind == BUILTIN

    @property
    def preset_id(self) -> uuid.UUID | None:
        return None if self.is_builtin else uuid.UUID(self.id)

    def __str__(self) -> str:
        return f"{self.kind}:{self.id}"


def parse(value: Any) -> Ref:
    """ValueError when it isn't a reference. Upper case ids are read as lower case."""
    text = value.strip().lower() if isinstance(value, str) else ""
    if len(text) > LENGTH or not _REF.fullmatch(text):
        raise ValueError("a preset reference looks like builtin:aurora or preset:<id>")
    kind, _, ident = text.partition(":")
    return Ref(kind, ident)


def read(value: Any, field: str = "ref") -> Ref:
    """Like :func:`parse`, with the answer for a client (422, the field named)."""
    try:
        return parse(value)
    except ValueError as exc:
        raise ValidationFailed({field: [str(exc)]}) from exc


def builtin(ident: str) -> str:
    return f"{BUILTIN}:{ident}"


def to_row(preset_id: uuid.UUID) -> str:
    return f"{PRESET}:{preset_id}"


def preset_id(value: str) -> uuid.UUID | None:
    """The row a reference names; None for a built-in preset or something that isn't a reference."""
    try:
        return parse(value).preset_id
    except ValueError:
        return None


# In a schema: checked and in the one way of writing it.
PresetRef = Annotated[str, Field(max_length=100), AfterValidator(lambda value: str(parse(value)))]
