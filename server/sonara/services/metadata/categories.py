"""Moods, listening activities and languages: classification with source and confidence, plus review.

Moods and activities come from tags (the file's MOOD tag, MusicBrainz tags), from local audio analysis
(``analysis``) and from rules over genres, moods and audio features (``rules``). Subjective inferences get
modest confidence: automatic assignments at or above 0.5 count; those between 0.35 and 0.5 are only
*suggestions* waiting for review. A person can accept or dismiss a single suggestion (``accepted`` /
``dismissed`` rows), or lock the whole list in the editor (``user`` rows replace everything automatic).

Languages: a file's LANGUAGE tag is *known*; MusicBrainz release language, the title's writing system and
instrumental markers are *inferred*. An artist's nationality is never used. ``zxx`` means instrumental,
``mul`` mixed; no language at all means unknown.
"""

from __future__ import annotations

import re
import unicodedata
import uuid
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import ColumnElement, and_, case, delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, aliased

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.sql import in_values
from sonara.models import (
    AudioFeatures,
    Genre,
    MetadataLock,
    Mood,
    MoodAlias,
    Track,
    TrackGenre,
    TrackLanguage,
    TrackMood,
    TrackSource,
)
from sonara.services.metadata.genres import GenreIndex, split_values

EFFECTIVE_MIN = 0.5
REVIEW_MIN = 0.35
DECISIONS = ("user", "accepted", "dismissed")
TAG_CONFIDENCE = {"embedded": 0.9, "musicbrainz": 0.7, "lastfm": 0.6}
KIND_FIELD = {"mood": "moods", "activity": "activities"}
_TOKENS = re.compile(r"[^\W_]+")
_LANG = re.compile(r"^[a-z]{2,3}(-[A-Za-z0-9]{2,8})*$")
# ISO 639-2/3 -> 639-1 for common languages, plus English names found in tags.
_ISO3 = {
    "eng": "en", "jpn": "ja", "kor": "ko", "fre": "fr", "fra": "fr", "ger": "de", "deu": "de", "spa": "es",
    "ita": "it", "por": "pt", "rus": "ru", "chi": "zh", "zho": "zh", "cmn": "zh", "yue": "yue", "swe": "sv",
    "nor": "no", "nob": "nb", "nno": "nn", "dan": "da", "fin": "fi", "dut": "nl", "nld": "nl", "pol": "pl",
    "tur": "tr", "ara": "ar", "heb": "he", "hin": "hi", "gre": "el", "ell": "el", "tha": "th", "vie": "vi",
    "ind": "id", "ukr": "uk", "cze": "cs", "ces": "cs", "hun": "hu", "rum": "ro", "ron": "ro", "ice": "is",
    "isl": "is", "gle": "ga", "wel": "cy", "cym": "cy", "lat": "la", "per": "fa", "fas": "fa", "urd": "ur",
    "tgl": "tl", "fil": "fil", "may": "ms", "msa": "ms", "cat": "ca", "glg": "gl", "baq": "eu", "eus": "eu",
    "srp": "sr", "hrv": "hr", "bul": "bg", "slo": "sk", "slk": "sk", "slv": "sl", "est": "et", "lav": "lv",
    "lit": "lt", "geo": "ka", "kat": "ka", "arm": "hy", "hye": "hy", "swa": "sw", "afr": "af",
}  # fmt: skip
_NAMES = {
    "english": "en", "japanese": "ja", "korean": "ko", "french": "fr", "german": "de", "spanish": "es",
    "italian": "it", "portuguese": "pt", "russian": "ru", "chinese": "zh", "mandarin": "zh", "cantonese": "yue",
    "swedish": "sv", "norwegian": "no", "danish": "da", "finnish": "fi", "dutch": "nl", "polish": "pl",
    "turkish": "tr", "arabic": "ar", "hebrew": "he", "hindi": "hi", "greek": "el", "thai": "th",
    "vietnamese": "vi", "indonesian": "id", "ukrainian": "uk", "czech": "cs", "hungarian": "hu",
    "romanian": "ro", "icelandic": "is", "irish": "ga", "welsh": "cy", "latin": "la", "persian": "fa",
    "instrumental": "zxx", "none": "zxx", "multiple": "mul", "mixed": "mul",
}  # fmt: skip
_SCRIPTS: tuple[tuple[str, str, float], ...] = (
    ("HANGUL", "ko", 0.7),
    ("HIRAGANA", "ja", 0.75),
    ("KATAKANA", "ja", 0.75),
    ("THAI", "th", 0.7),
    ("GREEK", "el", 0.65),
    ("HEBREW", "he", 0.65),
    ("GEORGIAN", "ka", 0.65),
    ("ARMENIAN", "hy", 0.65),
)


