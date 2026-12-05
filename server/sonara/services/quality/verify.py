"""QU: recording and mastering verification (§52.18), identity first. Phase 33 version vetoes (live, remix,
cover, nightcore …), Phase 35 recording matching and ``missing.verify``, fingerprints and duration through
``inbox.find_duplicate``/``other_version``, mastering through ``mastering_difference`` (None = unknown → review, QD23;
remasters sharing ISRCs, QD26). A pinned mastering (``recording_quality_status.pinned_mastering``) is respected.
Cross-mastering is never automatic (decisions 4): a different mastering offers "keep both" and "use this one for my
collection" (QC's ``collections.repoint``).

The version veto compares the recording's versions (title markers and Phase 33 version types) with the candidate's
(its title, and for a downloaded file its tags too). A version of another category (performance: covers, live,
re-recordings; derivative: remixes, mashups; arrangement; edit: nightcore, sped up, radio and extended edits) makes
it another recording; clean against explicit is other content; a remaster or another mix is the same performance
mastered or mixed again, which a person decides (mastering "different"); unknown markers go to review. A shared ISRC
proves nothing about the mastering (remasters keep it), so mastering is "unknown" until both files are measured.
"""

from __future__ import annotations

import contextlib
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound
from sonara.services.quality.types import AnalysisOutcome, MatchResult

if TYPE_CHECKING:
    from sonara.models import QualityUpgradeCandidate, Track

# a length this far from the recording's is another edit (or a video with extra audio) …
DIFFERENT_DURATION_S = 10
# … and this far, close enough that only a person can tell
REVIEW_DURATION_S = 3
_DIFFERENT_CATEGORIES = ("performance", "derivative", "arrangement", "edit")
_OTHER_CONTENT = ("clean", "explicit")
_OTHER_MASTERING = ("remastered", "alternate_mix")


def _track(db: Session, track_id: uuid.UUID) -> Track:
    from sonara.models import Track

    track = db.get(Track, track_id)
    if track is None:
        raise NotFound("Track not found.")
    return track


def track_versions(db: Session, track: Track) -> set[str]:
    """The recording's versions in one vocabulary (title markers and version types)."""
    from sonara.services.library.duplicates import canonical_versions
    from sonara.services.versions import service as versions

    return set(
        canonical_versions(
            list(track.version_tags or []), versions.known_types(db, [track]).get(track.id, [])
        )
    )


def title_versions(title: str | None, tags: dict[str, Any] | None = None) -> set[str]:
    """The versions a candidate's title (and a file's tags) say it is."""
    from sonara.services.library.duplicates import canonical_versions
    from sonara.services.library.text import version_tags
    from sonara.services.versions import detect

    said = detect.parse(title).slugs
    if tags:
        said |= {d.slug for d in detect.from_tags(tags).versions}
    return set(canonical_versions(version_tags(title), sorted(said)))


def _number(value: object) -> float:
    return float(value) if isinstance(value, int | float) else 0.0


def _names(slugs: list[str]) -> str:
    return ", ".join(s.replace("_", " ") for s in slugs)


def version_veto(db: Session, ours: set[str], theirs: set[str]) -> MatchResult | None:
    """The Phase 33 version veto between a recording and a candidate: "different" (another recording), "review"
    (another mastering or mix, or a marker Sonara can't place), or None (the same version)."""
    from sonara.services.versions import service as versions

    diff = sorted(ours ^ theirs)
    if not diff:
        return None
    types = versions.types_map(db)
    different: list[str] = []
    mastering: list[str] = []
    unknown: list[str] = []
    for slug in diff:
        kind = types.get(slug)
        if slug in _OTHER_MASTERING:
            mastering.append(slug)
        elif slug in _OTHER_CONTENT or (kind is not None and kind.category in _DIFFERENT_CATEGORIES):
            different.append(slug)
        elif kind is not None and kind.category == "original":
            continue
        else:
            unknown.append(slug)
    if different:
        return MatchResult("different", 0.0, "unknown", "version",
                           (f"It's another version ({_names(different)}), not this recording.",))  # fmt: skip
    if mastering:
        return MatchResult("review", 0.5, "different", "version",
                           (f"It's the same performance mastered or mixed again ({_names(mastering)}): a person "
                            "decides.",))  # fmt: skip
    if unknown:
        return MatchResult("review", 0.5, "unknown", "version",
                           (f"Its title marks a version Sonara can't place ({_names(unknown)}).",))  # fmt: skip
    return None


