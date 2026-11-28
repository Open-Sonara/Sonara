"""Recognition providers added by modules (capability ``recognition_provider``).

At ``POST /sonara/v1/recognition/identify`` the module receives ``{source, duration_s, fingerprint, checksum,
audio?}``: what Sonara computed locally — the Chromaprint fingerprint (base64 of little-endian 32-bit values), the
duration and the file checksum (``source: "library"``). Only a module an administrator granted
``recognition:audio`` also gets ``audio: {format: "mp3", data: <base64>, duration_s}``, a clip of about 15 seconds,
and is asked about microphone recordings (``source: "microphone"``, audio only). It answers
``{"candidates": [{score, recording_id?, title?, artist?, album?, duration_s?, isrc?, link?}]}``. A module that
fails or is slow is skipped; it never stops the other providers.
"""

from __future__ import annotations

import base64
import contextlib
import re
import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from sonara.models import Module
from sonara.services.recognition.base import Candidate, RecognitionError, Sample

AUDIO = "recognition:audio"
_ISRC = re.compile(r"^[A-Z]{2}[A-Z0-9]{3}\d{7}$")

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from sonara.services.settings import RecognitionSettings


class ModuleRecognizer:
    remote = True

    def __init__(self, module_id: str, name: str, *, audio: bool = False) -> None:
        self.module_id = module_id
        self.id = "module:" + module_id[:56]
        self.name = name
        self.audio = audio  # granted recognition:audio

    def enabled(self, cfg: RecognitionSettings) -> bool:
        return True

    @staticmethod
    def _clip(clip: bytes, duration_s: float) -> dict[str, Any]:
        return {
            "format": "mp3",
            "data": base64.b64encode(clip).decode("ascii"),
            "duration_s": round(duration_s, 2),
        }

    def identify(self, db: Session, sample: Sample) -> list[Candidate]:
        body: dict[str, Any] = {
            "source": "library", "duration_s": sample.duration_s,
            "fingerprint": base64.b64encode(sample.fingerprint.astype("<u4").tobytes()).decode("ascii"),
            "checksum": sample.content_hash.hex() if sample.content_hash else None,
        }  # fmt: skip
        if self.audio:
            from sonara.services.recognition import remote

            with contextlib.suppress(
                RecognitionError
            ):  # no FFmpeg or an unreadable file: still the fingerprint
                body["audio"] = self._clip(remote.sample_clip(sample), min(remote.CLIP_S, sample.duration_s))
        return self._ask(db, body)

    def identify_clip(self, db: Session, clip: bytes, duration_s: float) -> list[Candidate]:
        """A microphone recording (only for modules granted recognition:audio)."""
        if not self.audio:
            return []
        body = {"source": "microphone", "duration_s": None, "fingerprint": None, "checksum": None,
                "audio": self._clip(clip, duration_s)}  # fmt: skip
        return self._ask(db, body)

    def _ask(self, db: Session, body: dict[str, Any]) -> list[Candidate]:
        from sonara.services.modules import client

        module = db.get(Module, self.module_id)
        if module is None or module.status != "enabled":
            return []
        try:
            data = client.call(db, module, "POST", "/recognition/identify", body, kind="call",
                               timeout=20.0 if "audio" in body else 10.0)  # fmt: skip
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
        isrc = (text("isrc") or "").upper().replace("-", "")
        link = text("link")
        values = {k: v for k, v in (("title", text("title")), ("artists", [text("artist")] if text("artist") else None),
                                    ("album", text("album")), ("isrc", isrc if _ISRC.match(isrc) else None),
                                    ("mb_recording_id", recording)) if v}  # fmt: skip
        return Candidate(provider=self.id, score=float(score), recording_id=recording, title=text("title"),
                         artist=text("artist"), album=text("album"),
                         duration_s=float(duration) if isinstance(duration, int | float) and not isinstance(duration, bool) else None,
                         values=values, link=link if link and link.startswith("https://") else None,
                         provider_name=self.name)  # fmt: skip


def recognizers(db: Session) -> list[ModuleRecognizer]:
    from sonara.services.modules.service import granted

    rows = db.scalars(select(Module).where(Module.status == "enabled",
                                           Module.capabilities.contains(["recognition_provider"])))  # fmt: skip
    return [ModuleRecognizer(m.id, m.name, audio=AUDIO in granted(db, m.id)) for m in rows]