def mood_key(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value)
    text = "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold().replace("&", " and ")
    return "".join(_TOKENS.findall(text))[:80]


def normalize_language(value: str) -> str | None:
    raw = value.strip()
    lowered = raw.lower()
    if lowered in _NAMES:
        return _NAMES[lowered]
    if lowered in _ISO3:
        return _ISO3[lowered]
    if lowered in ("und", "", "unknown"):
        return None
    base, *rest = raw.replace("_", "-").split("-")
    code = "-".join([base.lower(), *rest])
    return code if _LANG.match(code) else None


# --- taxonomy -------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class MoodIndex:
    keys: dict[str, uuid.UUID] = field(default_factory=dict)
    by_slug: dict[str, uuid.UUID] = field(default_factory=dict)
    kinds: dict[uuid.UUID, str] = field(default_factory=dict)

    @classmethod
    def load(cls, db: Session) -> MoodIndex:
        index = cls()
        for mood_id, name, slug, kind in db.execute(select(Mood.id, Mood.name, Mood.slug, Mood.kind)):
            index.keys.setdefault(mood_key(name), mood_id)
            index.by_slug[slug] = mood_id
            index.kinds[mood_id] = kind
        for alias, mood_id in db.execute(select(MoodAlias.alias, MoodAlias.mood_id)):
            index.keys[alias] = mood_id
        return index


def list_moods(db: Session) -> list[tuple[Mood, int]]:
    moods = list(db.scalars(select(Mood).order_by(Mood.kind, Mood.position, Mood.name)))
    counts: dict[uuid.UUID, int] = defaultdict(int)
    available = set(db.scalars(select(Track.id).where(Track.available.is_(True))))
    for _track_id, ids in effective_moods(db, list(available)).items():
        for mood_id in ids:
            counts[mood_id] += 1
    return [(m, counts.get(m.id, 0)) for m in moods]


def get_mood(db: Session, mood_id: uuid.UUID) -> Mood:
    mood = db.get(Mood, mood_id)
    if mood is None:
        raise NotFound("Mood or activity not found.")
    return mood


# --- rules ----------------------------------------------------------------------------------------------------


def _genre_slugs(db: Session, track_ids: Sequence[uuid.UUID], index: GenreIndex) -> dict[uuid.UUID, set[str]]:
    slugs = {gid: slug for gid, slug in db.execute(select(Genre.id, Genre.slug)).all()}  # noqa: C416
    out: dict[uuid.UUID, set[str]] = defaultdict(set)
    for track_id, genre_id in db.execute(
        select(TrackGenre.track_id, TrackGenre.genre_id).where(in_values(TrackGenre.track_id, track_ids))
    ):
        cursor: uuid.UUID | None = genre_id
        while cursor is not None:  # a sub-genre also counts as its ancestors
            if cursor in slugs:
                out[track_id].add(slugs[cursor])
            cursor = index.parents.get(cursor)
    return out


