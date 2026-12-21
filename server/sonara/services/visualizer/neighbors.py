"""The Visualizer on other pages (Phase 44): "use this picture for this playlist", for a Collection, a Blend, an era or a
chapter of Time Machine, and the colors that fit one.

**One rule per thing.** What a page sets is an ordinary rule whose only condition is "played from this" (``rules``), put
before the person's other rules because it says something about one thing. It's in their list of rules like any other, and
changing it there or here is the same. A rule somebody extended there with another condition isn't this page's any more:
it only counts as another rule about the thing.

**Colors.** Playlists, Collections and Blends: their cover, else the covers in them (``palettes``). An era has the covers of the
albums the person played most in it, a chapter its own picture or else the same. Nothing leaves the person's own answer.

Rules and colors of covers are other parts of the Visualizer. While one isn't there, its answer is null and setting a rule is
refused.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from importlib import import_module
from importlib.util import find_spec
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound
from sonara.core.sql import in_values
from sonara.models import Album, Artwork, User

logger = logging.getLogger("sonara.visualizer.neighbors")

Kind = Literal["playlist", "collection", "blend", "era", "chapter"]
KINDS: tuple[Kind, ...] = ("playlist", "collection", "blend", "era", "chapter")
# a rule asks for an era and a chapter with the same field
_FIELD: dict[Kind, str] = {"playlist": "playlist", "collection": "collection", "blend": "blend", "era": "era",
                           "chapter": "era"}  # fmt: skip
COVERS, COLORS = 4, 6
_HEX = re.compile(r"#[0-9a-f]{6}")

__all__ = ["KINDS", "Colors", "Kind", "Neighbor", "clear", "conditions", "look", "put"]


def _part(name: str) -> Any | None:
    """Another builder's module of this package (``rules``: S1, ``palettes``: S2), or None while it isn't there."""
    path = f"sonara.services.visualizer.{name}"
    return import_module(path) if find_spec(path) is not None else None


# --- the thing ----------------------------------------------------------------------------------------------------------------


def name_of(db: Session, user: User, kind: Kind, ident: uuid.UUID) -> str:
    """Its name. NotFound for one this person can't see. Whether Time Machine is on is the caller's to ask."""
    if kind == "playlist":
        from sonara.services import playlists

        return playlists.get_visible(db, ident, user).name
    if kind == "collection":
        from sonara.services.collections import access

        return access.get_collection(db, user, ident)[0].name
    if kind == "blend":
        from sonara.services.blend import access as blends

        return blends.get_blend(db, user, ident)[0].name
    from sonara.services.timemachine import chapters, eras

    return (eras.get_era if kind == "era" else chapters.get_chapter)(db, user, ident).title


# --- colors -------------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Colors:
    """As ``GET /visualizer/palette`` says them. ``basis``: ``artwork`` (its own picture), ``covers`` (of what is in it) or
    ``none``."""

    basis: str = "none"
    primary: str | None = None
    vivid: str | None = None
    palette: list[str] = field(default_factory=list)


def _read(stored: Mapping[str, Any] | None) -> list[str]:
    """The colors of a cover, the vivid one first."""
    data = stored or {}
    found = [data.get("vivid"), data.get("primary"), *(data.get("palette") or ())]
    clean = (c.lower() for c in found if isinstance(c, str))
    return list(dict.fromkeys(c for c in clean if _HEX.fullmatch(c)))


def _mixed(basis: str, covers: Sequence[Mapping[str, Any] | None]) -> Colors:
    """One palette of several covers: the vivid color of each, then their others in turn."""
    rows = [r for r in map(_read, covers) if r]
    if not rows:
        return Colors()
    turns = [row[i] for i in range(max(map(len, rows))) for row in rows if i < len(row)]
    first = next((str(c.get("primary")).lower() for c in covers if c and _read(c)), rows[0][0])
    primary = first if _HEX.fullmatch(first) else rows[0][0]
    return Colors(basis, primary, rows[0][0], list(dict.fromkeys(turns))[:COLORS])


def _of_picture(db: Session, user: User, image_id: uuid.UUID) -> Colors:
    from PIL import Image

    from sonara.services.library import artwork
    from sonara.services.timemachine import images

    row = images.get(db, user, image_id)
    try:
        with Image.open(images.file_path(row)) as picture:
            return _mixed("artwork", [artwork._palette(picture)])
    except (OSError, ValueError):  # the file is gone or damaged: the covers of the time will do
        logger.info("A chapter's picture can't be read")
        return Colors()


def _of_time(db: Session, user: User, kind: Kind, ident: uuid.UUID) -> Colors:
    """Covers of the albums this person played most in an era or a chapter; what their restrictions hide isn't in it."""
    from sonara.services.timemachine import chapters, eras, history, periods

    if kind == "chapter":
        chapter = chapters.get_chapter(db, user, ident)
        if chapter.image_id is not None:
            own = _of_picture(db, user, chapter.image_id)
            if own.basis != "none":
                return own
    else:
        eras.get_era(db, user, ident)
    sc = history.scope(db, user)
    period = periods.resolve(db, sc, f"{kind}:{ident}")
    last = min(period.end_day, sc.today)
    if last < period.start_day:
        return Colors()
    top = [a.id for a in history.albums(db, sc, period.start_day, last, limit=COVERS * 2).items]
    if not top:
        return Colors()
    stmt = select(Album.id, Artwork.dominant_colors).join(Artwork, Artwork.id == Album.artwork_id)
    known: dict[uuid.UUID, dict[str, Any] | None] = dict(
        db.execute(stmt.where(in_values(Album.id, top))).tuples().all()
    )
    return _mixed("covers", [known[i] for i in top if _read(known.get(i))][:COVERS])


