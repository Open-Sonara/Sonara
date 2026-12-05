"""QX: the comparison interface's data (§52.32): the fifteen dimensions (:data:`DIMENSIONS`) for two or more assets of a
track, or the assets of two tracks (masterings). Measurements never decide which version sounds better.

Each value carries its provenance (``measured`` by Quality's analysis or storage, ``claimed`` by tags, headers or a
provider, ``estimated``), from :mod:`.facts`. Loudness for level-matched listening comes from QA's analysis (the
current one for the file's bytes); when not every asset has one, from feature analysis when every asset has that
(both are EBU R128 integrated loudness), and the answer says which. The mastering hint reuses the duplicate
finder's thresholds (``library.duplicates.mastering_difference``) and is only ever a hint. The tier comes from QP's
evaluator under the effective profile, and says so when profiles aren't built. Storage lists copies, never paths;
location names only for people who manage Quality or Storage.

Read-only: nothing is analysed, rendered or queued here (spectrograms are requested by the page, on demand).
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.models import (
    AudioAnalysisResult,
    AudioFeatures,
    AudioFile,
    LibraryRoot,
    MediaAssetLocation,
    RecordingQualityStatus,
    RecordingVersionAssignment,
    RecordingVersionType,
    StorageLocation,
    StorageProvider,
    Track,
)
from sonara.services.quality import facts as quality_facts
from sonara.services.quality.base import NotSupported
from sonara.services.quality.overview import parts
from sonara.services.quality.types import Fact, FileFacts

if TYPE_CHECKING:
    from sonara.models import User

DIMENSIONS = ("identity", "mastering", "codec", "bitrate", "sample_rate", "bit_depth", "channel_layout", "duration",
              "size", "provenance", "integrity", "loudness", "spectrogram", "tier", "storage")  # fmt: skip
MAX_ASSETS = 6


def _can_manage(user: User) -> bool:
    return user.has_permission("quality.manage")


def track_assets(db: Session, user: User, track_id: uuid.UUID) -> list[uuid.UUID]:
    """The assets of a recording to compare: its files other than retired ones (retired ones too for people who
    manage Quality), the one that plays first, then the oldest; at most :data:`MAX_ASSETS`. 404 for a recording the
    person can't see."""
    track = db.scalar(select(Track).where(Track.id == track_id))
    if track is None:
        raise NotFound("Track not found.")
    query = select(AudioFile.id, AudioFile.status).where(AudioFile.track_id == track.id)
    if not _can_manage(user):
        query = query.where(AudioFile.status != "retired")
    rows = list(db.execute(query.order_by(AudioFile.created_at, AudioFile.id)))
    rows.sort(key=lambda r: (r.id != track.primary_audio_file_id, r.status == "retired"))
    return [r.id for r in rows[:MAX_ASSETS]]


def _rows(db: Session, user: User, ids: list[uuid.UUID]) -> list[tuple[AudioFile, Track]]:
    found = {a.id: (a, t) for a, t in db.execute(
        select(AudioFile, Track).join(Track, Track.id == AudioFile.track_id).where(AudioFile.id.in_(ids)))}  # fmt: skip
    out: list[tuple[AudioFile, Track]] = []
    for ident in ids:
        row = found.get(ident)
        if row is None or (row[0].status == "retired" and not _can_manage(user)):
            raise NotFound("Audio file not found.", details={"audio_file_id": str(ident)})
        out.append(row)
    return out


def _versions(db: Session, track_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[dict[str, str]]]:
    query = (select(RecordingVersionAssignment.track_id, RecordingVersionType.slug, RecordingVersionType.name)
             .join(RecordingVersionType, RecordingVersionType.slug == RecordingVersionAssignment.version_slug)
             .where(RecordingVersionAssignment.track_id.in_(track_ids), RecordingVersionAssignment.status != "rejected")
             .order_by(RecordingVersionType.slug))  # fmt: skip
    out: dict[uuid.UUID, list[dict[str, str]]] = {}
    for track_id, slug, name in db.execute(query):
        out.setdefault(track_id, []).append({"slug": slug, "name": name})
    return out


