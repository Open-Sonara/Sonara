"""Recording version preferences and where they apply (search, imports, recommendations, radio, mixes, smart
playlists, automatic matching).

* ``excluded_types``: recordings of these types are never picked automatically (imports, matching, mixes,
  radio, smart playlists without a version rule) and rank last in search. They stay in the library.
* ``mode``: ``include_all`` (no preference), ``prefer_original`` or ``prefer_types`` (``preferred_types``, in
  order). When several versions of one composition compete — in a mix, a radio station, or, with
  ``substitute_in_imports``, an imported playlist — the preferred one is chosen.
* ``explicit``: ``any``, ``explicit`` or ``clean`` versions first.
* ``separate_versions``: different versions of one composition are kept apart in mixes, radio and shuffle.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.models import (
    RecordingRelationship,
    RecordingVersionAssignment,
    Track,
    User,
    UserVersionPreferences,
)

MODES = ("include_all", "prefer_original", "prefer_types")
EXPLICIT = ("any", "explicit", "clean")


@dataclass(slots=True)
class Prefs:
    mode: str = "include_all"
    preferred_types: list[str] = field(default_factory=list)
    excluded_types: list[str] = field(default_factory=list)
    explicit: str = "any"
    separate_versions: bool = False
    substitute_in_imports: bool = False

    @property
    def neutral(self) -> bool:
        return (self.mode == "include_all" and not self.excluded_types and self.explicit == "any"
                and not self.separate_versions)  # fmt: skip

    def excluded(self, slugs: Iterable[str]) -> bool:
        return bool(set(slugs) & set(self.excluded_types))

    def rank(self, slugs: Iterable[str], explicit: bool | None = None) -> tuple[int, int]:
        """Lower is better: (version preference, explicit preference)."""
        kinds = set(slugs)
        if self.excluded(kinds):
            version = 99
        elif self.mode == "prefer_types" and self.preferred_types:
            hits = [self.preferred_types.index(s) for s in kinds if s in self.preferred_types]
            version = (
                min(hits) if hits else len(self.preferred_types) + (0 if not (kinds - {"original"}) else 1)
            )
        elif self.mode == "prefer_original":
            version = 0 if not (kinds - {"original", "remastered", "explicit", "clean"}) else 1
        else:
            version = 0
        wanted = {"explicit": True, "clean": False}.get(self.explicit)
        is_clean = "clean" in kinds or explicit is False
        is_explicit = "explicit" in kinds or explicit is True
        if wanted is None:
            explicit_rank = 0
        elif wanted:
            explicit_rank = 0 if is_explicit else 1
        else:
            explicit_rank = 0 if is_clean else 1
        return version, explicit_rank


def load(db: Session, user: User | uuid.UUID | None) -> Prefs:
    if user is None:
        return Prefs()
    user_id = user if isinstance(user, uuid.UUID) else user.id
    row = db.get(UserVersionPreferences, user_id)
    if row is None:
        return Prefs()
    return Prefs(mode=row.mode, preferred_types=list(row.preferred_types or []),
                 excluded_types=list(row.excluded_types or []), explicit=row.explicit,
                 separate_versions=row.separate_versions, substitute_in_imports=row.substitute_in_imports)  # fmt: skip


def save(db: Session, user: User, data: dict[str, Any]) -> Prefs:
    from sonara.services.versions.service import types_map

    current = load(db, user)
    values = {
        "mode": data.get("mode", current.mode),
        "preferred_types": list(dict.fromkeys(data.get("preferred_types", current.preferred_types) or [])),
        "excluded_types": list(dict.fromkeys(data.get("excluded_types", current.excluded_types) or [])),
        "explicit": data.get("explicit", current.explicit),
        "separate_versions": bool(data.get("separate_versions", current.separate_versions)),
        "substitute_in_imports": bool(data.get("substitute_in_imports", current.substitute_in_imports)),
    }
    if values["mode"] not in MODES:
        raise ValidationFailed({"mode": [f"one of {', '.join(MODES)}"]})
    if values["explicit"] not in EXPLICIT:
        raise ValidationFailed({"explicit": [f"one of {', '.join(EXPLICIT)}"]})
    known = types_map(db)
    for name in ("preferred_types", "excluded_types"):
        unknown = [s for s in values[name] if s not in known]
        if unknown:
            raise ValidationFailed({name: [f"unknown version types: {', '.join(unknown)}"]})
        if len(values[name]) > 40:
            raise ValidationFailed({name: ["at most 40 types"]})
    both = set(values["preferred_types"]) & set(values["excluded_types"])
    if both:
        raise ValidationFailed({"excluded_types": [f"also preferred: {', '.join(sorted(both))}"]})
    if values["mode"] == "prefer_types" and not values["preferred_types"]:
        raise ValidationFailed({"preferred_types": ["choose at least one type to prefer"]})
    row = db.get(UserVersionPreferences, user.id)
    if row is None:
        row = UserVersionPreferences(user_id=user.id)
        db.add(row)
    for key, value in values.items():
        setattr(row, key, value)
    db.flush()
    from sonara.services import hooks

    hooks.preference_changed(db, user.id, "versions", {k: getattr(current, k) for k in values}, values)
    from sonara.services.discovery import recommend
    from sonara.services.discovery.smart import mark_dirty

    recommend.forget(user)  # mixes are rebuilt with the new preferences
    mark_dirty(db, owner_id=user.id)  # and smart playlists without version rules drop excluded versions
    return load(db, user)


# --- helpers used across features -------------------------------------------------------------------------------


def excluded_track_ids(db: Session, prefs: Prefs) -> set[uuid.UUID]:
    if not prefs.excluded_types:
        return set()
    return set(db.scalars(select(RecordingVersionAssignment.track_id).where(
        RecordingVersionAssignment.version_slug.in_(prefs.excluded_types),
        RecordingVersionAssignment.status != "rejected")))  # fmt: skip


def exclusion_filter(prefs: Prefs) -> Any:
    """SQL condition: the track has none of the excluded types (``None`` when nothing is excluded)."""
    if not prefs.excluded_types:
        return None
    return (
        ~select(RecordingVersionAssignment.track_id)
        .where(
            RecordingVersionAssignment.track_id == Track.id,
            RecordingVersionAssignment.version_slug.in_(prefs.excluded_types),
            RecordingVersionAssignment.status != "rejected",
        )
        .exists()
    )


def collapse(track_ids: list[uuid.UUID], compositions: dict[uuid.UUID, uuid.UUID],
             types: dict[uuid.UUID, list[str]], prefs: Prefs) -> list[uuid.UUID]:  # fmt: skip
    """Keep one version per composition (the preferred one, at the position of the first version seen)."""
    groups: dict[uuid.UUID, list[uuid.UUID]] = {}
    for track_id in track_ids:
        comp = compositions.get(track_id)
        if comp is not None:
            groups.setdefault(comp, []).append(track_id)
    chosen = {
        comp: min(ids, key=lambda t: (prefs.rank(types.get(t, [])), ids.index(t)))
        for comp, ids in groups.items()
    }
    out: list[uuid.UUID] = []
    used: set[uuid.UUID] = set()
    for track_id in track_ids:
        comp = compositions.get(track_id)
        if comp is None:
            out.append(track_id)
        elif comp not in used:
            used.add(comp)
            out.append(chosen[comp])
    return out


def spread(
    track_ids: list[uuid.UUID], compositions: dict[uuid.UUID, uuid.UUID], gap: int = 8
) -> list[uuid.UUID]:
    """Reorder so two versions of one composition are at least ``gap`` tracks apart where possible."""
    pending = list(track_ids)
    out: list[uuid.UUID] = []
    last_seen: dict[uuid.UUID, int] = {}
    while pending:
        index = 0
        for position, track_id in enumerate(pending):
            comp = compositions.get(track_id)
            if comp is None or len(out) - last_seen.get(comp, -gap - 1) > gap:
                index = position
                break  # nothing fits: take the next one anyway
        track_id = pending.pop(index)
        comp = compositions.get(track_id)
        if comp is not None:
            last_seen[comp] = len(out)
        out.append(track_id)
    return out


def apply_to_match(db: Session, result: Any, ref_title: str, prefs: Prefs, thresholds: Any) -> Any:
    """Apply version preferences to a matching result (see :func:`sonara.services.matching.match`)."""
    from sonara.services.matching import MatchResult, MatchScore, decide
    from sonara.services.versions.detect import parse
    from sonara.services.versions.service import active_types

    if not result.candidates or (prefs.neutral and not prefs.substitute_in_imports):
        return result
    asked = parse(ref_title).slugs  # versions the reference itself names are never "excluded"
    ids = [tid for tid, _ in result.candidates]
    types = active_types(db, ids)
    explicit = {r[0]: r[1] for r in db.execute(select(Track.id, Track.explicit).where(Track.id.in_(ids)))}

    def blocked(track_id: uuid.UUID) -> bool:
        kinds = set(types.get(track_id, []))
        return prefs.excluded(kinds) and not (kinds & asked)

    allowed = [(tid, s) for tid, s in result.candidates if not blocked(tid)]
    if not allowed:
        return MatchResult("manual", None, result.candidates)
    top = allowed[0][1].score
    close = [c for c in allowed if c[1].score >= top - 2]  # near-ties: the preferred version wins
    best_id, best_score = min(
        close, key=lambda c: (prefs.rank(types.get(c[0], []), explicit.get(c[0])), -c[1].score)
    )
    decision = decide(best_score.score, thresholds)
    if best_id != result.candidates[0][0]:
        best_score = MatchScore(best_score.score, {**best_score.factors, "version_preference": True})
    if prefs.substitute_in_imports and decision == "auto":
        preferred = preferred_version(db, best_id, prefs)
        if preferred != best_id:
            best_score = MatchScore(best_score.score, {**best_score.factors, "substituted_from": str(best_id),
                                                       "version_preference": True})  # fmt: skip
            best_id = preferred
    return MatchResult(decision, (best_id, best_score), result.candidates)


def preferred_version(db: Session, track_id: uuid.UUID, prefs: Prefs) -> uuid.UUID:
    """The user's preferred available version of this recording's composition (itself when nothing is better)."""
    from sonara.services.versions.service import active_types, primary_compositions

    comp = primary_compositions(db, [track_id]).get(track_id)
    if comp is None:
        return track_id
    members = list(db.scalars(
        select(RecordingRelationship.track_id).join(Track, Track.id == RecordingRelationship.track_id)
        .where(RecordingRelationship.composition_id == comp, RecordingRelationship.status == "confirmed",
               Track.available.is_(True))
    ))  # fmt: skip
    if track_id not in members:
        members.append(track_id)
    types = active_types(db, members)
    explicit = {r[0]: r[1] for r in db.execute(select(Track.id, Track.explicit).where(Track.id.in_(members)))}
    return min(members, key=lambda t: (prefs.rank(types.get(t, []), explicit.get(t)), t != track_id))