def analysis_moods(f: AudioFeatures) -> dict[str, float]:
    """Moods suggested by audio features alone (deliberately modest confidence)."""
    out: dict[str, float] = {}
    e, d, bpm = f.energy, f.danceability, f.bpm
    if e is None:
        return out
    major, minor = f.mode == "major", f.mode == "minor"
    bright = f.brightness_hz or 0.0
    if e >= 0.7:
        out["energetic"] = min(0.7, 0.4 + (e - 0.7))
    if e <= 0.25 and (bpm is None or bpm < 100):
        out["peaceful"] = 0.5
    elif e <= 0.45 and (bpm is None or bpm < 110):
        out["relaxed"] = 0.45
    if e >= 0.85 and bright >= 2500 and (f.loudness_lufs or -99) >= -9:
        out["aggressive"] = 0.45
    if major and e >= 0.5 and (d or 0) >= 0.55:
        out["happy"] = 0.42
    if minor and e <= 0.45:
        out["melancholic"] = 0.42
    if minor and bright < 1500 and 0.3 <= e <= 0.8:
        out["dark"] = 0.38
    if f.onset_rate is not None and f.onset_rate < 1.0 and e <= 0.5:
        out["atmospheric"] = 0.4
    if major and e >= 0.6 and bpm is not None and 115 <= bpm <= 140:
        out["uplifting"] = 0.38
    return out


def activity_rules(f: AudioFeatures | None, genres: set[str], moods: set[str]) -> dict[str, float]:
    out: dict[str, float] = {}

    def add(slug: str, value: float) -> None:
        out[slug] = max(out.get(slug, 0.0), min(value, 0.9))

    e = f.energy if f else None
    d = (f.danceability if f else None) or 0.0
    bpm = f.bpm if f else None
    loud = (f.loudness_lufs if f else None) or -99.0
    onset = f.onset_rate if f else None
    if "video-game-music" in genres:
        add("gaming", 0.85)
    if e is not None:
        if {"electronic", "synthwave", "edm"} & genres and e >= 0.6:
            add("gaming", 0.5)
        if e >= 0.7 and bpm is not None and 115 <= bpm <= 165:
            add("exercising", 0.6 + (0.1 if d > 0.6 else 0.0) + (0.1 if "energetic" in moods else 0.0))
        if d >= 0.65 and e >= 0.6:
            add("parties", 0.55)
        if {"house", "edm", "dance-pop", "techno", "trance"} & genres and e >= 0.5:
            add("parties", 0.6)
        if 0.5 <= e <= 0.85 and bpm is not None and 90 <= bpm <= 140:
            add("driving", 0.5 + (0.05 if {"rock", "pop", "synthwave"} & genres else 0.0))
        if e <= 0.4 and {"ambient", "classical", "instrumental", "soundtrack"} & genres:
            add("studying", 0.6)
        if e <= 0.3 and onset is not None and onset < 2:
            add("studying", 0.45)
        if 0.3 <= e <= 0.6 and d < 0.7:
            add("working", 0.45)
        if e <= 0.5 and {"instrumental", "ambient", "electronic"} & genres:
            add("working", 0.5)
        if e <= 0.2 and loud <= -18 and (bpm is None or bpm < 90):
            add("sleeping", 0.6)
        if e <= 0.3 and "ambient" in genres:
            add("sleeping", 0.55)
        if e <= 0.4:
            add("relaxing", 0.45)
        if 0.25 <= e <= 0.55 and onset is not None and onset < 3:
            add("background-listening", 0.45)
    if "focused" in moods:
        add("studying", 0.7)
        add("working", 0.55)
    if {"relaxed", "peaceful"} & moods:
        add("relaxing", 0.6)
    if "peaceful" in moods:
        add("sleeping", 0.5)
    if {"ambient", "jazz", "soundtrack"} & genres:
        add("background-listening", 0.5)
    if {"dark", "atmospheric", "melancholic", "dreamy"} & moods and (e is None or e <= 0.55):
        add("late-night-listening", 0.5)
    if {"jazz", "ambient", "synthwave"} & genres:
        add("late-night-listening", 0.45)
    if "energetic" in moods and "exercising" not in out:
        add("exercising", 0.45)
    return out


def _features_by_track(db: Session, track_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, AudioFeatures]:
    rows = db.execute(
        select(Track.id, AudioFeatures)
        .join(AudioFeatures, AudioFeatures.audio_file_id == Track.primary_audio_file_id)
        .where(in_values(Track.id, track_ids), AudioFeatures.status == "ok")
    ).all()
    return dict(rows)


