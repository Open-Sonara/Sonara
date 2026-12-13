"""In-instance shares (decisions §13). **BP (personal) builds sharing**; the foundation provides the subject registry
so each owner registers its snapshot builder in its own module.

``register_subject(kind, fn)``: ``fn(db, user, subject_id, redactions) -> dict`` returns exactly the frozen, redacted
snapshot that would be stored for the person's own subject (NotFound for another person's). Kinds are
``registry.SHARE_SUBJECT_KINDS`` (BM ``mix_snapshot``/``on_this_day``, BR ``artist_journey``, BE ``era``/
``comparison``, BV ``rewind``, BP ``memory``). Redaction switches: ``exact_timestamps``, ``notes``,
``chapter_names``, ``source_names``, ``device_labels``, ``durations`` (true = removed).
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import User
from sonara.services.timemachine import registry

REDACTIONS = ("exact_timestamps", "notes", "chapter_names", "source_names", "device_labels", "durations")

SubjectBuilder = Callable[[Session, User, "uuid.UUID | None", dict[str, bool]], dict[str, Any]]
_subjects: dict[str, SubjectBuilder] = {}

__all__ = ["REDACTIONS", "SubjectBuilder", "register_subject", "registered", "subject"]


def register_subject(kind: str, fn: SubjectBuilder) -> None:
    """Register the snapshot builder of a share subject kind (one per kind)."""
    if kind not in registry.SHARE_SUBJECT_KINDS:
        raise ValueError(f"unknown Time Machine share subject {kind!r}")
    _subjects[kind] = fn


def subject(kind: str) -> SubjectBuilder | None:
    """The builder registered for ``kind`` (None when its owner isn't there)."""
    from sonara.services.timemachine import jobs

    jobs.load_modules()
    return _subjects.get(kind)


def registered() -> list[str]:
    """The subject kinds that can be shared right now."""
    from sonara.services.timemachine import jobs

    jobs.load_modules()
    return [k for k in registry.SHARE_SUBJECT_KINDS if k in _subjects]
