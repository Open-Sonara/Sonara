"""Stand-ins for the parts of Sonara Migration other builders deliver (Phase 38): recording identity resolves by ISRC
or by exact title here, so history tests can run before identity matching is merged."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest
from sqlalchemy import func, select

from sonara.models import Track
from sonara.services.migrate import identity
from sonara.services.migrate.records import TrackRecord


def by_title_and_isrc(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Replace ``identity.resolve``: a record matches the library track with its ISRC, else the one with its exact
    title (case folded); otherwise it's unmatched. Returns a list that gets the size of every batch resolved."""
    batches: list[int] = []

    def resolve(db: Any, source: Any, records: Sequence[TrackRecord], **_: Any) -> list[identity.Resolution]:
        batches.append(len(records))
        out: list[identity.Resolution] = []
        for record in records:
            track_id = None
            if record.isrc:
                track_id = db.scalar(select(Track.id).where(Track.isrc == record.isrc).limit(1))
            if track_id is None and record.title:
                track_id = db.scalar(select(Track.id).where(func.lower(Track.title) == record.title.lower())
                                     .order_by(Track.created_at).limit(1))  # fmt: skip
            out.append(identity.Resolution(source_key=record.source_id, state="exact" if track_id else "unmatched",
                                           track_id=track_id, method="isrc" if record.isrc else "title"))  # fmt: skip
        return out

    monkeypatch.setattr(identity, "resolve", resolve)
    return batches
