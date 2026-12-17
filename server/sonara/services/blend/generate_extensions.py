"""What a Blend's extensions say about a new playlist (decisions §12.3; ``extensions.run`` is built by BA). Two kinds work
here, both answered by the extensions chosen in ``rules.extensions``; none chosen, nothing is asked.

* ``rule``: a set of recording keys that may not be in the playlist;
* ``strategy``: ``{recording key: 0 to 1}``, how well each suits the Blend, in place of what Sonara makes of everyone's
  opinion. Votes, variety, everybody's share, the limits and the order come after it.

They are asked about the :data:`ASKED` best candidates, after votes, vetoes and the content rules, so an extension can't
bring anything back. Once a rule has answered, only what it has looked at can come in. A strategy's 0 is the lowest
place, not a refusal: a track Sonara itself would take stays possible when there is nothing better.

``extensions.run`` talks to modules, which may take seconds: the caller has committed everything and holds no lock
(``ctx.checkpoint``). It takes real ids and sends references; only members in ``sharing`` get a weight here to begin with.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from sonara.models import Blend
from sonara.services.blend import extensions
from sonara.services.blend.config import Rules
from sonara.services.blend.generate_pools import Candidate

__all__ = ["ASKED", "Recording", "Said", "ask"]

ASKED = 500  # candidates, the best ones (``extensions`` sends no more)


@dataclass(frozen=True)
class Recording:
    """A candidate as ``extensions.run`` takes it. ``weights``: how much each member who allows extensions would like it."""

    key: str
    weights: Mapping[uuid.UUID, float] = field(default_factory=dict)
    artist_id: uuid.UUID | None = None
    genres: Sequence[uuid.UUID] = ()
    decade: int | None = None
    language: str | None = None
    version_type: str | None = None
    in_library: bool = True
    bpm: float | None = None
    energy: float | None = None
    danceability: float | None = None
    loudness: float | None = None


@dataclass
class Said:
    """``checked``: what the rules have looked at (None: none answered). ``scores``: the strategy's."""

    exclude: set[str] = field(default_factory=set)
    checked: frozenset[str] | None = None
    scores: dict[str, float] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def allows(self, key: str) -> bool:
        return key not in self.exclude and (self.checked is None or key in self.checked)


def ask(
    db: Session,
    blend: Blend,
    rules: Rules,
    candidates: Sequence[Candidate],
    *,
    length: int,
    sharing: Collection[uuid.UUID],
) -> Said:
    """Ask the chosen extensions (jobs only). ``sharing``: the members whose taste modules may work with. An extension
    that fails leaves a warning and the playlist is made without it."""
    out = Said()
    if not rules.extensions or not candidates:
        return out
    best = sorted(candidates, key=lambda c: (-c.value, c.key))[:ASKED]
    for answer in extensions.run(db, blend, "rule", _payload(best, length, sharing)):
        if answer.warning is not None:
            out.warnings.append(answer.warning)
            continue
        out.checked = frozenset(c.key for c in best)
        out.exclude |= set(answer.data or ())
    left = [c for c in best if c.key not in out.exclude]
    if not left:
        return out
    for answer in extensions.run(db, blend, "strategy", _payload(left, length, sharing)):
        if answer.warning is not None:
            out.warnings.append(answer.warning)
            continue
        out.scores |= {str(k): min(1.0, max(0.0, float(v))) for k, v in (answer.data or {}).items()}
    return out


def _payload(
    candidates: Sequence[Candidate], length: int, sharing: Collection[uuid.UUID]
) -> dict[str, object]:
    return {"candidates": [_recording(c, sharing) for c in candidates], "length": length}


def _recording(candidate: Candidate, sharing: Collection[uuid.UUID]) -> Recording:
    facts = candidate.facts
    return Recording(
        key=facts.key,
        weights={i: round(f.score, 3) for i, f in candidate.fits.items() if i in sharing},
        artist_id=next((i for a in facts.by if (i := _uuid(a)) is not None), None),
        genres=tuple(i for g in sorted(facts.genres) if (i := _uuid(g)) is not None),
        decade=facts.decade,
        language=min(facts.languages, default=None),
        version_type=min(facts.versions, default=None),
        in_library=facts.track_id is not None,
        bpm=facts.bpm,
        energy=facts.energy,
        danceability=facts.danceability,
    )


def _uuid(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(value)
    except ValueError:
        return None