def _locked(db: Session, track_ids: Sequence[uuid.UUID], names: Sequence[str]) -> dict[uuid.UUID, set[str]]:
    out: dict[uuid.UUID, set[str]] = defaultdict(set)
    for entity_id, name in db.execute(
        select(MetadataLock.entity_id, MetadataLock.field).where(
            MetadataLock.entity_type == "track",
            in_values(MetadataLock.entity_id, track_ids),
            MetadataLock.field.in_(names),
        )
    ):
        out[entity_id].add(name)
    return out


def _put(found: dict[tuple[uuid.UUID, str], float], locked: set[str], moods: MoodIndex, mood_id: uuid.UUID,
         source: str, confidence: float) -> None:  # fmt: skip
    if KIND_FIELD[moods.kinds[mood_id]] in locked:
        return  # the person chose this track's list; automatic values don't apply
    key = (mood_id, source)
    found[key] = max(found.get(key, 0.0), round(confidence, 3))


def classify_tracks(db: Session, track_ids: Sequence[uuid.UUID], *, infer: bool | None = None) -> None:
    """Recompute automatic moods, activities and languages for tracks."""
    ids = list(dict.fromkeys(track_ids))
    if not ids:
        return
    if infer is None:
        from sonara.services.settings import BackgroundSettings, get_group

        infer = get_group(db, "background", BackgroundSettings).auto_categorize
    moods = MoodIndex.load(db)
    genres_index = GenreIndex.load(db)
    locks = _locked(db, ids, ["moods", "activities", "languages"])
    features = _features_by_track(db, ids)
    genre_slugs = _genre_slugs(db, ids, genres_index)
    slug_of = {mood_id: slug for slug, mood_id in moods.by_slug.items()}
    sources: dict[uuid.UUID, list[tuple[str, dict[str, Any]]]] = defaultdict(list)
    for track_id, source, values in db.execute(
        select(TrackSource.track_id, TrackSource.source, TrackSource.values).where(
            in_values(TrackSource.track_id, ids)
        )
    ):
        sources[track_id].append((source, dict(values or {})))
    decisions: dict[uuid.UUID, dict[uuid.UUID, str]] = defaultdict(dict)
    for track_id, mood_id, source in db.execute(
        select(TrackMood.track_id, TrackMood.mood_id, TrackMood.source).where(
            in_values(TrackMood.track_id, ids), TrackMood.source.in_(("accepted", "dismissed"))
        )
    ):
        decisions[track_id][mood_id] = source
    titles = dict(db.execute(select(Track.id, Track.title).where(in_values(Track.id, ids))).all())
    versions = dict(db.execute(select(Track.id, Track.version_tags).where(in_values(Track.id, ids))).all())

    mood_rows: list[dict[str, Any]] = []
    language_rows: list[dict[str, Any]] = []
    for track_id in ids:
        locked = locks.get(track_id, set())
        found: dict[tuple[uuid.UUID, str], float] = {}

        def put(mood: uuid.UUID, source: str, confidence: float) -> None:
            _put(found, locked, moods, mood, source, confidence)  # noqa: B023 - used within this iteration only

        for source, values in sources.get(track_id, []):
            confidence = TAG_CONFIDENCE.get(source)
            if confidence is None:
                continue
            weights = values.get("tag_weights") or {}
            scale = 0.6 if values.get("tag_scope") == "artist" else 1.0  # artist-wide tags say less
            for tag in split_values([*(values.get("moods") or []), *(values.get("tags") or [])]):
                tag_mood = moods.keys.get(mood_key(str(tag)))
                if tag_mood is None:
                    continue
                if source == "lastfm" and isinstance(weights, dict):
                    weight = float(weights.get(tag, 0)) / 100.0 * scale
                    put(tag_mood, source, 0.4 + 0.3 * min(1.0, weight))
                else:
                    put(tag_mood, source, confidence)
        f = features.get(track_id)
        if infer and f is not None:
            for slug, confidence in analysis_moods(f).items():
                if slug in moods.by_slug:
                    put(moods.by_slug[slug], "analysis", confidence)
        if infer:
            strong = {slug_of[m] for (m, _), c in found.items() if c >= EFFECTIVE_MIN and m in slug_of}
            strong |= {
                slug_of[m] for m, d in decisions.get(track_id, {}).items() if d == "accepted" and m in slug_of
            }
            for slug, confidence in activity_rules(f, genre_slugs.get(track_id, set()), strong).items():
                if slug in moods.by_slug:
                    put(moods.by_slug[slug], "rules", confidence)
        mood_rows += [{"track_id": track_id, "mood_id": m, "source": s, "confidence": c}
                      for (m, s), c in found.items() if c >= REVIEW_MIN]  # fmt: skip
        if "languages" not in locked:
            language_rows += _language_rows(
                track_id, sources.get(track_id, []), titles.get(track_id) or "", versions.get(track_id) or [],
                genre_slugs.get(track_id, set()),
            )  # fmt: skip

    db.execute(
        delete(TrackMood).where(in_values(TrackMood.track_id, ids), TrackMood.source.notin_(DECISIONS))
    )
    db.execute(
        delete(TrackLanguage).where(in_values(TrackLanguage.track_id, ids), TrackLanguage.source != "user")
    )
    for start in range(0, len(mood_rows), 1000):
        db.execute(insert(TrackMood).values(mood_rows[start : start + 1000]).on_conflict_do_nothing())
    for start in range(0, len(language_rows), 1000):
        db.execute(insert(TrackLanguage).values(language_rows[start : start + 1000]).on_conflict_do_nothing())


