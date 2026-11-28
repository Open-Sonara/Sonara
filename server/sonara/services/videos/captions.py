"""Captions for local and uploaded videos, stored as WebVTT.

Three sources, all optional:

* **sidecar files** next to the video in the videos folder: ``Name.vtt``, ``Name.srt`` or with a language,
  ``Name.en.vtt`` / ``Name.pt-BR.srt``. They are read when the video is catalogued and on every scan, and follow
  the file (changed, added or removed);
* **text subtitle streams embedded** in the file (SubRip, MP4 text, WebVTT, ASS), converted with FFmpeg;
* **uploads** (WebVTT or SubRip) by people who can edit metadata.

SubRip is converted to WebVTT. Files are limited to 2 MB and must be text; nothing in them is ever executed (the
browser's caption renderer only shows text and simple styling).
"""

from __future__ import annotations

import re
import uuid
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.models import MusicVideo, User, VideoCaption
from sonara.services.videos import media

MAX_BYTES = 2 * 1024 * 1024
SUFFIXES = (".vtt", ".srt")
_LANG = re.compile(r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})?$")
_SRT_TIME = re.compile(r"(\d{1,2}:\d{2}:\d{2}),(\d{3})")
_SRT_INDEX = re.compile(r"^\d+\s*$")
LANGUAGE_NAMES = {"en": "English", "es": "Spanish", "fr": "French", "de": "German", "it": "Italian",
                  "pt": "Portuguese", "nl": "Dutch", "sv": "Swedish", "no": "Norwegian", "da": "Danish",
                  "fi": "Finnish", "pl": "Polish", "cs": "Czech", "ru": "Russian", "uk": "Ukrainian",
                  "tr": "Turkish", "ar": "Arabic", "he": "Hebrew", "hi": "Hindi", "ja": "Japanese",
                  "ko": "Korean", "zh": "Chinese", "eng": "English", "spa": "Spanish", "fra": "French",
                  "fre": "French", "deu": "German", "ger": "German", "ita": "Italian", "por": "Portuguese",
                  "jpn": "Japanese", "kor": "Korean", "zho": "Chinese", "chi": "Chinese", "rus": "Russian"}  # fmt: skip


def label_for(language: str | None) -> str:
    if not language:
        return "Captions"
    return LANGUAGE_NAMES.get(language.split("-")[0].lower(), language)


def _decode(data: bytes) -> str:
    if len(data) > MAX_BYTES:
        raise ValidationFailed({"file": ["caption files can be at most 2 MB"]})
    if b"\x00" in data[:4096]:
        raise ValidationFailed({"file": ["that isn't a text caption file"]})
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValidationFailed(
        {"file": ["the caption file's text encoding couldn't be read"]}
    )  # pragma: no cover


def srt_to_vtt(text: str) -> str:
    """SubRip to WebVTT: a header, ``.`` instead of ``,`` in times, and no cue numbers."""
    lines = []
    for block in re.split(r"\r?\n\s*\r?\n", text.strip()):
        rows = block.splitlines()
        if rows and _SRT_INDEX.match(rows[0]) and len(rows) > 1 and "-->" in rows[1]:
            rows = rows[1:]
        if rows and "-->" in rows[0]:
            rows[0] = _SRT_TIME.sub(r"\1.\2", rows[0])
            lines.append("\n".join(rows))
    if not lines:
        raise ValidationFailed({"file": ["no captions were found in the file"]})
    return "WEBVTT\n\n" + "\n\n".join(lines) + "\n"


def to_vtt(data: bytes) -> str:
    """WebVTT (as it is) or SubRip (converted). Anything else is refused."""
    text = _decode(data).replace("\r\n", "\n").replace("\r", "\n")
    if text.lstrip().startswith("WEBVTT"):
        return text.lstrip()
    if "-->" in text:
        return srt_to_vtt(text)
    raise ValidationFailed({"file": ["upload a WebVTT (.vtt) or SubRip (.srt) caption file"]})


def _language(name: str, video_stem: str) -> str | None:
    """``Clip.en.vtt`` → ``en``; ``Clip.vtt`` → None."""
    rest = PurePosixPath(name).stem[len(video_stem) :].lstrip(".")
    return rest if rest and _LANG.match(rest) else None


