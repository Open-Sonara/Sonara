"""Recognition providers added by modules (capability ``recognition_provider``).

The module receives what Sonara computed locally — the Chromaprint fingerprint (base64 of little-endian 32-bit
values), the duration and the file checksum — never the audio, at ``POST /sonara/v1/recognition/identify``, and
answers ``{"candidates": [{score, recording_id?, title?, artist?, album?, duration_s?}]}``. A module that fails
or is slow is skipped for that track; it never stops the other providers.
"""

from __future__ import annotations

import base64
import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from sonara.models import Module
from sonara.services.recognition.base import Candidate, RecognitionError, Sample

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from sonara.services.settings import RecognitionSettings


class ModuleRecognizer:
    remote = True

    def __init__(self, module_id: str, name: str) -> None:
        self.module_id = module_id
        self.id = "module:" + module_id[:56]
        self.name = name

    def enabled(self, cfg: RecognitionSettings) -> bool:
        return True

    def identify(self, db: Session, sample: Sample) -> list[Candidate]:
        from sonara.services.modules import client

        module = db.get(Module, self.module_id)
        if module is None or module.status != "enabled":
            return []
        body = {"duration_s": sample.duration_s,
                "fingerprint": base64.b64encode(sample.fingerprint.astype("<u4").tobytes()).decode("ascii"),
                "checksum": sample.content_hash.hex() if sample.content_hash else None}  # fmt: skip
        try:
            data = client.call(db, module, "POST", "/recognition/identify", body, kind="call", timeout=10.0)
        except client.ModuleCallError as exc:
            raise RecognitionError(exc.message) from exc
        return [c for c in (self._candidate(x) for x in (data.get("candidates") or [])[:10]) if c is not None]

    def _candidate(self, item: Any) -> Candidate | None:
        if not isinstance(item, dict):
            return None
        score = item.get("score")
        if isinstance(score, bool) or not isinstance(score, int | float) or not 0 <= score <= 1:
            return None
        recording = item.get("recording_id")
        try:
            recording = str(uuid.UUID(str(recording))) if recording else None
        except ValueError:
            recording = None

        def text(key: str) -> str | None:
            value = item.get(key)
            return value.strip()[:500] if isinstance(value, str) and value.strip() else None

        if recording is None and not (text("title") and text("artist")):
            return None
        duration = item.get("duration_s")
        values = {k: v for k, v in (("title", text("title")), ("artists", [text("artist")] if text("artist") else None),
                                    ("album", text("album"))) if v}  # fmt: skip
        return Candidate(provider=self.id, score=float(score), recording_id=recording, title=text("title"),
                         artist=text("artist"), album=text("album"),
                         duration_s=float(duration) if isinstance(duration, int | float) and not isinstance(duration, bool) else None,
                         values=values)  # fmt: skip


def recognizers(db: Session) -> list[ModuleRecognizer]:
    rows = db.scalars(select(Module).where(Module.status == "enabled",
                                           Module.capabilities.contains(["recognition_provider"])))  # fmt: skip
    return [ModuleRecognizer(m.id, m.name) for m in rows]