def _duration_check(track_ms: int | None, other_ms: int | None) -> MatchResult | None:
    if not track_ms or not other_ms:
        return None
    delta = abs(track_ms - other_ms) / 1000
    if delta > DIFFERENT_DURATION_S:
        return MatchResult("different", 0.0, "unknown", "duration",
                           (f"Its length differs by {round(delta)} s: another edit, or extra audio around it.",))  # fmt: skip
    if delta > REVIEW_DURATION_S:
        return MatchResult("review", 0.6, "unknown", "duration",
                           (f"Its length differs by {round(delta)} s.",))  # fmt: skip
    return None


# --- mastering -----------------------------------------------------------------------------------------------------


def measures(db: Session, audio_file_id: uuid.UUID) -> dict[str, float] | None:
    """Loudness measures of one asset for the mastering comparison: Sonara Quality's analysis when it has one, else
    the feature analysis' loudness (display fallback). None when the file isn't analysed."""
    from sonara.models import AudioAnalysisResult, AudioFeatures

    result = db.scalar(select(AudioAnalysisResult).where(AudioAnalysisResult.audio_file_id == audio_file_id,
                                                         AudioAnalysisResult.status == "ok"))  # fmt: skip
    if result is not None and isinstance((result.measured or {}).get("integrated_lufs"), int | float):
        return _from_measured(result.measured)
    features = db.scalar(select(AudioFeatures).where(AudioFeatures.audio_file_id == audio_file_id,
                                                     AudioFeatures.status == "ok"))  # fmt: skip
    if features is not None and features.loudness_lufs is not None:
        return {"loudness": float(features.loudness_lufs),
                **({"range": float(features.loudness_range_lu)} if features.loudness_range_lu is not None else {}),
                **({"peak": float(features.peak_dbfs)} if features.peak_dbfs is not None else {})}  # fmt: skip
    return None


def _from_measured(measured: dict[str, Any] | None) -> dict[str, float] | None:
    measured = measured or {}
    loudness = measured.get("integrated_lufs")
    if not isinstance(loudness, int | float):
        return None
    out = {"loudness": float(loudness)}
    if isinstance(measured.get("loudness_range_lu"), int | float):
        out["range"] = float(measured["loudness_range_lu"])
    peak = measured.get("sample_peak_dbfs", measured.get("true_peak_dbtp"))
    if isinstance(peak, int | float):
        out["peak"] = float(peak)
    return out


def compare_mastering(a: dict[str, float] | None, b: dict[str, float] | None) -> tuple[str, str]:
    """("same" | "different" | "unknown", a sentence) through ``duplicates.mastering_difference``; unknown when either
    side isn't measured (QD23: its None means both "the same" and "not analysed")."""
    from sonara.services.library.duplicates import _Info, mastering_difference

    if a is None or b is None:
        return "unknown", "The mastering can't be compared until both files are analysed."

    def info(m: dict[str, float]) -> _Info:
        return _Info(id=uuid.uuid4(), isrc=None, mbid=None, title_key="", artist_key="", versions=(), duration_s=None,
                     size=None, lossless=False, bitrate=0, sample_rate=0, bit_depth=0, loudness=m.get("loudness"),
                     loudness_range=m.get("range"), peak=m.get("peak"))  # fmt: skip

    difference = mastering_difference(info(a), info(b))
    if difference is None:
        return "same", "Both files measure the same loudness, range and peaks: the same mastering."
    return "different", (f"Another mastering: loudness differs by {difference['loudness_lu']} LU, range by "
                         f"{difference['range_lu']} LU.")  # fmt: skip


def pinned_reference(db: Session, track: Track) -> tuple[uuid.UUID | None, str | None]:
    """The asset whose mastering upgrades must match: the pinned file, else the current (primary) asset. A pinned
    release edition can't be measured: (None, a sentence saying so)."""
    from sonara.services.quality import status

    row = status.get(db, track.id)
    pinned = row.pinned_mastering if row is not None else None
    if pinned and pinned.startswith("file:"):
        with contextlib.suppress(ValueError):
            return uuid.UUID(pinned.split(":", 1)[1]), None
    if pinned and pinned.startswith("edition:"):
        return None, "A release edition is pinned; whether a file is that edition's mastering needs a person."
    return track.primary_audio_file_id, None