def _language_rows(track_id: uuid.UUID, sources: list[tuple[str, dict[str, Any]]], title: str,
                   versions: list[str], genres: set[str]) -> list[dict[str, Any]]:  # fmt: skip
    rows: dict[tuple[str, str], dict[str, Any]] = {}

    def put(code: str | None, source: str, status: str, confidence: float) -> None:
        if not code:
            return
        key = (code, source)
        if key not in rows or rows[key]["confidence"] < confidence:
            rows[key] = {"track_id": track_id, "language": code[:16], "source": source, "status": status,
                         "confidence": confidence}  # fmt: skip

    for source, values in sources:
        if source == "embedded":
            for raw in values.get("languages") or []:
                for part in re.split(r"[;,/]", str(raw)):
                    put(normalize_language(part), "embedded", "known", 0.95)
        if source == "musicbrainz" and values.get("language"):
            put(normalize_language(str(values["language"])), "musicbrainz", "inferred", 0.6)
    names = {unicodedata.name(ch, "") for ch in title if ch.isalpha()}
    for script, code, confidence in _SCRIPTS:
        if any(n.startswith(script) for n in names):
            put(code, "title", "inferred", confidence)
            break
    if {"instrumental", "karaoke"} & set(versions):
        put("zxx", "title", "inferred", 0.8)
    elif "instrumental" in genres:
        put("zxx", "rules", "inferred", 0.6)
    return list(rows.values())


# --- effective values -------------------------------------------------------------------------------------------


def effective_moods(db: Session, track_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, list[uuid.UUID]]:
    """Mood and activity ids that count for each track."""
    if not track_ids:
        return {}
    kinds = dict(db.execute(select(Mood.id, Mood.kind)).all())
    locks = _locked(db, track_ids, list(KIND_FIELD.values()))
    rows: dict[uuid.UUID, list[tuple[uuid.UUID, str, float]]] = defaultdict(list)
    for chunk_start in range(0, len(track_ids), 5000):
        chunk = list(track_ids[chunk_start : chunk_start + 5000])
        for track_id, mood_id, source, confidence in db.execute(
            select(TrackMood.track_id, TrackMood.mood_id, TrackMood.source, TrackMood.confidence).where(
                in_values(TrackMood.track_id, chunk)
            )
        ):
            rows[track_id].append((mood_id, source, float(confidence)))
    out: dict[uuid.UUID, list[uuid.UUID]] = {}
    for track_id, items in rows.items():
        locked = locks.get(track_id, set())
        dismissed = {m for m, s, _ in items if s == "dismissed"}
        chosen: list[uuid.UUID] = []
        for mood_id, source, confidence in sorted(items, key=lambda i: -i[2]):
            if KIND_FIELD.get(kinds.get(mood_id, ""), "") in locked:
                ok = source == "user"
            else:
                ok = source == "accepted" or (source not in DECISIONS and confidence >= EFFECTIVE_MIN
                                              and mood_id not in dismissed)  # fmt: skip
            if ok and mood_id not in chosen:
                chosen.append(mood_id)
        out[track_id] = chosen
    return out


