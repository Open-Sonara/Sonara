"""What modules add to a Blend (decisions §12.3; builder BA)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import Blend


@dataclass(frozen=True)
class Answer:
    """One extension's validated answer (``data``), or a ``warning`` code (``module_failed:<key>``) when it failed:
    use the built-in way then and pass the warning on."""

    key: str
    label: str
    data: Any = None
    warning: str | None = None


def run(db: Session, blend: Blend, kind: str, payload: Mapping[str, Any]) -> list[Answer]:
    """Ask the extensions of ``kind`` the Blend's owner chose (``rules.extensions``); none chosen: an empty list at once.
    Call it from jobs only (it talks to modules). ``payload``: opaque member refs and normalized weights of people with
    the ``modules`` switch on (``taste.for_blend(purpose="module")``), no names, plays or user ids."""
    raise NotImplementedError("BA (automation) builds blend.extensions.run")