def _features(db: Session, audio: list[AudioFile]) -> dict[uuid.UUID, AudioFeatures]:
    """Feature analysis rows that still describe the file's bytes (status ok, same size and time)."""
    by_id = {a.id: a for a in audio}
    rows = db.scalars(select(AudioFeatures).where(AudioFeatures.audio_file_id.in_(list(by_id)),
                                                  AudioFeatures.status == "ok"))  # fmt: skip
    return {
        r.audio_file_id: r
        for r in rows
        if r.file_size == by_id[r.audio_file_id].size_bytes and r.file_mtime == by_id[r.audio_file_id].mtime
    }


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _loudness(f: FileFacts, analysis: AudioAnalysisResult | None,
              features: AudioFeatures | None) -> dict[str, dict[str, float | None]]:  # fmt: skip
    """Integrated loudness, loudness range and peak per source: Quality's analysis when it is current for the file's
    bytes, feature analysis when it still describes them."""
    out: dict[str, dict[str, float | None]] = {}
    if f.analysis_current and f.integrated_lufs.value is not None:
        measured = analysis.measured if analysis is not None else {}
        out["quality_analysis"] = {"lufs": f.integrated_lufs.value, "range": f.loudness_range_lu.value,
                                   "peak": _number(measured.get("sample_peak_dbfs"))}  # fmt: skip
    if features is not None and features.loudness_lufs is not None:
        out["feature_analysis"] = {"lufs": features.loudness_lufs, "range": features.loudness_range_lu,
                                   "peak": features.peak_dbfs}  # fmt: skip
    return out


def _level_source(levels: list[dict[str, dict[str, float | None]]]) -> str | None:
    """The one loudness source every asset has (Quality's analysis first), or None."""
    for source in ("quality_analysis", "feature_analysis"):
        if levels and all(source in level for level in levels):
            return source
    return None


def _mastering(reference: dict[str, dict[str, float | None]], level: dict[str, dict[str, float | None]],
               *, is_reference: bool) -> dict[str, Any]:  # fmt: skip
    """A hint whether this asset is mastered differently from the reference (the first asset): the duplicate
    finder's thresholds on loudness, loudness range and peak, from one source both have. Never proof."""
    if is_reference:
        return {"state": "reference"}
    from sonara.services.library.duplicates import mastering_difference

    for source in ("quality_analysis", "feature_analysis"):
        a, b = reference.get(source), level.get(source)
        if a is None or b is None:
            continue
        info_a = SimpleNamespace(loudness=a["lufs"], loudness_range=a["range"], peak=a["peak"])
        info_b = SimpleNamespace(loudness=b["lufs"], loudness_range=b["range"], peak=b["peak"])
        difference = mastering_difference(cast(Any, info_a), cast(Any, info_b))
        if difference is None:
            return {"state": "similar", "basis": source}
        return {"state": "different", "basis": source, **difference}
    return {"state": "unknown", "basis": None}


def _copies(db: Session, user: User, audio: list[AudioFile]) -> dict[uuid.UUID, list[dict[str, Any]]]:
    """Where each asset's bytes are: its library root's location, then its other copies (backups included). Names
    of locations only for people who manage Quality or Storage; never a path or an object key."""
    names = _can_manage(user) or user.has_permission("storage.manage")
    root_location: dict[uuid.UUID, uuid.UUID] = dict(db.execute(
        select(LibraryRoot.id, LibraryRoot.storage_location_id).where(
            LibraryRoot.id.in_({a.library_root_id for a in audio}))).all())  # fmt: skip
    copies = list(db.scalars(select(MediaAssetLocation).where(
        MediaAssetLocation.asset_type == "audio", MediaAssetLocation.asset_id.in_([a.id for a in audio]),
        MediaAssetLocation.state != "deleted")))  # fmt: skip
    location_ids = set(root_location.values()) | {c.location_id for c in copies}
    locations = {loc.id: (loc, kind) for loc, kind in db.execute(
        select(StorageLocation, StorageProvider.kind).join(StorageProvider, StorageProvider.id == StorageLocation.provider_id)
        .where(StorageLocation.id.in_(location_ids)))}  # fmt: skip

    def describe(location_id: uuid.UUID | None, **extra: Any) -> dict[str, Any]:
        loc, kind = locations.get(location_id, (None, None)) if location_id else (None, None)
        out: dict[str, Any] = {"provider_kind": kind, "health": loc.health_status if loc else None,
                               "playback_allowed": bool(loc.playback_allowed) if loc else None, **extra}  # fmt: skip
        if names:
            out["location_id"] = str(location_id) if location_id else None
            out["location"] = loc.name if loc else None
        return out

    out: dict[uuid.UUID, list[dict[str, Any]]] = {}
    for a in audio:
        state = {"present": "present", "missing": "missing", "unreadable": "unreadable"}.get(
            a.status, "elsewhere"
        )
        out[a.id] = [
            describe(root_location.get(a.library_root_id), kind="library", state=state, protected=False)
        ]
    for c in copies:
        out.setdefault(c.asset_id, []).append(
            describe(c.location_id, kind=c.role, state=c.state, protected=bool(c.protected))
        )
    return out


