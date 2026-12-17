"""What a Blend's extensions say about a new playlist (decisions §12.3; ``extensions.run`` is built by BA). Two kinds work
here, both answered by the extensions the owner chose (``rules.extensions``); none chosen, nothing is asked.

* ``rule``: which candidates may not be in the playlist: ``{"exclude": ["12", "40"]}``;
* ``strategy``: tracks it picks, best first: ``{"picks": ["3", "17"]}``. At most a fifth of the generated places go to
  them, with the reason ``module``.

The question is the same for both: ``{"candidates": [{"ref", "year", "duration_ms", "bpm", "energy", "danceability",
"explicit", "genres", "versions", "known", "fit"}], "places"}``. ``ref`` is a number that means nothing outside this one
question: no title, artist, id or person leaves the server. ``genres`` are names, ``versions`` version types, ``known``
whether someone here knows it, ``fit`` how well it suits the people who turned on ``modules`` (0 to 1). Votes, vetoes and
the content rules have been applied before, so an extension can't bring anything back.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import Blend
from sonara.services.blend import extensions
from sonara.services.blend.config import Rules
from sonara.services.blend.generate_pools import Candidate

__all__ = ["PART", "Said", "ask"]

PART = 0.2  # of the generated places may go to an extension's picks
MOST = 1000  # candidates an extension is asked about, the best ones


@dataclass
class Said:
    exclude: set[str] = field(default_factory=set)  # recording keys
    picks: list[tuple[str, str]] = field(default_factory=list)  # (recording key, the extension's label)
    warnings: list[str] = field(default_factory=list)


def ask(
    db: Session,
    blend: Blend,
    rules: Rules,
    candidates: Sequence[Candidate],
    *,
    places: int,
    sharing: Collection[uuid.UUID],
    genre_names: Mapping[str, str],
) -> Said:
    """Ask the chosen extensions (jobs only). ``sharing``: the members whose taste modules may work with. An extension
    that fails leaves a warning and the playlist is made without it."""
    out = Said()
    if not rules.extensions or not candidates:
        return out
    best = sorted(candidates, key=lambda c: (-c.value, c.key))[:MOST]
    refs = {str(n): c for n, c in enumerate(best)}
    payload = {
        "places": places,
        "candidates": [_row(ref, c, sharing, genre_names) for ref, c in refs.items()],
    }
    for kind in ("rule", "strategy"):
        for answer in extensions.run(db, blend, kind, payload):
            if answer.warning is not None:
                out.warnings.append(answer.warning)
                continue
            data = answer.data if isinstance(answer.data, Mapping) else {}
            if kind == "rule":
                out.exclude |= {refs[r].key for r in _refs(data.get("exclude")) if r in refs}
            else:
                out.picks += [(refs[r].key, answer.label) for r in _refs(data.get("picks")) if r in refs]
    return out


def _refs(value: Any) -> list[str]:
    return [str(v) for v in value[:MOST]] if isinstance(value, list) else []


def _row(
    ref: str, candidate: Candidate, sharing: Collection[uuid.UUID], genre_names: Mapping[str, str]
) -> dict[str, Any]:
    facts = candidate.facts
    fits = [f for i, f in candidate.fits.items() if i in sharing]
    return {
        "ref": ref,
        "year": facts.year,
        "duration_ms": facts.duration_ms,
        "bpm": facts.bpm,
        "energy": facts.energy,
        "danceability": facts.danceability,
        "explicit": facts.explicit,
        "genres": sorted(genre_names[g] for g in facts.genres if g in genre_names),
        "versions": sorted(facts.versions),
        "known": any(f.known for f in fits),
        "fit": round(sum(f.score for f in fits) / len(fits), 3) if fits else None,
    }