def _mastering_of_file(db: Session, track: Track, audio_file_id: uuid.UUID | None) -> tuple[str, str]:
    reference, why = pinned_reference(db, track)
    if reference is None:
        return "unknown", why or "The recording has no current file to compare with."
    if audio_file_id is None or audio_file_id == reference:
        return "same", "It's the reference file itself."
    return compare_mastering(measures(db, reference), measures(db, audio_file_id))


# --- the profile's mastering preference ---------------------------------------------------------------------------

_KIND_NAMES = {"original": "the original mastering", "remastered": "a remaster"}


def track_mastering_kind(db: Session, track: Track) -> tuple[str | None, str]:
    """Whether a recording's metadata says it's the original mastering or a remaster: ("original" | "remastered" |
    None, the basis in a sentence). Only what Sonara has: its title markers and version types, its album's edition
    words and release editions, and its album's release and original years. Nothing found is None, never "original"."""
    from sonara.models import Album, ReleaseEdition
    from sonara.services.collections.catalog import edition_words

    if "remastered" in track_versions(db, track):
        return "remastered", "Its title or version type says remastered."
    album = db.get(Album, track.album_id) if track.album_id is not None else None
    if album is None:
        return None, "Nothing Sonara has says whether it's the original mastering or a remaster."
    kinds = set(edition_words(album.title)[1])
    for edition_kinds in db.scalars(
        select(ReleaseEdition.edition_kinds).where(ReleaseEdition.album_id == album.id)
    ):
        kinds |= set(edition_kinds or [])
    if "remastered" in kinds:
        return "remastered", f"Its album, “{album.title}”, is a remastered edition."
    if "original" in kinds:
        return "original", f"Its album, “{album.title}”, is the original edition."
    if album.original_year and album.release_year:
        if album.release_year == album.original_year:
            return "original", f"Its album is the first release ({album.release_year})."
        if album.release_year > album.original_year:
            return None, (f"Its album is a {album.release_year} release of music first released in "
                          f"{album.original_year}; whether it was remastered isn't known.")  # fmt: skip
    return (
        None,
        "Nothing in its title, album or release years says whether it's the original mastering or a remaster.",
    )


def candidate_mastering_kind(db: Session, track: Track,
                             candidate: QualityUpgradeCandidate) -> tuple[str | None, str]:  # fmt: skip
    """What a candidate is said to be: a duplicate's recording by its own metadata, anything else by its title (and a
    file's tags). A title without a marker doesn't make a candidate the original."""
    from sonara.models import Track as TrackModel

    if candidate.source == "duplicate" and candidate.related_track_id is not None:
        other = db.get(TrackModel, candidate.related_track_id)
        if other is not None:
            return track_mastering_kind(db, other)
    if candidate.source == "library":
        return (
            None,
            "It's another file of this recording: only measuring both files tells their masterings apart.",
        )
    evidence = (candidate.match or {}).get("evidence") or {}
    tags = evidence.get("tags") if isinstance(evidence.get("tags"), dict) else None
    if "remastered" in title_versions(candidate.title, tags):
        return "remastered", "Its title says remastered."
    return None, "Its title doesn't say (that doesn't make it the original)."