def suggestions(
    db: Session, track_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, list[tuple[uuid.UUID, str, float]]]:
    if not track_ids:
        return {}
    kinds = dict(db.execute(select(Mood.id, Mood.kind)).all())
    locks = _locked(db, track_ids, list(KIND_FIELD.values()))
    effective = effective_moods(db, track_ids)
    decided: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    rows: dict[uuid.UUID, list[tuple[uuid.UUID, str, float]]] = defaultdict(list)
    for track_id, mood_id, source, confidence in db.execute(
        select(TrackMood.track_id, TrackMood.mood_id, TrackMood.source, TrackMood.confidence).where(
            in_values(TrackMood.track_id, track_ids)
        )
    ):
        if source in DECISIONS:
            decided[track_id].add(mood_id)
        elif REVIEW_MIN <= confidence < EFFECTIVE_MIN:
            rows[track_id].append((mood_id, source, float(confidence)))
    out: dict[uuid.UUID, list[tuple[uuid.UUID, str, float]]] = {}
    for track_id, items in rows.items():
        locked = locks.get(track_id, set())
        best: dict[uuid.UUID, tuple[uuid.UUID, str, float]] = {}
        for mood_id, source, confidence in items:
            if mood_id in decided[track_id] or mood_id in effective.get(track_id, []):
                continue
            if KIND_FIELD.get(kinds.get(mood_id, ""), "") in locked:
                continue
            if mood_id not in best or best[mood_id][2] < confidence:
                best[mood_id] = (mood_id, source, confidence)
        if best:
            out[track_id] = sorted(best.values(), key=lambda i: -i[2])
    return out


def effective_languages(
    db: Session, track_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, list[tuple[str, str, str]]]:
    """(language, status, source) per track: the user's choice, else known, else confident inferences."""
    if not track_ids:
        return {}
    rows: dict[uuid.UUID, list[tuple[str, str, str, float]]] = defaultdict(list)
    for track_id, language, status, source, confidence in db.execute(
        select(
            TrackLanguage.track_id,
            TrackLanguage.language,
            TrackLanguage.status,
            TrackLanguage.source,
            TrackLanguage.confidence,
        ).where(in_values(TrackLanguage.track_id, track_ids))
    ):
        rows[track_id].append((language, status, source, float(confidence)))
    out: dict[uuid.UUID, list[tuple[str, str, str]]] = {}
    for track_id, items in rows.items():
        user = [i for i in items if i[2] == "user"]
        known = [i for i in items if i[1] == "known" and i[2] != "user"]
        inferred = [i for i in items if i[1] == "inferred" and i[3] >= 0.6]
        chosen = user or known or sorted(inferred, key=lambda i: -i[3])[:1]
        seen: dict[str, tuple[str, str, str]] = {}
        for language, status, source, _ in chosen:
            seen.setdefault(language, (language, status, source))
        out[track_id] = list(seen.values())
    return out


