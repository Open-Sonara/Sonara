"""One person's own taste profile, for their eyes only (``GET /blends/taste``): what a Blend could read of them, in words and
numbers, their music of the last 45 days beside everything before.

It's the stored profile with every play that isn't private, whatever they share where: the page shows what there is, the
switches of each Blend decide what it gets.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from sqlalchemy.orm import Session

from sonara.core.timeutil import utc_iso
from sonara.models import Blend, User
from sonara.services.blend import items, jobs, registry
from sonara.services.blend.naming import People
from sonara.services.blend.taste import _names
from sonara.services.blend.taste import profile as profiles
from sonara.services.blend.taste.document import NOW_DAYS, TasteProfile, Window
from sonara.services.blend.taste.fit import average_sound, known_share

__all__ = ["LONG_TERM", "out"]

LONG_TERM = {
    "year": 0.65,
    "earlier": 0.35,
}  # what came before the last 45 days, the last 12 months counting more
ENOUGH = 0.5  # 50 plays or 10 likes
LATELY = 0.08  # how much more of their music a genre must be now than before, to be worth a sentence
# dimension → how many are listed
SHOWN = {"artists": 15, "albums": 10, "genres": 10, "subgenres": 12, "decades": 10, "languages": 8, "moods": 8,
         "version_types": 8}  # fmt: skip
TRACKS = 20
_KIND = {"subgenres": "genres"}

SOURCES = {
    "time_machine": "Your listening history, as Time Machine counts it.",
    "recent_plays": "Your listening of the last 12 months.",
    "chosen": "What you liked, rated and chose.",
}
WARNINGS = {
    "time_machine_off": "Only the last 12 months of your listening are known, because Time Machine is off.",
    "history_counting": "Only the last 12 months of your listening are known so far. Sonara is still counting the rest.",
    "history_paused": "Your listening history is paused, so new plays aren't counted.",
}
HINTS = {
    "not_built": "Your profile hasn't been built yet.",
    "nothing": "Sonara doesn't know yet what you like. Play some music, or like the tracks, albums and artists you love.",
    "little": "There isn't much to go by yet. From about 50 plays or 10 likes on your taste counts like everyone else's.",
}


def out(db: Session, user: User) -> dict[str, Any]:
    """The answer of ``GET /blends/taste``. Nothing is built here (``POST /blends/taste/rebuild`` does that)."""
    row, found = profiles.own_row(db, user), profiles.own(db, user)
    job = jobs.active(db, profiles.job_key(user.id))
    if found is None:
        state = (
            "building"
            if job is not None
            else "failed"
            if row is not None and row.status == "failed"
            else "none"
        )
        return {"status": state, "built_at": None, "stale": False, "confidence": 0.0, "enough": False,
                "hint": {"code": "not_built", "message": HINTS["not_built"]}, "profile": None}  # fmt: skip
    stale = row is not None and (row.stale_since is not None or row.status == "failed")
    hint = None if found.confidence >= ENOUGH else "nothing" if found.empty else "little"
    return {
        "status": "building" if job is not None else "ready",
        "built_at": utc_iso(row.built_at) if row is not None else None,
        "stale": stale,
        "confidence": found.confidence,
        "enough": hint is None,
        "hint": {"code": hint, "message": HINTS[hint]} if hint else None,
        "profile": _Profile(db, user, found).out(),
    }


class _Profile:
    def __init__(self, db: Session, user: User, found: TasteProfile) -> None:
        self.found = found
        # (only their own library is looked up: no Blend, nobody else)
        self.nowhere, self.nobody = Blend(), People()
        self.names = _names.Names(db, user, self.nowhere, self.nobody)
        self.now = found.window("now")
        self.before = {d: found.blended(d, LONG_TERM) for d in SHOWN}
        for dimension in SHOWN:
            for values in (self.now.of(dimension), self.before[dimension], found.chosen.of(dimension)):
                self.names.want(_KIND.get(dimension, dimension), list(values)[: SHOWN[dimension]])
        self.names.want("version_types", [*found.versions.preferred_types, *found.versions.excluded_types])
        self.names.load()
        keys = {
            "strongest": [a.key for a in found.affinities[:TRACKS]],
            "discovered": [d.key for d in found.discovered[:TRACKS]],
            "forgotten": [f.key for f in found.forgotten[:TRACKS]],
        }
        rows = [items.EntryRow(key=k) for k in dict.fromkeys(k for found_ in keys.values() for k in found_)]
        seen = {i.row.key: i for i in items.resolve(db, user, self.nowhere, rows, people=self.nobody).items}
        self.tracks = {name: [seen[k].out() for k in of if k in seen] for name, of in keys.items()}

    def listed(self, dimension: str, shares: Mapping[str, float]) -> list[dict[str, Any]]:
        kind = _KIND.get(dimension, dimension)
        return [
            {**name, "share": round(share, 4)}
            for value, share in list(shares.items())[: SHOWN[dimension]]
            if (name := self.names.one(kind, value)) is not None
        ]

    def section(self, shares: Mapping[str, Mapping[str, float]], windows: Iterable[Window], sound: dict[str, float],
                analyzed: float) -> dict[str, Any]:  # fmt: skip
        of = list(windows)
        return {
            **{d: self.listed(d, shares.get(d) or {}) for d in SHOWN},
            "plays": sum(w.plays or 0 for w in of),
            "listened_ms": sum(w.listened_ms or 0 for w in of),
            "sound": {**{k: round(v, 3) for k, v in sound.items()}, "analyzed": round(analyzed, 3)},
        }

    def out(self) -> dict[str, Any]:
        found, now = self.found, self.now
        earlier = (found.window("year"), found.window("earlier"))
        before = TasteProfile(windows={"now": Window(), "year": earlier[0], "earlier": earlier[1]})
        basis, versions = found.basis, found.versions
        return {
            "summary": self.summary(),
            "basis": {
                "source": basis.source, "description": SOURCES[basis.source], "plays": basis.plays,
                "plays_year": basis.plays_year, "likes": basis.likes,
                "first_on": basis.first_on.isoformat() if basis.first_on else None,
                "last_on": basis.last_on.isoformat() if basis.last_on else None, "imported": basis.imported,
                "warnings": [{"code": c, "message": WARNINGS.get(c) or registry.warning(c)["message"]}
                             for c in basis.warnings],
            },
            "now": {"days": NOW_DAYS, **self.section(now.shares, [now], now.sound, now.sound_known)},
            "long_term": self.section(self.before, earlier, *average_sound(before)),
            "chosen": {d: self.listed(d, found.chosen.of(d)) for d in ("artists", "albums", "genres", "subgenres")},
            "known": {d: round(known_share(found, d), 3) for d in ("genres", "decades", "languages", "moods")},
            "habits": {n: getattr(found.habits, n) for n in found.habits.NAMES},
            "versions": {
                "mode": versions.mode, "explicit": versions.explicit,
                "preferred": self.version_names(versions.preferred_types),
                "excluded": self.version_names(versions.excluded_types),
            },
            "likes": {k: len(getattr(found.likes, k)) for k in found.likes.KINDS},
            "dislikes": {k: len(getattr(found.dislikes, k)) for k in found.dislikes.KINDS},
            "tracks": self.tracks,
        }  # fmt: skip

    def version_names(self, slugs: Iterable[str]) -> list[dict[str, Any]]:
        return [name for s in slugs if (name := self.names.one("version_types", s)) is not None]

    # --- in words ---

    def summary(self) -> list[str]:
        """What the numbers say, in a few sentences. Only what is known for most of their music."""
        found = self.found
        every = {d: found.blended(d) for d in ("genres", "decades", "version_types")}
        out: list[str] = []
        genres = [n["name"] for n in self.listed("genres", every["genres"]) if n["share"] >= 0.1][:3]
        known = known_share(found, "genres") >= 0.5
        if genres and known:
            out.append(f"Mostly {_join(genres)}.")
        if self.now.plays and known and self.before["genres"]:
            now, before = self.now.of("genres"), self.before["genres"]
            rising = [g for g in now if now[g] - before.get(g, 0.0) >= LATELY]
            rising.sort(key=lambda g: before.get(g, 0.0) - now[g])
            names = [n["name"] for g in rising[:2] if (n := self.names.one("genres", g)) is not None]
            if names:
                out.append(f"Lately more {_join(names)} than before.")
        if known_share(found, "decades") >= 0.5:
            decades = [d for d in every["decades"] if every["decades"][d] >= 0.2][:2]
            names = [n["name"] for d in sorted(decades) if (n := self.names.one("decades", d)) is not None]
            if names:
                out.append(f"Much of it is from the {_join(names)}.")
        for value, share in every["version_types"].items():
            name = self.names.one("version_types", value)
            if value != "original" and share >= 0.1 and name is not None:
                out.append(f"About {round(share * 100)}% are recordings of the type {name['name']}.")
                break
        if found.habits.discovery is not None:
            out.append(
                f"About {round(found.habits.discovery * 100)}% of your plays were music that was new to you."
            )
        if found.habits.completion is not None:
            out.append(f"You finish about {round(found.habits.completion * 100)}% of what you play.")
        return out


def _join(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}" if names else ""