def mastering_preference(db: Session, track: Track, candidate: QualityUpgradeCandidate,
                         preference: str) -> dict[str, Any] | None:  # fmt: skip
    """The profile's ``mastering.preference`` applied to a candidate: ``{preference, candidate, current, wanted,
    effect, note}`` or None when the preference doesn't change anything (``keep_current``, ``any``, or a pinned
    mastering, which wins). ``effect``: ``exclude`` (known to be the mastering the profile doesn't want while the
    current file is known to be the one it wants), ``review`` (known unwanted, the current file unknown: a person
    decides), ``preferred`` (the mastering the profile wants, the current file isn't known to be: still a person's
    decision, never automatic) or ``none`` (nothing known changes the decision; the note says what's unknown)."""
    from sonara.services.quality import status

    if preference not in _KIND_NAMES:
        return None
    row = status.get(db, track.id)
    if row is not None and row.pinned_mastering:
        return None
    wanted = _KIND_NAMES[preference]
    theirs, their_basis = candidate_mastering_kind(db, track, candidate)
    ours, our_basis = track_mastering_kind(db, track)
    out: dict[str, Any] = {"preference": preference, "candidate": theirs, "current": ours,
                           "wanted": None if theirs is None else theirs == preference}  # fmt: skip
    if theirs is None:
        return {**out, "effect": "none",
                "note": f"The profile prefers {wanted}; whether this one is isn't known. {their_basis}"}  # fmt: skip
    if theirs == ours:
        return {**out, "effect": "none", "note": f"It's {_KIND_NAMES[theirs]}, like the current file."}
    if theirs == preference:
        return {**out, "effect": "preferred",
                "note": (f"It's {wanted}, which the profile prefers. {their_basis} Another mastering is still a "
                         "person's decision: keep both is offered.")}  # fmt: skip
    if ours == preference:
        return {
            **out,
            "effect": "exclude",
            "note": f"It's {_KIND_NAMES[theirs]}; the profile prefers {wanted}, which the current file is.",
        }
    return {**out, "effect": "review",
            "note": (f"It's {_KIND_NAMES[theirs]} and the profile prefers {wanted}; whether the current file is "
                     f"isn't known. {our_basis} A person decides.")}  # fmt: skip


def wanted_mastering(db: Session, track: Track, preference: str, pinned: str | None) -> tuple[str, str]:
    """Whether the recording's current file is the mastering wanted (``preferred_mastering`` monitoring): ("yes" |
    "no" | "unknown", why). The pinned mastering first (a pinned file compared by measures; a pinned release edition
    by the current file's album), else the profile's preference (``keep_current`` and ``any``: yes)."""
    from sonara.models import ReleaseEdition

    if track.primary_audio_file_id is None:
        return "unknown", "The recording has no current file."
    kind, _, ident = (pinned or "").partition(":")
    if kind == "file":
        try:
            pinned_id = uuid.UUID(ident)
        except ValueError:
            pinned_id = None
        if pinned_id == track.primary_audio_file_id:
            return "yes", "The current file is the pinned one."
        if pinned_id is not None:
            same, sentence = compare_mastering(
                measures(db, pinned_id), measures(db, track.primary_audio_file_id)
            )
            return {"same": "yes", "different": "no"}.get(same, "unknown"), sentence
    if kind == "edition":
        with contextlib.suppress(ValueError):
            edition = db.get(ReleaseEdition, uuid.UUID(ident))
            if edition is not None and edition.album_id is not None and edition.album_id == track.album_id:
                return "yes", "The current file is from the pinned release edition."
        return "unknown", "Whether the current file is the pinned edition's mastering needs a person."
    if preference not in _KIND_NAMES:
        return "yes", "The profile keeps the current mastering."
    ours, basis = track_mastering_kind(db, track)
    if ours is None:
        return "unknown", basis
    return ("yes" if ours == preference else "no"), basis


# --- identity before a download ------------------------------------------------------------------------------------


def identity(db: Session, track_id: uuid.UUID, candidate: QualityUpgradeCandidate) -> MatchResult:
    """Before a download, on the candidate's title, claims and provider metadata."""
    track = _track(db, track_id)
    evidence: dict[str, Any] = dict((candidate.match or {}).get("evidence") or {})
    if candidate.source == "library":
        mastering, why = _mastering_of_file(db, track, candidate.audio_file_id)
        return MatchResult("same", 1.0, mastering, "library",  # type: ignore[arg-type]
                           ("Another file of this recording.", why))  # fmt: skip
    if candidate.source == "duplicate":
        return _duplicate_identity(db, track, candidate, evidence)
    if candidate.source == "inbox":
        return _inbox_identity(db, track, candidate, evidence)
    return _provider_identity(db, track, candidate, evidence)