def mood_filter(db: Session, mood_id: uuid.UUID) -> ColumnElement[bool]:
    mood = get_mood(db, mood_id)
    lock_name = KIND_FIELD[mood.kind]
    locked = (
        select(MetadataLock.entity_id)
        .where(
            MetadataLock.entity_type == "track",
            MetadataLock.entity_id == Track.id,
            MetadataLock.field == lock_name,
        )
        .exists()
    )
    row = select(TrackMood.track_id).where(TrackMood.track_id == Track.id, TrackMood.mood_id == mood_id)
    user = row.where(TrackMood.source == "user").exists()
    accepted = row.where(TrackMood.source == "accepted").exists()
    dismissed = row.where(TrackMood.source == "dismissed").exists()
    automatic = row.where(TrackMood.source.notin_(DECISIONS), TrackMood.confidence >= EFFECTIVE_MIN).exists()
    return or_(and_(locked, user), and_(~locked, or_(accepted, and_(automatic, ~dismissed))))


def language_filter(language: str) -> ColumnElement[bool]:
    return select(TrackLanguage.track_id).where(
        TrackLanguage.track_id == Track.id, TrackLanguage.language == language,
        or_(TrackLanguage.status == "known", TrackLanguage.confidence >= 0.6),
    ).exists()  # fmt: skip


# --- decisions and editing ----------------------------------------------------------------------------------------


def decide(db: Session, track_id: uuid.UUID, mood_id: uuid.UUID, decision: str | None) -> None:
    """Accept or dismiss one mood/activity for a track, or clear an earlier decision (``None``)."""
    get_mood(db, mood_id)
    db.execute(delete(TrackMood).where(TrackMood.track_id == track_id, TrackMood.mood_id == mood_id,
                                       TrackMood.source.in_(("accepted", "dismissed"))))  # fmt: skip
    from sonara.services.discovery.smart import mark_dirty

    mark_dirty(db)
    if decision is not None:
        if decision not in ("accepted", "dismissed"):
            raise ValidationFailed({"decision": ["accepted or dismissed"]})
        db.execute(insert(TrackMood).values(track_id=track_id, mood_id=mood_id, source=decision,
                                            confidence=1.0 if decision == "accepted" else 0.0))  # fmt: skip


def require_moods(db: Session, ids: Sequence[uuid.UUID], kind: str, field_name: str) -> list[uuid.UUID]:
    unique = list(dict.fromkeys(ids))
    if len(unique) > 20:
        raise ValidationFailed({field_name: ["at most 20"]})
    kinds = dict(db.execute(select(Mood.id, Mood.kind).where(Mood.id.in_(unique))).all()) if unique else {}
    for mood_id in unique:
        if kinds.get(mood_id) != kind:
            raise ValidationFailed({field_name: [f"{mood_id} is not a known {kind}"]})
    return unique


def set_user_moods(db: Session, track_id: uuid.UUID, kind: str, mood_ids: Sequence[uuid.UUID]) -> None:
    kind_ids = select(Mood.id).where(Mood.kind == kind)
    db.execute(delete(TrackMood).where(TrackMood.track_id == track_id, TrackMood.source == "user",
                                       TrackMood.mood_id.in_(kind_ids)))  # fmt: skip
    if mood_ids:
        db.execute(insert(TrackMood).values([{"track_id": track_id, "mood_id": m, "source": "user", "confidence": 1.0}
                                             for m in mood_ids]).on_conflict_do_nothing())  # fmt: skip


def user_moods(db: Session, track_id: uuid.UUID, kind: str) -> list[uuid.UUID]:
    return list(
        db.scalars(
            select(TrackMood.mood_id)
            .join(Mood, Mood.id == TrackMood.mood_id)
            .where(TrackMood.track_id == track_id, TrackMood.source == "user", Mood.kind == kind)
            .order_by(Mood.position)
        )
    )


def require_languages(values: Sequence[str]) -> list[str]:
    out: list[str] = []
    for value in values:
        code = normalize_language(str(value))
        if code is None:
            raise ValidationFailed(
                {"languages": [f"'{value}' is not a language code (e.g. en, ja, pt-BR, zxx)"]}
            )
        if code not in out:
            out.append(code)
    if len(out) > 10:
        raise ValidationFailed({"languages": ["at most 10"]})
    return out