def colors(db: Session, user: User, kind: Kind, ident: uuid.UUID) -> Colors | None:
    """None: not known on this server yet."""
    if kind in ("era", "chapter"):
        return _of_time(db, user, kind, ident)
    palettes = _part("palettes")
    if palettes is None:
        return None
    found = palettes.colors(db, user, kind, [ident])[0]
    return Colors(found.basis, found.primary, found.vivid, list(found.palette))


# --- the rule -------------------------------------------------------------------------------------------------------------------


def conditions(kind: Kind, ident: uuid.UUID) -> dict[str, Any]:
    """What makes a rule this page's."""
    return {"all": [{"field": _FIELD[kind], "op": "is", "value": [str(ident)]}]}


@dataclass(slots=True)
class Neighbor:
    """What a page shows about the thing. ``rule``: this page's (``rules.Shown``), ``others``: how many more rules name it.
    ``rules_available`` false: this server has no rules yet."""

    kind: Kind
    id: uuid.UUID
    name: str
    rules_available: bool
    rule: Any | None
    others: int
    colors: Colors | None


def _found(db: Session, user: User, rules: Any, kind: Kind, ident: uuid.UUID) -> tuple[Any | None, int]:
    named = rules.listing(db, user, about=(_FIELD[kind], ident))
    wanted = conditions(kind, ident)
    mine = next((r for r in named if r.row.conditions == wanted), None)
    return mine, len(named) - (mine is not None)


def look(db: Session, user: User, kind: Kind, ident: uuid.UUID) -> Neighbor:
    name, rules = name_of(db, user, kind, ident), _part("rules")
    mine, others = _found(db, user, rules, kind, ident) if rules is not None else (None, 0)
    shown = rules.look(db, user, [mine])[0] if rules is not None and mine is not None else None
    return Neighbor(kind, ident, name, rules is not None, shown, others, colors(db, user, kind, ident))


def _rules() -> Any:
    rules = _part("rules")
    if rules is None:
        raise Conflict(
            "This server has no rules for the Visualizer yet.", details={"reason": "not_available"}
        )
    return rules


def put(
    db: Session, user: User, kind: Kind, ident: uuid.UUID, *, action: Mapping[str, Any], enabled: bool
) -> None:
    """Make this page's rule, or change what it does. ValidationFailed for an action rules don't take."""
    from sonara.services.visualizer import presets

    name, rules = name_of(db, user, kind, ident), _rules()
    presets.lock_person(db, user.id)  # two clicks at once make one rule
    mine, _ = _found(db, user, rules, kind, ident)
    if mine is not None:
        rules.update(db, user, mine.row.id, action=dict(action), enabled=enabled)
        return
    rules.create(db, user, conditions=conditions(kind, ident), action=dict(action), name=name[:100],
                 enabled=enabled, first=True)  # fmt: skip


def clear(db: Session, user: User, kind: Kind, ident: uuid.UUID) -> None:
    """Take this page's rule away. NotFound when there is none. The thing itself may be gone or hidden by now."""
    rules = _rules()
    mine, _ = _found(db, user, rules, kind, ident)
    if mine is None:
        raise NotFound("There is no rule to take away.")
    rules.delete(db, user, mine.row.id)