def _duplicate_identity(db: Session, track: Track, candidate: QualityUpgradeCandidate,
                        evidence: dict[str, Any]) -> MatchResult:  # fmt: skip
    from sonara.models import Track as TrackModel

    other = db.get(TrackModel, candidate.related_track_id) if candidate.related_track_id else None
    if other is None:
        return MatchResult(
            "review", 0.0, "unknown", "duplicate", ("The other copy is no longer in the library.",)
        )
    veto = version_veto(db, track_versions(db, track), track_versions(db, other))
    if veto is not None:
        return veto
    timing = _duration_check(track.duration_ms, other.duration_ms)
    if timing is not None:
        return timing
    reference, why = pinned_reference(db, track)
    if reference is None:
        mastering, sentence = "unknown", why or ""
    else:
        mastering, sentence = compare_mastering(
            measures(db, reference),
            measures(db, other.primary_audio_file_id) if other.primary_audio_file_id else None,
        )
    confidence = float(evidence.get("confidence") or 0.9)
    return MatchResult("same", min(1.0, confidence), mastering, "duplicate",  # type: ignore[arg-type]
                       ("Duplicate detection found the same recording in better quality.", sentence))  # fmt: skip


def _inbox_identity(db: Session, track: Track, candidate: QualityUpgradeCandidate,
                    evidence: dict[str, Any]) -> MatchResult:  # fmt: skip
    if int(evidence.get("duplicate_tier") or 0) != 2:
        return MatchResult("review", 0.5, "unknown", "inbox",
                           ("The Inbox didn't match this file to the recording by its fingerprint.",))  # fmt: skip
    veto = version_veto(db, track_versions(db, track), title_versions(candidate.title, evidence.get("tags")))
    if veto is not None:
        return veto
    timing = _duration_check(track.duration_ms, (candidate.claimed or {}).get("duration_ms"))
    if timing is not None:
        return timing
    return MatchResult("same", 0.95, "unknown", "fingerprint",
                       ("Its fingerprint matches this recording.",
                        "The mastering can't be compared until the file is analysed."))  # fmt: skip


def _provider_identity(db: Session, track: Track, candidate: QualityUpgradeCandidate,
                       evidence: dict[str, Any]) -> MatchResult:  # fmt: skip
    from sonara.services import matching
    from sonara.services.settings import MatchingSettings, get_group

    veto = version_veto(db, track_versions(db, track), title_versions(candidate.title))
    if veto is not None and veto.verdict == "different":
        return veto
    claimed_ms = (candidate.claimed or {}).get("duration_ms")
    duration_ms = int(claimed_ms) if isinstance(claimed_ms, int | float) else None
    if duration_ms is None and isinstance(evidence.get("duration_s"), int | float):
        duration_ms = int(evidence["duration_s"] * 1000)
    timing = _duration_check(track.duration_ms, duration_ms)
    if timing is not None and timing.verdict == "different":
        return timing
    artist = evidence.get("artist") or evidence.get("channel")
    ref = matching.TrackRef(title=track.title, artists=tuple(a.name for a in track.primary_artists),
                            album=track.album.title if track.album is not None else None,
                            duration_ms=track.duration_ms, isrc=track.isrc)  # fmt: skip
    found = matching.Candidate(title=candidate.title or "", artists=[str(artist)] if artist else [], album=None,
                               duration_ms=duration_ms)  # fmt: skip
    scored = matching.score(ref, found)
    cfg = get_group(db, "matching", MatchingSettings)
    mastering = veto.mastering if veto is not None else "unknown"
    reasons: list[str] = []
    mismatch = scored.factors.get("version_mismatch")
    if isinstance(mismatch, list) and mismatch:
        return MatchResult("different", 0.0, "unknown", "version",
                           (f"It's another version ({_names([str(m) for m in mismatch])}).",))  # fmt: skip
    if scored.score >= cfg.auto_threshold and not scored.factors.get("fuzzy_title"):
        verdict = "same"
        reasons.append(f"Its title, artist and length match this recording (match score {scored.score}).")
    elif scored.score >= cfg.review_threshold or (not artist and _number(scored.factors.get("title")) >= 0.9):
        verdict = "review"
        reasons.append(f"It looks close, but not close enough to be sure (match score {scored.score}).")
    else:
        return MatchResult("different", scored.score / 100, "unknown", "title_duration",
                           (f"It doesn't look like this recording (match score {scored.score}).",))  # fmt: skip
    if duration_ms is None and verdict == "same":
        verdict = "review"
        reasons.append("Its length isn't known.")
    for extra in (veto, timing):
        if extra is not None:
            verdict = "review"
            reasons.extend(extra.reasons)
    if mastering == "unknown":
        reasons.append("Its mastering is checked once the file is downloaded and measured.")
    return MatchResult(verdict, scored.score / 100, mastering, "title_duration", tuple(reasons))  # type: ignore[arg-type]