def sidecars(video: Path, candidates: list[Path]) -> list[tuple[Path, str | None]]:
    """Caption files that belong to ``video``: the same name, optionally with a language before the suffix."""
    stem = video.stem
    found: list[tuple[Path, str | None]] = []
    for path in candidates:
        if path.parent != video.parent or path.suffix.lower() not in SUFFIXES:
            continue
        name_stem = path.stem
        if name_stem == stem:
            found.append((path, None))
        elif name_stem.startswith(stem + ".") and (language := _language(path.name, stem)):
            found.append((path, language))
    return sorted(found, key=lambda item: item[0].name)


def refresh_file_captions(db: Session, video_id: uuid.UUID, path: Path, root: Path, *,
                          candidates: list[Path] | None = None, info: media.Probe | None = None) -> int:  # fmt: skip
    """Bring a video's sidecar and embedded captions in line with its files. Returns how many there are now."""
    if candidates is None:
        candidates = [p for p in path.parent.iterdir() if p.is_file() and p.suffix.lower() in SUFFIXES]
    existing: dict[tuple[str, str], VideoCaption] = {
        (c.source, c.origin or ""): c for c in db.scalars(select(VideoCaption).where(
            VideoCaption.video_id == video_id, VideoCaption.source.in_(("sidecar", "embedded"))))
    }  # fmt: skip
    wanted: dict[tuple[str, str], tuple[str, str | None, str]] = {}
    for sidecar, language in sidecars(path, candidates):
        try:
            content = to_vtt(sidecar.read_bytes())
        except (ValidationFailed, OSError):
            continue
        wanted[("sidecar", sidecar.relative_to(root).as_posix())] = (content, language, label_for(language))
    for subtitle in info.subtitles if info is not None else []:
        content_or_none = media.subtitle_vtt(path, subtitle.position)
        if content_or_none:
            label = subtitle.title or label_for(subtitle.language)
            wanted[("embedded", f"stream:{subtitle.position}")] = (
                content_or_none,
                subtitle.language,
                label[:100],
            )
    if info is None:  # an unchanged file: keep the embedded captions found when it was catalogued
        wanted.update(
            {key: (c.content, c.language, c.label) for key, c in existing.items() if key[0] == "embedded"}
        )
    for key, old in existing.items():
        if key not in wanted:
            db.delete(old)
    for (source, origin), (content, language, label) in wanted.items():
        row = existing.get((source, origin))
        if row is None:
            db.add(VideoCaption(video_id=video_id, source=source, origin=origin, content=content,
                                language=language, label=label))  # fmt: skip
        elif (row.content, row.language, row.label) != (content, language, label):
            row.content, row.language, row.label = content, language, label
    db.flush()
    return len(wanted)


def for_video(db: Session, video_id: uuid.UUID) -> list[VideoCaption]:
    return list(db.scalars(select(VideoCaption).where(VideoCaption.video_id == video_id)
                           .order_by(VideoCaption.source, VideoCaption.label)))  # fmt: skip


def caption_json(caption: VideoCaption) -> dict[str, Any]:
    return {"id": str(caption.id), "language": caption.language, "label": caption.label, "source": caption.source,
            "url": f"/api/v1/videos/{caption.video_id}/captions/{caption.id}.vtt"}  # fmt: skip


def get(db: Session, video_id: uuid.UUID, caption_id: uuid.UUID) -> VideoCaption:
    caption = db.get(VideoCaption, caption_id)
    if caption is None or caption.video_id != video_id:
        raise NotFound("Captions not found.")
    return caption


def upload(db: Session, user: User, video: MusicVideo, data: bytes, *, language: str | None,
           label: str | None) -> VideoCaption:  # fmt: skip
    if video.source_kind not in ("local", "upload"):
        raise Conflict("Captions can be added to local and uploaded videos; embedded players show their own.")
    if language is not None and not _LANG.match(language):
        raise ValidationFailed({"language": ["use a language code such as en or pt-BR"]})
    count = len(for_video(db, video.id))
    if count >= 30:
        raise Conflict("This video already has 30 caption tracks.")
    caption = VideoCaption(video_id=video.id, source="upload", origin=None, content=to_vtt(data), language=language,
                           label=(label or "").strip()[:100] or label_for(language), created_by_id=user.id)  # fmt: skip
    db.add(caption)
    db.flush()
    return caption


def delete(db: Session, caption: VideoCaption) -> None:
    if caption.source != "upload":
        raise Conflict("These captions come from the video's files; remove or change those files instead.")
    db.delete(caption)
    db.flush()