def set_user_languages(db: Session, track_id: uuid.UUID, codes: Sequence[str]) -> None:
    db.execute(
        delete(TrackLanguage).where(TrackLanguage.track_id == track_id, TrackLanguage.source == "user")
    )
    if codes:
        db.execute(insert(TrackLanguage).values([{"track_id": track_id, "language": c, "source": "user",
                                                  "status": "known", "confidence": 1.0} for c in codes]))  # fmt: skip


def user_languages(db: Session, track_id: uuid.UUID) -> list[str]:
    return list(
        db.scalars(
            select(TrackLanguage.language)
            .where(TrackLanguage.track_id == track_id, TrackLanguage.source == "user")
            .order_by(TrackLanguage.language)
        )
    )


def languages_in_effect() -> Any:
    """``(track_id, language)`` of every available track, as a subquery: the rows :func:`effective_languages` chooses (the
    user's own, else the known ones, else the most confident inference of at least 0.6)."""
    tier = case((TrackLanguage.source == "user", 0), (TrackLanguage.status == "known", 1),
                (TrackLanguage.confidence >= 0.6, 2))  # fmt: skip
    ranked = (
        select(TrackLanguage.track_id, TrackLanguage.language, tier.label("tier"),
               func.min(tier).over(partition_by=TrackLanguage.track_id).label("best"),
               func.row_number().over(partition_by=(TrackLanguage.track_id, tier),
                                      order_by=(TrackLanguage.confidence.desc(), TrackLanguage.language)).label("place"))
        .join(Track, Track.id == TrackLanguage.track_id)
        .where(Track.available.is_(True))
        .subquery()
    )  # fmt: skip
    return (
        select(ranked.c.track_id, ranked.c.language)
        .where(ranked.c.tier == ranked.c.best, or_(ranked.c.tier < 2, ranked.c.place == 1))
        .distinct()
        .subquery()
    )


def no_language() -> ColumnElement[bool]:
    """Nothing is known about the track's language, not even an inference too weak to count."""
    return ~select(TrackLanguage.track_id).where(TrackLanguage.track_id == Track.id).exists()


def language_counts(db: Session) -> list[tuple[str, int]]:
    chosen = languages_in_effect()
    rows = db.execute(select(chosen.c.language, func.count()).group_by(chosen.c.language))
    out = sorted(((str(language), int(count)) for language, count in rows), key=lambda kv: (-kv[1], kv[0]))
    unknown = _available(db, no_language())
    if unknown:
        out.append(("und", unknown))
    return out


def _available(db: Session, condition: ColumnElement[bool]) -> int:
    return int(db.scalar(select(func.count(Track.id)).where(Track.available.is_(True), condition)) or 0)


def mood_to_review() -> ColumnElement[bool]:
    """The track has a mood or activity waiting for review: what :func:`suggestions` lists."""
    other = aliased(TrackMood)
    settled = select(other.track_id).where(
        other.track_id == TrackMood.track_id, other.mood_id == TrackMood.mood_id,
        or_(other.source.in_(DECISIONS), other.confidence >= EFFECTIVE_MIN)).exists()  # fmt: skip
    locked = select(MetadataLock.entity_id).where(
        MetadataLock.entity_type == "track", MetadataLock.entity_id == TrackMood.track_id,
        MetadataLock.field == case(KIND_FIELD, value=Mood.kind)).exists()  # fmt: skip
    return Track.id.in_(
        select(TrackMood.track_id).join(Mood, Mood.id == TrackMood.mood_id)
        .where(TrackMood.source.not_in(DECISIONS), TrackMood.confidence >= REVIEW_MIN,
               TrackMood.confidence < EFFECTIVE_MIN, ~settled, ~locked))  # fmt: skip


def review_counts(db: Session) -> dict[str, int]:
    from sonara.models import TrackEnrichment

    return {
        "enrichment": int(
            db.scalar(
                select(func.count()).select_from(TrackEnrichment).where(TrackEnrichment.status == "review")
            )
            or 0
        ),
        "genres": int(
            db.scalar(select(func.count()).select_from(Genre).where(Genre.needs_review.is_(True))) or 0
        ),
        "moods": _available(db, mood_to_review()),
        "unknown_language": _available(db, no_language()),
    }