# --- after a download ----------------------------------------------------------------------------------------------


def staged(db: Session, track_id: uuid.UUID, path: Path, outcome: AnalysisOutcome | None, *,
           candidate: QualityUpgradeCandidate | None = None) -> MatchResult:  # fmt: skip
    """QL's pipeline, after download: the measured staged file (fingerprint, duration, QA's analysis ``outcome`` for
    the mastering comparison) against the recording's current asset. "review" or mastering "different"/"unknown"
    stops the pipeline for approval."""
    from sonara.models import RecordingFingerprint
    from sonara.services.analysis import fingerprint as fp
    from sonara.services.inbox import fileops
    from sonara.services.inbox import service as inbox
    from sonara.services.library.tags import UnreadableAudio, read_metadata

    track = _track(db, track_id)
    try:
        meta = read_metadata(path)
    except (UnreadableAudio, OSError) as exc:
        return MatchResult(
            "review", 0.0, "unknown", "unreadable", (f"The downloaded file can't be read: {exc}"[:300],)
        )
    measured_ms = (
        outcome.measured.get("duration_ms") if outcome is not None and outcome.status == "ok" else None
    )
    duration_ms = int(measured_ms) if isinstance(measured_ms, int | float) else meta.duration_ms
    reasons: list[str] = []
    verdict = "same"
    confidence = 0.0
    method = "fingerprint"

    raw = None
    seconds = (duration_ms or 0) / 1000
    if fp.fpcalc_binary() is not None:
        with contextlib.suppress(fp.FingerprintError, OSError):
            fp_seconds, raw = fp.fingerprint_file(path)
            seconds = fp_seconds or seconds
    duplicate = inbox.find_duplicate(db, fileops.checksum(path), raw, seconds, path.stat().st_size)
    if duplicate is not None and duplicate[0] == track.id:
        confidence = 1.0 if duplicate[1] == 1 else 0.95
        reasons.append("It's byte for byte a file this recording already has." if duplicate[1] == 1
                       else "Its fingerprint matches this recording.")  # fmt: skip
    elif duplicate is not None:
        verdict, confidence, method = "review", 0.3, "fingerprint"
        reasons.append("It sounds like another recording in the library.")
    elif raw is None:
        verdict, confidence, method = "review", 0.5, "title_duration"
        reasons.append(
            "No fingerprint could be computed here (fpcalc isn't installed), so a person confirms it."
        )
    else:
        has_print = db.scalar(select(exists().where(RecordingFingerprint.track_id == track.id)))
        if has_print:
            return MatchResult("different", 0.0, "unknown", "fingerprint",
                               ("Its fingerprint doesn't match this recording.",))  # fmt: skip
        verdict, confidence, method = "review", 0.5, "title_duration"
        reasons.append("This recording has no fingerprint to compare with.")

    theirs = title_versions(meta.title or (candidate.title if candidate is not None else None), meta.raw)
    veto = version_veto(db, track_versions(db, track), theirs)
    if veto is not None and veto.verdict == "different":
        return veto
    timing = _duration_check(track.duration_ms, duration_ms)
    if timing is not None and timing.verdict == "different":
        return timing
    for extra in (veto, timing):
        if extra is not None:
            verdict = "review"
            reasons.extend(extra.reasons)

    reference, why = pinned_reference(db, track)
    staged_measures = (
        _from_measured(outcome.measured) if outcome is not None and outcome.status == "ok" else None
    )
    if veto is not None and veto.mastering == "different":
        mastering, sentence = "different", "Its title says it's mastered or mixed again."
    elif reference is None:
        mastering, sentence = "unknown", why or "The recording has no current file to compare with."
    else:
        mastering, sentence = compare_mastering(measures(db, reference), staged_measures)
    reasons.append(sentence)
    return MatchResult(verdict, confidence, mastering, method, tuple(reasons))  # type: ignore[arg-type]


__all__ = ["candidate_mastering_kind", "compare_mastering", "identity", "mastering_preference", "measures",
           "pinned_reference", "staged", "title_versions", "track_mastering_kind", "track_versions", "version_veto",
           "wanted_mastering"]  # fmt: skip