def _tiers(db: Session, user: User, rows: list[tuple[AudioFile, Track]],
           facts: dict[uuid.UUID, FileFacts]) -> dict[uuid.UUID, dict[str, Any]]:  # fmt: skip
    """Each asset under the recording's effective profile (the person's own for display), through QP's evaluator."""
    from sonara.services.quality import profiles, tiers

    if not parts()["evaluator"]:
        return {a.id: {"available": False, "reason": "not_built"} for a, _ in rows}
    try:
        effective = profiles.effective(db, list(dict.fromkeys(t.id for _, t in rows)), user=user)
        out: dict[uuid.UUID, dict[str, Any]] = {}
        for audio, track in rows:
            profile = effective.get(track.id)
            if profile is None or profile.profile_id is None:
                out[audio.id] = {"available": True, "profile": None, "tier": None, "desired": None,
                                 "compliance": "no_profile"}  # fmt: skip
                continue
            evaluation = tiers.evaluate(facts[audio.id], profile)
            out[audio.id] = {
                "available": True,
                "profile": {
                    "id": str(profile.profile_id),
                    "name": profile.name,
                    "source": profile.source,
                    "shared": profile.shared,
                },
                "tier": _tier(evaluation.tier),
                "desired": _tier(evaluation.desired),
                "compliance": evaluation.compliance,
                "reasons": list(evaluation.reasons),
            }
        return out
    except NotSupported:
        return {a.id: {"available": False, "reason": "not_built"} for a, _ in rows}


def _tier(match: Any) -> dict[str, Any] | None:
    if match is None:
        return None
    return {"key": match.key, "label": match.label, "rank": match.rank, "kind": match.kind}


def _fact(value: Fact[Any]) -> dict[str, Any]:
    return value.to_json()


def compare(db: Session, user: User, audio_file_ids: list[uuid.UUID], *, minimum: int = 2) -> dict[str, Any]:
    """``{"assets": [{"audio_file_id", "track_id", <dimension>: {...}}], "level_match_lufs": float|None}`` for 2-6
    non-retired assets the user may play (retired ones only with ``quality.manage``).

    Also: ``reference_audio_file_id`` (the first asset; the mastering hint compares against it), ``same_recording``,
    ``level_match_source`` (``quality_analysis``, ``feature_analysis`` or None), ``playback`` (whether one asset can
    be streamed here: QS's stream and ``library.stream``), ``preference`` (whether the preferred asset can be chosen
    here: QL's endpoint and ``quality.manage``) and ``parts``. ``minimum`` is 1 for a recording's own assets
    (:func:`track_assets`), so a recording with one asset still shows it."""
    ids = list(dict.fromkeys(audio_file_ids))
    if not ids and minimum <= 1:  # a recording's own assets: a part of a compilation owns no file
        raise ValidationFailed({"track_id": ["no audio file of its own"]},
                               "This recording has no audio file of its own to compare.")  # fmt: skip
    if len(ids) < minimum or len(ids) > MAX_ASSETS:
        raise ValidationFailed({"audio_file_id": [f"between {minimum} and {MAX_ASSETS} different assets"]})
    rows = _rows(db, user, ids)
    audio = [a for a, _ in rows]
    facts = quality_facts.for_files(db, ids)
    analyses = {r.audio_file_id: r for r in db.scalars(
        select(AudioAnalysisResult).where(AudioAnalysisResult.audio_file_id.in_(ids)))}  # fmt: skip
    features = _features(db, audio)
    track_ids = list(dict.fromkeys(t.id for _, t in rows))
    versions = _versions(db, track_ids)
    pinned: dict[uuid.UUID, str | None] = dict(db.execute(
        select(RecordingQualityStatus.track_id, RecordingQualityStatus.pinned_mastering).where(
            RecordingQualityStatus.track_id.in_(track_ids))).all())  # fmt: skip
    copies = _copies(db, user, audio)
    tier = _tiers(db, user, rows, facts)
    available = parts()
    manage = _can_manage(user)

    levels = [_loudness(facts[a.id], analyses.get(a.id), features.get(a.id)) for a in audio]
    source = _level_source(levels)
    target: float | None = None
    if source is not None:
        values = [level[source]["lufs"] for level in levels]
        target = min(v for v in values if v is not None) if all(v is not None for v in values) else None
    reference_track = rows[0][1].id
    assets: list[dict[str, Any]] = []
    for index, (a, track) in enumerate(rows):
        f = facts[a.id]
        analysis = analyses.get(a.id)
        level = levels[index]
        measured = analysis.measured if analysis is not None and f.analysis_current else {}
        silence = measured.get("silence")
        silence = silence if isinstance(silence, dict) else {}
        lufs = level[source]["lufs"] if source is not None else None
        gain = round(target - lufs, 2) if target is not None and lufs is not None else None
        spectral = analysis.spectral if analysis is not None and f.analysis_current else {}
        assets.append(
            {
                "audio_file_id": str(a.id),
                "track_id": str(track.id),
                "status": a.status,
                "primary": track.primary_audio_file_id == a.id,
                "preferred": track.preferred_audio_file_id == a.id,
                "playable": a.status == "present" or (a.status == "retired" and manage),
                "identity": {
                    "title": track.title,
                    "artists": [x.name for x in track.primary_artists],
                    "album": track.album.title if track.album else None,
                    "isrc": track.isrc,
                    "version_types": versions.get(track.id, []),
                    "same_recording": track.id == reference_track,
                },
                "mastering": {
                    **_mastering(levels[0], level, is_reference=index == 0),
                    "pinned": pinned.get(track.id),
                },
                "codec": {
                    "codec": _fact(f.codec),
                    "codec_profile": _fact(f.codec_profile),
                    "container": _fact(f.container),
                    "encoder": _fact(f.encoder),
                    "lossless": _fact(f.lossless),
                    "lossless_basis": f.lossless_basis,
                    "verified_lossless": quality_facts.verified_lossless(f),
                },
                "bitrate": {"bitrate_kbps": _fact(f.bitrate_kbps), "bitrate_mode": _fact(f.bitrate_mode)},
                "sample_rate": {"sample_rate_hz": _fact(f.sample_rate_hz)},
                "bit_depth": {
                    "bit_depth": _fact(f.bit_depth),
                    "effective_bit_depth": _fact(f.effective_bit_depth),
                },
                "channel_layout": {"channels": _fact(f.channels), "channel_layout": _fact(f.channel_layout)},
                "duration": {
                    "duration_ms": _fact(f.duration_ms),
                    "leading_silence_ms": _number(silence.get("leading_ms")),
                },
                "size": {"size_bytes": _fact(f.size_bytes)},
                "provenance": {
                    "source": f.provenance_source,
                    "acquired_at": a.acquired_at.isoformat() if a.acquired_at else None,
                    "added_at": a.created_at.isoformat() if a.created_at else None,
                    "authenticity": _fact(f.authenticity),
                    "analysis_current": f.analysis_current,
                },
                "integrity": {
                    "available": available["integrity"],
                    "status": a.integrity_status,
                    "level": a.integrity_level,
                    "checked_at": a.integrity_checked_at.isoformat() if a.integrity_checked_at else None,
                },
                "loudness": {
                    "integrated_lufs": _fact(f.integrated_lufs),
                    "loudness_range_lu": _fact(f.loudness_range_lu),
                    "true_peak_dbtp": _fact(f.true_peak_dbtp),
                    "source": source,
                    "level_lufs": lufs,
                    "gain_db": gain,
                    "sources": sorted(level),
                },
                "spectrogram": {
                    "available": available["spectrogram"],
                    "cutoff_hz": _fact(f.spectral_cutoff_hz),
                    "summary": spectral.get("summary") if isinstance(spectral.get("summary"), str) else None,
                },
                "tier": tier[a.id],
                "storage": {"copies": copies.get(a.id, [])},
            }
        )
    streaming = available["streaming"] and user.has_permission("library.stream")
    return {
        "assets": assets,
        "reference_audio_file_id": str(rows[0][0].id),
        "same_recording": len(track_ids) == 1,
        "track_ids": [str(t) for t in track_ids],
        "level_match_lufs": round(target, 2) if target is not None else None,
        "level_match_source": source if target is not None else None,
        "playback": {
            "available": streaming,
            "reason": None if streaming else ("not_built" if not available["streaming"] else "no_permission"),
        },
        "preference": {"available": available["preference"], "allowed": manage and len(track_ids) == 1},
        "parts": available,
    }


__all__ = ["DIMENSIONS", "MAX_ASSETS", "compare", "track_assets"]
