"""Smart playlists (builder ML; decisions §8, spec §54.20): translators where rules are actually available (Sonara
bundles and Navidrome ``.nsp`` files), snapshots everywhere else, untranslatable conditions kept for review. ML
registers ``smart_playlists``.

Only two kinds of source hold smart playlist rules Sonara can read: Navidrome ``.nsp`` files (a documented JSON format)
and Sonara's own rules (bundles). Every other source (iTunes Smart Criteria, Plex, Navidrome through the Subsonic API,
MusicBee) gives only the current tracks: those become static snapshots labelled "Smart rules not available from this
source", written through the playlists writer.

A translation never changes what a playlist means without saying so. Each condition is either translated exactly
(edge cases included: Navidrome counts an unrated track as rating 0 and a missing year as 0, Sonara as unknown, so
"rating less than 3" also asks for unrated tracks), translated with a note where Sonara's field works a little
differently (a genre includes its sub-genres), or listed as untranslated. Translated rules go through the rule
validator the editor uses. A playlist with untranslated conditions follows the ``untranslatable`` option (per playlist
in ``per_playlist``):

* ``keep`` (default): nothing is created yet. The untranslated rule text stays in the mapping and an
  ``unsupported_smart_rule`` review item asks: ``confirm`` creates it with the rules that translate (offered when some
  do), ``keep_separate`` keeps it as a snapshot of its tracks (offered when the source lists them), ``choose`` with
  replacement rules (``resolution_data.rules``, in Sonara's format), ``skip`` leaves it out. The decision is sticky:
  the mapping records which choice it was (``details.review_choice``: ``without``, ``snapshot`` or ``rules``), so a
  later "keep separate" on a same-named playlist (which shares the mapping) doesn't undo it.
* ``exclude``: created at once without the untranslated conditions (they stay in the mapping, and the description says
  some were left out). Refused when none of its conditions translate (it would match the whole library).
* ``snapshot``: a static playlist of the source's current tracks when the source lists them (``.nsp`` files don't:
  those fall back to ``keep``).

Same-named playlists: ``skip`` leaves them alone, ``ask`` asks (``playlist_conflict``), every other mode creates the
smart playlist beside them (merging rules into someone's playlist isn't something a migration guesses). A smart
playlist an earlier run made is updated when the source's rules changed, unless someone edited it since.
"""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.models import (
    Artist,
    MigrationJob,
    MigrationJournalEntry,
    MigrationReviewItem,
    MigrationSourceMapping,
    Mood,
    Playlist,
    SmartPlaylist,
    User,
)
from sonara.services import playlists as playlist_service
from sonara.services.discovery import rules as rule_engine
from sonara.services.discovery import smart as smart_service
from sonara.services.library.text import fold
from sonara.services.migrate import journal, mappings, reviews
from sonara.services.migrate import playlists as migrate_playlists
from sonara.services.migrate import records as rec
from sonara.services.migrate.adapters.base import CategoryEstimate
from sonara.services.migrate.base import SourceUnreachable
from sonara.services.migrate.engine import (
    BatchResult,
    PreviewContext,
    RollbackOutcome,
    StageContext,
    register_category,
)

SMART_LABEL = migrate_playlists.SMART_LABEL
BATCH_SIZE = 20
UNTRANSLATABLE = ("keep", "exclude", "snapshot")
SNAPSHOT_PREFIX = "smart:"
COMPATIBILITY_MAX = 200
ESTIMATE_BUDGET_S = 10.0
RULES_TEXT_MAX = 16_000
TRANSLATED_PAYLOAD_MAX = 8_000
LIST_MAX = 30
TEXT_MAX = 300
PARTIAL_NOTE = ("Some of the original smart playlist rules couldn't be translated and were left out; the migration "
                "kept their text.")  # fmt: skip


# --- translation ----------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class Translation:
    """Rules in Sonara's format (None when nothing translated) and the conditions that couldn't be.

    ``rules`` is the rule tree without the untranslated conditions; ``notes`` say where a translated condition works a
    little differently in Sonara; ``conditions`` counts the source's conditions and ``translated`` those translated.
    """

    rules: dict[str, Any] | None
    untranslated: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    sort: str = "added"
    sort_direction: str = "desc"
    limit_tracks: int | None = None
    limit_minutes: int | None = None
    name: str | None = None
    description: str | None = None
    public: bool | None = None
    conditions: int = 0
    translated: int = 0

    @property
    def complete(self) -> bool:
        return self.rules is not None and not self.untranslated

    @property
    def partial_ok(self) -> bool:
        """Whether creating it without the untranslated conditions keeps some of its meaning (it never turns a
        playlist with conditions into one that matches the whole library)."""
        return self.rules is not None and (self.translated > 0 or self.conditions == 0)

    def config(self) -> dict[str, Any]:
        return {"rules": self.rules or {"match": "all", "rules": []}, "sort": self.sort,
                "sort_direction": self.sort_direction, "limit_tracks": self.limit_tracks,
                "limit_minutes": self.limit_minutes}  # fmt: skip

    def note(self, text: str) -> None:
        if text not in self.notes and len(self.notes) < LIST_MAX:
            self.notes.append(text)

    def refuse(self, text: str) -> None:
        if len(self.untranslated) < LIST_MAX:
            self.untranslated.append(_clip(text))


class _Untranslatable(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


ALWAYS = "always"  # a condition true for every track (e.g. "play count greater than -1")
NEVER = "never"  # one true for none
Node = dict[str, Any] | str


def _clip(text: str, limit: int = TEXT_MAX) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _combine(match: str, nodes: list[Node], had_untranslated: bool) -> Node | None:
    """A group of translated nodes. ``always``/``never`` fold away as logic says; a group left without conditions
    because all of them were untranslated is None (dropped)."""
    if match == "all":
        if NEVER in nodes:
            return NEVER
        kept = [n for n in nodes if n != ALWAYS]
        if not kept:
            return None if had_untranslated else ALWAYS
    else:
        if ALWAYS in nodes:
            return ALWAYS
        kept = [n for n in nodes if n != NEVER]
        if not kept:
            return None if had_untranslated else NEVER
        leaves = [n for n in kept if isinstance(n, dict) and "rules" not in n]
        pair = len(kept) == 2 and len(leaves) == 2 and leaves[0].get("field") == leaves[1].get("field")
        if pair and {leaves[0].get("op"), leaves[1].get("op")} == {"empty", "not_empty"}:
            return ALWAYS  # "unknown or known": every track
    if len(kept) == 1:
        return kept[0]
    return {"match": match, "rules": kept}


def _cond(field_name: str, op: str, value: Any = None, value2: Any = None) -> dict[str, Any]:
    out: dict[str, Any] = {"field": field_name, "op": op}
    if value is not None:
        out["value"] = value
    if value2 is not None:
        out["value2"] = value2
    return out


def _number_value(value: Any) -> float:
    if isinstance(value, bool):
        raise _Untranslatable("needs a number")
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            pass
    raise _Untranslatable("needs a number")


def _num(value: float) -> int | float:
    return int(value) if float(value).is_integer() else value


def _known(field_name: str, op: str, value: float, value2: float | None, *, nullable: bool) -> Node:
    """A comparison over the values Sonara knows, folded to ``always``/``never`` outside the field's range (the
    validator refuses values outside it)."""
    spec = rule_engine.FIELDS[field_name]
    low = spec.minimum if spec.minimum is not None else float("-inf")
    high = spec.maximum if spec.maximum is not None else float("inf")
    every: Node = _cond(field_name, "not_empty") if nullable else ALWAYS
    if op == "eq":
        return _cond(field_name, "eq", _num(value)) if low <= value <= high else NEVER
    if op == "ne":
        return _cond(field_name, "ne", _num(value)) if low <= value <= high else ALWAYS
    if op == "gt":
        if value < low:
            return every
        return NEVER if value >= high else _cond(field_name, "gt", _num(value))
    if op == "lt":
        if value <= low:
            return NEVER
        return every if value > high else _cond(field_name, "lt", _num(value))
    assert value2 is not None
    start, end = max(value, low), min(value2, high)
    if start > end:
        return NEVER
    if start == low and end == high:
        return every
    return _cond(field_name, "between", _num(start), _num(end))


def _bool_value(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("true", "false"):
        return value.strip().lower() == "true"
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    raise _Untranslatable("needs true or false")


def _date_value(value: Any) -> str:
    text = str(value).strip() if isinstance(value, str) else ""
    if len(text) != 10 or rule_engine.shift_day(text, 0) is None:
        raise _Untranslatable("needs a date like 2024-05-31")
    return text


# Navidrome fields (case-insensitive) and how they translate. Numbers marked True store 0 for "unknown" in Navidrome
# (and unrated ratings are 0), which Sonara keeps as no value.
_NSP_TEXT = {
    "title": "title",
    "album": "album",
    "artist": "artist",
    "composer": "composer",
    "recordlabel": "label",
}
_NSP_NUMBER: dict[str, tuple[str, bool]] = {
    "year": ("year", True), "originalyear": ("year", True), "duration": ("duration", True),
    "bitrate": ("bitrate", True), "bitdepth": ("bit_depth", True), "samplerate": ("sample_rate", True),
    "bpm": ("bpm", True), "rating": ("rating", True), "playcount": ("play_count", False),
}  # fmt: skip
_NSP_DATE = {"dateadded": "added", "lastplayed": "last_played"}
_NSP_FORMAT = ("filetype", "codec")
_NSP_NOTES = {
    "artist": "Artist conditions match any of a track's credited artists (Navidrome compares the artist text as "
              "written).",
    "recordlabel": "Sonara's record label is the album's.",
    "year": "Sonara's release year is the album's original year where it's known, else the track's year.",
    "originalyear": "Sonara's release year is the album's original year where it's known, else the track's year.",
    "bpm": "BPM comes from Sonara's audio analysis rather than the file's BPM tag.",
    "genre": "A genre includes its sub-genres in Sonara.",
    "filetype": "Audio format compares the codec rather than the file extension (\"m4a\" files are AAC or ALAC).",
    "codec": "Audio format compares the codec rather than the file extension (\"m4a\" files are AAC or ALAC).",
}  # fmt: skip
_NSP_OTHER = {
    "albumartist": "Sonara's rules match a track's artists, not the album artist",
    "inplaylist": "Sonara's rules can't refer to other playlists",
    "dateloved": "Sonara's rules don't compare when something was liked",
    "daterated": "Sonara's rules don't compare when something was rated",
    "releasedate": "Sonara's release date counts a year-only date differently",
    "releaseyear": "Sonara's release year is the original year, not this release's",
    "averagerating": "Sonara's rules use your own rating only",
}  # fmt: skip
_NSP_OPS = {
    "is": "is", "isnot": "isNot", "gt": "gt", "lt": "lt", "contains": "contains", "notcontains": "notContains",
    "startswith": "startsWith", "endswith": "endsWith", "intherange": "inTheRange", "before": "before",
    "after": "after", "inthelast": "inTheLast", "notinthelast": "notInTheLast", "inplaylist": "inPlaylist",
    "notinplaylist": "notInPlaylist", "ismissing": "isMissing", "ispresent": "isPresent",
}  # fmt: skip
_NSP_SORTS = {
    "dateadded": "added", "title": "title", "artist": "artist", "album": "album", "year": "year",
    "originalyear": "year", "lastplayed": "last_played", "playcount": "play_count", "rating": "rating", "bpm": "bpm",
    "duration": "duration", "random": "random",
}  # fmt: skip


class _NspState:
    def __init__(
        self, translation: Translation, find_genre: Callable[[str], uuid.UUID | None] | None
    ) -> None:
        self.t = translation
        self.find_genre = find_genre


def _render(op: str, name: str, value: Any) -> str:
    shown = json.dumps(value, ensure_ascii=False, default=str) if not isinstance(value, str) else f'"{value}"'
    return _clip(f"{name} {_NSP_OPS.get(op, op)} {shown}", 160)


def _nsp_condition(op: str, name: str, raw_name: str, value: Any, state: _NspState) -> Node:
    t = state.t
    if op not in _NSP_OPS:
        raise _Untranslatable(f"Navidrome has no operator {op!r}")
    if op in ("inplaylist", "notinplaylist"):
        raise _Untranslatable(_NSP_OTHER["inplaylist"])
    if name in _NSP_TEXT:
        target = _NSP_TEXT[name]
        allowed = rule_engine.FIELDS[target].ops
        if name in _NSP_NOTES:
            t.note(_NSP_NOTES[name])
        if op in ("ismissing", "ispresent"):
            empty = (op == "ismissing") == _bool_value(value)
            sonara_op = "empty" if empty else "not_empty"
            if sonara_op not in allowed:
                raise _Untranslatable(f"Sonara can't ask whether {name} is missing")
            return _cond(target, sonara_op)
        ops = {"is": "eq", "isnot": "ne", "contains": "contains", "notcontains": "not_contains"}
        if op not in ops:
            raise _Untranslatable("Sonara's rules have no \"starts with\" or \"ends with\""
                                  if op in ("startswith", "endswith") else f"{_NSP_OPS[op]} doesn't apply to text")  # fmt: skip
        if isinstance(value, bool) or not isinstance(value, str | int | float) or not str(value).strip():
            raise _Untranslatable("needs some text")
        if op in ("is", "isnot"):
            t.note("Text comparisons ignore case and accents in Sonara.")
        return _cond(target, ops[op], str(value).strip())
    if name in _NSP_NUMBER:
        target, zero_unknown = _NSP_NUMBER[name]
        if name in _NSP_NOTES:
            t.note(_NSP_NOTES[name])
        return _nsp_number(op, target, value, zero_unknown)
    if name in _NSP_DATE:
        return _nsp_date(op, _NSP_DATE[name], value, t)
    if name == "loved":
        flag = _bool_value(value)
        if op == "is":
            return _cond("favorite", "eq", flag)
        if op == "isnot":
            return _cond("favorite", "eq", not flag)
        raise _Untranslatable(f"{_NSP_OPS[op]} doesn't apply to loved")
    if name in _NSP_FORMAT:
        if op not in ("is", "isnot"):
            raise _Untranslatable("Sonara compares audio formats exactly")
        codecs = rule_engine.codecs_for(str(value)) if isinstance(value, str) else ()
        if not codecs:
            raise _Untranslatable(f"Sonara has no audio format {value!r}")
        t.note(_NSP_NOTES[name])
        if op == "is":
            return _combine("any", [_cond("format", "eq", c) for c in codecs], False) or NEVER
        return _combine("all", [_cond("format", "ne", c) for c in codecs], False) or ALWAYS
    if name == "genre":
        if op in ("ismissing", "ispresent"):
            empty = (op == "ismissing") == _bool_value(value)
            t.note("A track without a genre is one Sonara lists as uncategorized.")
            return _cond("genre", "empty" if empty else "not_empty")
        if op not in ("is", "isnot"):
            raise _Untranslatable("Sonara matches genres by name, not by part of a name")
        if not isinstance(value, str) or not value.strip():
            raise _Untranslatable("needs a genre name")
        if state.find_genre is None:
            raise _Untranslatable("the library's genres weren't available to look it up")
        genre_id = state.find_genre(value)
        if genre_id is None:
            raise _Untranslatable(f'this library has no genre named "{_clip(value, 60)}"')
        t.note(_NSP_NOTES["genre"])
        return _cond("genre", "eq" if op == "is" else "ne", str(genre_id))
    if name in _NSP_OTHER:
        raise _Untranslatable(_NSP_OTHER[name])
    raise _Untranslatable(f"Sonara's smart playlists have no field like {raw_name!r}")


def _nsp_number(op: str, target: str, value: Any, zero_unknown: bool) -> Node:
    if op in ("ismissing", "ispresent"):
        empty = (op == "ismissing") == _bool_value(value)
        if not zero_unknown:
            return NEVER if empty else ALWAYS  # a play count is always a number (0 when never played)
        return _cond(target, "empty" if empty else "not_empty")
    if op == "intherange":
        if not isinstance(value, list | tuple) or len(value) != 2:
            raise _Untranslatable("needs two numbers")
        start, end = _number_value(value[0]), _number_value(value[1])
        if start > end:
            return NEVER  # Navidrome's BETWEEN with the bounds reversed matches nothing
        known = _known(target, "between", start, end, nullable=zero_unknown)
        if zero_unknown and start <= 0 <= end:
            return _combine("any", [known, _cond(target, "empty")], False) or NEVER
        return known
    ops = {"is": "eq", "isnot": "ne", "gt": "gt", "lt": "lt"}
    if op not in ops:
        raise _Untranslatable(f"{_NSP_OPS[op]} doesn't apply to numbers")
    number = _number_value(value)
    sonara_op = ops[op]
    if not zero_unknown:
        return _known(target, sonara_op, number, None, nullable=False)
    if number == 0 and sonara_op in ("eq", "ne"):
        return _cond(target, "empty" if sonara_op == "eq" else "not_empty")
    if sonara_op == "gt" and number < 0:
        return ALWAYS
    known = _known(target, sonara_op, number, None, nullable=True)
    if sonara_op == "lt" and number > 0:
        return _combine("any", [known, _cond(target, "empty")], False) or NEVER
    return known


def _nsp_date(op: str, target: str, value: Any, t: Translation) -> Node:
    allowed = rule_engine.FIELDS[target].ops
    if op in ("ismissing", "ispresent"):
        empty = (op == "ismissing") == _bool_value(value)
        if "empty" not in allowed:
            return NEVER if empty else ALWAYS  # every track has a date added
        return _cond(target, "empty" if empty else "not_empty")
    if op in ("inthelast", "notinthelast"):
        if isinstance(value, bool) or not isinstance(value, int | float) or not 1 <= value <= 36500:
            raise _Untranslatable("needs a number of days (1-36500)")
        t.note(
            '"In the last N days" counts from this moment in Sonara, Navidrome from the start of that day.'
        )
        return _cond(target, "in_last" if op == "inthelast" else "not_in_last", int(value))
    if op in ("before", "lt"):
        return _cond(target, "before", _date_value(value))
    if op in ("after", "gt"):
        # Navidrome's "after 2024-05-31" includes that day; Sonara's "after" starts the next day
        return _cond(target, "after", rule_engine.shift_day(_date_value(value), -1))
    if op == "intherange":
        if not isinstance(value, list | tuple) or len(value) != 2:
            raise _Untranslatable("needs two dates")
        start, end = _date_value(value[0]), _date_value(value[1])
        if start > end:
            return NEVER
        t.note("Navidrome's date ranges end at the start of their last day; the translation keeps that.")
        return {"match": "all", "rules": [_cond(target, "after", rule_engine.shift_day(start, -1)),
                                          _cond(target, "before", end)]}  # fmt: skip
    raise _Untranslatable('Sonara compares dates by ranges, not with "is"')


def _nsp_leaves(item: dict[str, Any]) -> list[tuple[str, str, str, Any]]:
    """``(op, field, field as written, value)`` for each condition of one item (several fields under one operator, or
    several operators in one item, all have to hold)."""
    leaves: list[tuple[str, str, str, Any]] = []
    for op_key, inner in item.items():
        op = str(op_key).lower()
        if isinstance(inner, dict) and inner:
            leaves.extend((op, str(name).lower(), str(name), value) for name, value in inner.items())
        else:
            leaves.append((op, "", "", inner))
    return leaves


def _nsp_group(match: str, items: Any, depth: int, state: _NspState) -> Node | None:
    t = state.t
    if not isinstance(items, list):
        t.conditions += 1
        t.refuse(f"{match}: not a list of rules")
        return None
    if depth > rule_engine.MAX_DEPTH:
        count = _count_nsp(items)
        t.conditions += count
        t.refuse(f"{count} condition(s) in groups nested more than {rule_engine.MAX_DEPTH} levels deep")
        return None
    nodes: list[Node] = []
    had_untranslated = False
    for item in items:
        node = _nsp_item(item, depth, state)
        if node is None:
            had_untranslated = True
        else:
            nodes.append(node)
    return _combine(match, nodes, had_untranslated)


def _nsp_item(item: Any, depth: int, state: _NspState) -> Node | None:
    t = state.t
    if not isinstance(item, dict) or not item:
        t.conditions += 1
        t.refuse(_clip(f"{json.dumps(item, default=str)[:120]}: not a rule"))
        return None
    lowered = {str(k).lower(): v for k, v in item.items()}
    groups = [k for k in ("all", "any") if k in lowered]
    if groups:
        nodes = [_nsp_group(k, lowered[k], depth + 1, state) for k in groups]
        kept: list[Node] = [n for n in nodes if n is not None]
        return _combine("all", kept, len(kept) < len(nodes))
    nodes2: list[Node] = []
    had_untranslated = False
    for op, name, raw_name, value in _nsp_leaves(item):
        t.conditions += 1
        try:
            if not name:
                raise _Untranslatable("not a condition")
            node = _nsp_condition(op, name, raw_name, value, state)
        except _Untranslatable as exc:
            t.refuse(f"{_render(op, raw_name or '?', value)}: {exc.reason}")
            had_untranslated = True
            continue
        t.translated += 1
        nodes2.append(node)
    return _combine("all", nodes2, had_untranslated)


def _count_nsp(items: Any) -> int:
    if isinstance(items, list):
        return sum(_count_nsp(i) for i in items)
    if isinstance(items, dict):
        lowered = {str(k).lower(): v for k, v in items.items()}
        if "all" in lowered or "any" in lowered:
            return _count_nsp(lowered.get("all", [])) + _count_nsp(lowered.get("any", []))
        return max(1, len(_nsp_leaves(items)))
    return 1


def _tree(node: Node | None) -> dict[str, Any] | None:
    if node is None or node == NEVER:
        return None
    if node == ALWAYS:
        return {"match": "all", "rules": []}
    assert isinstance(node, dict)
    return node if "rules" in node else {"match": "all", "rules": [node]}


def _count(tree: dict[str, Any]) -> int:
    return sum(_count(i) if "rules" in i else 1 for i in tree.get("rules", []))


def _depth(tree: dict[str, Any]) -> int:
    return 1 + max((_depth(i) for i in tree.get("rules", []) if "rules" in i), default=0)


def _validated(t: Translation, db: Session | None, render: Callable[[dict[str, Any]], str]) -> None:
    """Every translated condition through the editor's validator (refused ones become untranslated) and the tree's
    limits checked."""
    if t.rules is None:
        return
    if db is not None:
        tree, refused = rule_engine.check_conditions(db, t.rules)
        for condition, reason in refused:
            t.translated = max(0, t.translated - 1)
            t.refuse(f"{render(condition)}: {reason}")
        t.rules = tree
    if _count(t.rules) > rule_engine.MAX_CONDITIONS:
        t.refuse(f"Sonara's smart playlists hold at most {rule_engine.MAX_CONDITIONS} conditions")
        t.rules, t.translated = None, 0
    elif _depth(t.rules) > rule_engine.MAX_DEPTH:
        t.refuse(f"Sonara's smart playlists nest groups at most {rule_engine.MAX_DEPTH} levels deep")
        t.rules, t.translated = None, 0


def _nsp_sort(document: dict[str, Any], t: Translation, limited: bool) -> None:
    raw = document.get("sort")
    fields = (
        [s.strip() for s in str(raw).split(",") if s.strip()] if isinstance(raw, str) and raw.strip() else []
    )
    if not fields:
        fields = ["title"]  # Navidrome's default order
    first = fields[0]
    descending = first.startswith("-")
    name = first.lstrip("+-").strip().lower()
    if str(document.get("order") or "").strip().lower() == "desc":
        descending = not descending
    sort = _NSP_SORTS.get(name)
    if sort is None:
        if limited:
            t.refuse(f"sorted by {_clip(name, 40)}: Sonara can't sort smart playlists by it, so the limit would keep "
                     "different tracks")  # fmt: skip
        else:
            t.note(f"Sorted by date added: Sonara can't sort smart playlists by {_clip(name, 40)}.")
        return
    t.sort, t.sort_direction = sort, "desc" if descending else "asc"
    if len(fields) > 1:
        t.note("Only the first sort field is used (ties are ordered by title).")


def translate_nsp(document: dict[str, Any], *, db: Session | None = None) -> Translation:
    """A Navidrome ``.nsp`` smart playlist in Sonara's rule format (validated by the existing rule validator).

    With ``db``, genre names are looked up in the library and every translated condition is checked by the rule
    validator; without it genre conditions stay untranslated (nothing to look them up in)."""
    t = Translation(rules=None)
    if not isinstance(document, dict):
        t.refuse("The file isn't a Navidrome smart playlist (a JSON object).")
        return t
    doc = {str(k): v for k, v in document.items()}
    lowered = {k.lower(): v for k, v in doc.items()}
    t.name = rec.text(lowered.get("name"), rec.NAME_MAX)
    t.description = rec.text(lowered.get("comment"), 2000)
    if isinstance(lowered.get("public"), bool):
        t.public = lowered["public"]
    state = _NspState(t, rule_engine.genre_finder(db) if db is not None else None)
    groups = [k for k in ("all", "any") if k in lowered]
    if not groups:
        node: Node | None = ALWAYS  # no conditions: every track, as in Navidrome
    else:
        if len(groups) == 2:
            t.note('The file has both "all" and "any" at the top; both have to hold.')
        nodes = [_nsp_group(k, lowered[k], 1, state) for k in groups]
        kept: list[Node] = [n for n in nodes if n is not None]
        node = kept[0] if len(nodes) == 1 and kept else _combine("all", kept, len(kept) < len(nodes))
    if node == NEVER:
        t.refuse("Its rules can never match a track, which Sonara's rules can't express.")
    t.rules = _tree(node)
    limit = lowered.get("limit")
    limited = False
    if isinstance(limit, int | float) and not isinstance(limit, bool) and limit >= 1:
        limited = True
        t.limit_tracks = min(int(limit), smart_service.MAX_TRACKS)
        if int(limit) > smart_service.MAX_TRACKS:
            t.note(f"Sonara's smart playlists hold at most {smart_service.MAX_TRACKS:,} tracks.")
    if lowered.get("limitpercent") not in (None, 0, False):
        limited = True
        t.refuse(f"a limit of {_clip(str(lowered.get('limitpercent')), 20)}% of the matching tracks: Sonara limits "
                 "by a number of tracks or minutes")  # fmt: skip
    _nsp_sort(lowered, t, limited)
    if lowered.get("refreshdelay"):
        t.note("Sonara refreshes smart playlists when the library or your listening changes, not on a delay.")
    _validated(t, db, _render_sonara)
    return t


# --- Sonara's own rules (bundles) -------------------------------------------------------------------------------------

_ID_FIELDS = ("genre", "composition_genre", "tag", "mood", "artist_id", "album_id", "collection")


def _render_sonara(condition: dict[str, Any]) -> str:
    name = str(condition.get("field"))
    spec = rule_engine.FIELDS.get(name)
    label = spec.label if spec is not None else name
    value = condition.get("label") or condition.get("name") or condition.get("value")
    shown = "" if value is None else f" {json.dumps(value, ensure_ascii=False, default=str)}"
    return _clip(f"{label} {condition.get('op')}{shown}", 160)


def _id_model(name: str) -> Any:
    from sonara.models import Album, Collection, Genre, Tag

    return {"genre": Genre, "composition_genre": Genre, "tag": Tag, "mood": Mood, "artist_id": Artist,
            "album_id": Album, "collection": Collection}[name]  # fmt: skip


def _relink(db: Session, condition: dict[str, Any]) -> dict[str, Any]:
    """A condition from another Sonara server with its ids looked up here by name (bundles carry ``label``): genres
    and tags by name, moods by name, artists by an unambiguous exact name. Albums and collections aren't guessed."""
    out = {k: v for k, v in condition.items() if k in ("field", "op", "value", "value2", "period")}
    name = str(condition.get("field"))
    if name not in _ID_FIELDS or out.get("op") in ("empty", "not_empty"):
        return out
    try:
        ident: uuid.UUID | None = uuid.UUID(str(out.get("value")))
    except ValueError:
        ident = None
    if ident is not None and db.get(_id_model(name), ident) is not None:
        return out
    label = condition.get("label") or condition.get("name")
    if not isinstance(label, str) or not label.strip():
        return out  # the validator says it no longer exists
    found: uuid.UUID | None = None
    if name in ("genre", "composition_genre"):
        found = rule_engine.genre_finder(db)(label)
    elif name == "tag":
        found = rule_engine.tag_by_name(db, label)
    elif name == "mood":
        found = db.scalar(select(Mood.id).where(func.lower(Mood.name) == label.strip().lower()).limit(1))
    elif name == "artist_id":
        ids = list(db.scalars(select(Artist.id).where(Artist.name_normalized == fold(label)).limit(2)))
        found = ids[0] if len(ids) == 1 else None
    if found is not None:
        out["value"] = str(found)
    return out


def translate_sonara(document: dict[str, Any] | None, *, db: Session | None = None) -> Translation:
    """Sonara's own smart playlist rules (from a bundle): ``{rules, sort, sort_direction, limit_tracks,
    limit_minutes}`` or a bare rule tree. Ids from the other server are looked up here by their ``label``; conditions
    the validator refuses (a genre this library doesn't have) are listed as untranslated."""
    t = Translation(rules=None)
    if not isinstance(document, dict):
        t.refuse("The bundle holds no smart playlist rules.")
        return t
    tree = document.get("rules") if isinstance(document.get("rules"), dict) else document
    if not isinstance(tree, dict) or not isinstance(tree.get("rules"), list):
        t.refuse("The bundle's smart playlist rules aren't a rule tree.")
        return t
    t.name = rec.text(document.get("name"), rec.NAME_MAX)
    t.description = rec.text(document.get("description"), 2000)

    def walk(group: dict[str, Any], depth: int) -> dict[str, Any] | None:
        kept: list[dict[str, Any]] = []
        lost = False
        for item in group.get("rules") or []:
            if isinstance(item, dict) and isinstance(item.get("rules"), list):
                if depth >= rule_engine.MAX_DEPTH:
                    count = _count(item)
                    t.conditions += count
                    t.refuse(f"{count} condition(s) nested more than {rule_engine.MAX_DEPTH} levels deep")
                    lost = True
                    continue
                child = walk(item, depth + 1)
                if child is None:
                    lost = True
                else:
                    kept.append(child)
                continue
            t.conditions += 1
            if not isinstance(item, dict) or str(item.get("field")) not in rule_engine.FIELDS:
                t.refuse(
                    f"{_render_sonara(item) if isinstance(item, dict) else '?'}: this server has no such field"
                )
                lost = True
                continue
            t.translated += 1
            kept.append(_relink(db, item) if db is not None else dict(item))
        if not kept and lost:
            return None
        return {"match": "any" if group.get("match") == "any" else "all", "rules": kept}

    t.rules = walk(tree, 1)
    sort = document.get("sort")
    if isinstance(sort, str) and sort in rule_engine.SORTS:
        t.sort = sort
    elif sort is not None:
        t.note("Sorted by date added: this server can't sort by the bundle's order.")
    t.sort_direction = "asc" if document.get("sort_direction") == "asc" else "desc"
    for key in ("limit_tracks", "limit_minutes"):
        value = document.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
            setattr(t, key, min(value, smart_service.MAX_TRACKS if key == "limit_tracks" else 6000))
    _validated(t, db, _render_sonara)
    return t


def translation_of(record: rec.SmartPlaylistRecord, db: Session | None = None) -> Translation | None:
    """The record's rules translated, or None when its source has no rules Sonara can read (a snapshot then)."""
    if record.format == "nsp":
        document = record.rules
        if document is None and record.rules_text:
            try:
                document = json.loads(record.rules_text[:RULES_TEXT_MAX])
            except ValueError:
                document = None
        return translate_nsp(document if isinstance(document, dict) else {}, db=db)
    if record.format == "sonara":
        return translate_sonara(record.rules, db=db)
    return None


# --- options and outcomes ---------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SmartOptions:
    untranslatable: str = "keep"
    per_playlist: dict[str, str] = field(default_factory=dict)
    conflict: str = "separate"
    visibility: str = "private"

    def mode_for(self, source_id: str) -> str:
        return self.per_playlist.get(source_id) or self.untranslatable


def smart_options(category_options: dict[str, Any]) -> SmartOptions:
    inner = category_options.get("options") if isinstance(category_options.get("options"), dict) else {}
    assert isinstance(inner, dict)
    mode = inner.get("untranslatable")
    per = inner.get("per_playlist") if isinstance(inner.get("per_playlist"), dict) else {}
    assert isinstance(per, dict)
    conflict = category_options.get("conflict")
    return SmartOptions(untranslatable=mode if mode in UNTRANSLATABLE else "keep",
                        per_playlist={str(k)[:512]: v for k, v in list(per.items())[:5000] if v in UNTRANSLATABLE},
                        conflict=conflict if conflict in ("skip", "ask") else "separate",
                        visibility="keep" if inner.get("visibility") == "keep" else "private")  # fmt: skip


@dataclass(slots=True)
class Outcome:
    """What happens to one smart playlist: ``smart`` (created with all its rules), ``partial`` (without the
    untranslated ones), ``snapshot``, ``review`` (kept for a decision), ``skip`` or ``fail`` (``reason``)."""

    kind: str
    config: dict[str, Any] | None = None
    reason: str | None = None


def rule_decision(mapping: MigrationSourceMapping | None) -> str | None:
    """A person's decision about a smart playlist, as :func:`outcome` reads it: ``skip``/``rejected``, ``confirmed``
    (create it without the rules that don't translate, or with replacement rules), ``snapshot`` (keep it as a snapshot
    of its tracks), ``separate`` (a same-named playlist kept apart, nothing said about the rules) or None."""
    if mapping is None or mapping.decision is None:
        return None
    if mapping.decision in ("skip", "rejected"):
        return mapping.decision
    choice = (mapping.details or {}).get("review_choice")
    if choice == "snapshot":
        return "snapshot"
    if choice in ("without", "rules"):
        return "confirmed"
    return str(mapping.decision)


def outcome(translation: Translation | None, record: rec.SmartPlaylistRecord, mode: str, decision: str | None,
            replacement: dict[str, Any] | None = None) -> Outcome:  # fmt: skip
    """What happens to a smart playlist; ``decision`` is :func:`rule_decision`'s."""
    if decision in ("skip", "rejected"):
        return Outcome("skip")
    if translation is None:
        if record.items:
            return Outcome("snapshot")
        return Outcome(
            "fail", reason="This source holds neither the rules nor the tracks of this smart playlist."
        )
    if replacement is not None:
        return Outcome("smart", config=replacement)
    if translation.complete:
        return Outcome("smart", config=translation.config())
    if decision == "snapshot" and record.items:
        return Outcome("snapshot")  # a person chose to keep it as a snapshot of its tracks
    if decision == "confirmed" or mode == "exclude":
        if translation.partial_ok:
            return Outcome("partial", config=translation.config())
        if decision == "confirmed":
            return Outcome("fail", reason="None of its rules translate, so it can't be created without them.")
    if mode == "snapshot" and record.items:
        return Outcome("snapshot")
    return Outcome("review")


def _replacement(db: Session, source_id: uuid.UUID, key: str, mapping_id: uuid.UUID | None = None
                 ) -> dict[str, Any] | None:  # fmt: skip
    """Replacement rules a person chose in the review center (``choose`` with ``{"rules": ...}``): the latest decided
    item of this smart playlist (of its mapping when given, so two people's playlists with one source id stay
    apart). A later decision without rules (``confirm``) means no replacement."""
    query = select(MigrationReviewItem).where(
        MigrationReviewItem.source_id == source_id, MigrationReviewItem.kind == "unsupported_smart_rule",
        MigrationReviewItem.source_key == key, MigrationReviewItem.state == "resolved")  # fmt: skip
    if mapping_id is not None:
        query = query.where(MigrationReviewItem.mapping_id == mapping_id)
    item = db.scalar(query.order_by(MigrationReviewItem.resolved_at.desc().nulls_last()).limit(1))
    data = (item.resolution_data or {}) if item is not None else {}
    rules = data.get("rules") if isinstance(data, dict) else None
    if not isinstance(rules, dict):
        return None
    tree = rules.get("rules") if isinstance(rules.get("rules"), dict) else rules
    return {"rules": tree, "sort": rules.get("sort", "added"), "sort_direction": rules.get("sort_direction", "desc"),
            "limit_tracks": rules.get("limit_tracks"), "limit_minutes": rules.get("limit_minutes")}  # fmt: skip


def _config_hash(rules: Any, sort: Any, direction: Any, limit_tracks: Any, limit_minutes: Any) -> str:
    data = json.dumps([rules, sort, direction, limit_tracks, limit_minutes], sort_keys=True, default=str)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()[:32]


def _sp_hash(sp: SmartPlaylist) -> str:
    return _config_hash(sp.rules, sp.sort, sp.sort_direction, sp.limit_tracks, sp.limit_minutes)


def _safe(value: str | None) -> str | None:
    return migrate_playlists._safe(value)


# --- writing --------------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class _SmartWrite:
    maps: list[mappings.MappingWrite] = field(default_factory=list)
    created: list[str] = field(default_factory=list)
    snapshots: list[rec.PlaylistRecord] = field(default_factory=list)


def _snapshot_record(record: rec.SmartPlaylistRecord | rec.PlaylistRecord) -> rec.PlaylistRecord:
    """A smart playlist's current tracks as a static playlist record (labelled when it's written)."""
    key = (
        record.source_id
        if record.source_id.startswith(SNAPSHOT_PREFIX)
        else SNAPSHOT_PREFIX + record.source_id
    )
    if isinstance(record, rec.PlaylistRecord):
        return rec.PlaylistRecord(**{**{f: getattr(record, f) for f in record.__dataclass_fields__}, "source_id": key,
                                     "smart": True})  # fmt: skip
    return rec.PlaylistRecord(source_id=key, name=record.name, source_user_id=record.source_user_id,
                              items=list(record.items), smart=True, created_at=record.created_at,
                              extra={"format": record.format})  # fmt: skip


def _visibility(translation: Translation, opts: SmartOptions, owner: User) -> str:
    if opts.visibility != "keep" or owner.kind == "demo" or not translation.public:
        return "private"
    return "authenticated"


def _ours(
    db: Session, mapping: MigrationSourceMapping | None, owner: User
) -> tuple[Playlist, SmartPlaylist] | None:
    if mapping is None or mapping.dest_type != "playlist" or mapping.dest_id is None:
        return None
    playlist = db.get(Playlist, mapping.dest_id)
    if playlist is None or playlist.owner_id != owner.id or playlist.kind != "smart":
        return None
    sp = db.get(SmartPlaylist, playlist.id)
    return (playlist, sp) if sp is not None else None


def _named(db: Session, owner: User, name: str) -> Playlist | None:
    return db.scalar(select(Playlist).where(Playlist.owner_id == owner.id, func.lower(Playlist.name) == name.lower())
                     .order_by(Playlist.created_at, Playlist.id).limit(1))  # fmt: skip


def _details(record: rec.SmartPlaylistRecord, t: Translation | None, **extra: Any) -> dict[str, Any]:
    details: dict[str, Any] = {"format": record.format[:32], "name": record.name[:200]}
    if t is not None:
        details.update(conditions=t.conditions, translated=t.translated, untranslated=t.untranslated[:LIST_MAX],
                       notes=t.notes[:LIST_MAX])  # fmt: skip
    details.update(extra)
    return details


def _map(write: _SmartWrite, ctx: StageContext, record: rec.SmartPlaylistRecord, *, state: str,
         playlist: Playlist | None = None, details: dict[str, Any]) -> None:  # fmt: skip
    write.maps.append(mappings.MappingWrite(entity_type="smart_playlist", source_entity_id=record.source_id,
                                            source_user_id=ctx.scope.source_user_id,
                                            dest_type="playlist" if playlist is not None else None,
                                            dest_id=playlist.id if playlist is not None else None, state=state,
                                            source_hash=mappings.source_hash(record), details=details))  # fmt: skip


def _rules_text(record: rec.SmartPlaylistRecord) -> str | None:
    if record.rules_text:
        return record.rules_text[:RULES_TEXT_MAX]
    if record.rules is not None:
        return json.dumps(record.rules, ensure_ascii=False, default=str)[:RULES_TEXT_MAX]
    return None


def _review(
    ctx: StageContext, owner: User, record: rec.SmartPlaylistRecord, t: Translation, mode: str
) -> bool:
    """Ask about a smart playlist with rules Sonara can't express. True when the item was added (False: a person
    already decided it)."""
    mapping = mappings.upsert(ctx.db, ctx.source.id, "smart_playlist", record.source_id,
                              source_user_id=ctx.scope.source_user_id, state="review",
                              source_hash=mappings.source_hash(record), job_id=ctx.job.id,
                              details=_details(record, t, rules_text=_rules_text(record),
                                               translated_rules=t.config() if t.rules is not None else None))  # fmt: skip
    payload: dict[str, Any] = {"name": _safe(t.name or record.name), "format": record.format,
                               "conditions": t.conditions, "translated": t.translated,
                               "untranslated": [_safe(u) for u in t.untranslated[:LIST_MAX]],
                               "notes": [_safe(n) for n in t.notes[:LIST_MAX]], "can_create_without": t.partial_ok,
                               "can_snapshot": bool(record.items), "mode": mode,
                               "source_user_id": ctx.scope.source_user_id,
                               "text": "Some of its rules can't be expressed in Sonara."}  # fmt: skip
    if t.rules is not None:
        # the rules that translate, as a starting point for replacement rules (left out when too big for a payload)
        translated = t.config()
        if len(json.dumps(translated, default=str)) <= TRANSLATED_PAYLOAD_MAX:
            payload["translated_rules"] = translated
    # each choice only where it can work: without the untranslated rules when some translate, a snapshot when the
    # source lists the tracks; replacement rules always
    actions = [
        *(["confirm"] if t.partial_ok else []),
        "choose",
        *(["keep_separate"] if record.items else []),
        "skip",
        "defer",
    ]
    made = reviews.add(ctx.db, job=ctx.job, source_id=ctx.source.id, owner_id=owner.id, kind="unsupported_smart_rule",
                       source_key=record.source_id, category=ctx.category, mapping_id=mapping.id, payload=payload,
                       actions=actions)  # fmt: skip
    return made is not None


def _conflict_review(ctx: StageContext, owner: User, record: rec.SmartPlaylistRecord, name: str, target: Playlist
                     ) -> None:  # fmt: skip
    mapping = mappings.upsert(ctx.db, ctx.source.id, "smart_playlist", record.source_id,
                              source_user_id=ctx.scope.source_user_id, state="review", job_id=ctx.job.id)  # fmt: skip
    reviews.add(ctx.db, job=ctx.job, source_id=ctx.source.id, owner_id=owner.id, kind="playlist_conflict",
                source_key=record.source_id, category=ctx.category, mapping_id=mapping.id,
                payload={"name": _safe(name), "smart": True, "existing_playlist_id": target.id,
                         "existing_name": _safe(target.name), "source_user_id": ctx.scope.source_user_id},
                actions=["keep_separate", "skip", "defer"])  # fmt: skip


def _create(ctx: StageContext, write: _SmartWrite, owner: User, record: rec.SmartPlaylistRecord, t: Translation,
            result: BatchResult, plan: Outcome, opts: SmartOptions, mapping: MigrationSourceMapping | None) -> None:  # fmt: skip
    db = ctx.db
    assert plan.config is not None
    try:
        config = smart_service.validate_config(db, rules=plan.config.get("rules"), sort=plan.config.get("sort", "added"),
                                               sort_direction=plan.config.get("sort_direction", "desc"),
                                               limit_tracks=plan.config.get("limit_tracks"),
                                               limit_minutes=plan.config.get("limit_minutes"))  # fmt: skip
    except ValidationFailed as exc:
        result.fail(
            record.source_id, f"The translated rules weren't accepted: {exc.message}", "SmartPlaylistRecord"
        )
        return
    written = _config_hash(config.rules, config.sort, config.sort_direction, config.limit_tracks,
                           config.limit_minutes)  # fmt: skip
    partial = plan.kind == "partial"
    extra: dict[str, Any] = {"config_hash": written, "partial": partial}
    if partial:
        extra["rules_text"] = _rules_text(record)
    ours = _ours(db, mapping, owner)
    if ours is not None:
        playlist, sp = ours
        previous = (mapping.details or {}).get("config_hash") if mapping is not None else None
        if _sp_hash(sp) == written:
            result.duplicates_prevented += 1
        elif previous is not None and _sp_hash(sp) != previous:
            result.skipped += 1  # edited in Sonara since the last import: kept as it is
            extra["kept"] = "changed in Sonara since it was imported"
            extra["config_hash"] = previous
        else:
            before = {"rules": sp.rules, "sort": sp.sort, "sort_direction": sp.sort_direction,
                      "limit_tracks": sp.limit_tracks, "limit_minutes": sp.limit_minutes, "written": written}  # fmt: skip
            smart_service.update_config(db, playlist, sp, config)
            ctx.journal("updated", "smart_playlists", playlist.id, before=before)
            result.merged += 1
        _map(write, ctx, record, state="exact", playlist=playlist, details=_details(record, t, **extra,
                                                                                     name_given=playlist.name))  # fmt: skip
        return
    name = playlist_service.import_name(t.name or record.name, "Imported smart playlist")
    target = _named(db, owner, name)
    decided_separate = mapping is not None and mapping.decision in ("separate", "confirmed")
    if target is not None and not decided_separate:
        if opts.conflict == "skip":
            result.skipped += 1
            _map(
                write,
                ctx,
                record,
                state="skipped",
                details=_details(record, t, existing_playlist_id=str(target.id)),
            )
            return
        if opts.conflict == "ask":
            _conflict_review(ctx, owner, record, name, target)
            result.review += 1
            return
    description = t.description or ""
    if partial:
        description = f"{PARTIAL_NOTE}\n\n{description}" if description else PARTIAL_NOTE
    playlist, _ = smart_service.create(db, owner, name=name, description=description, folder_id=None,
                                       visibility=_visibility(t, opts, owner), config=config)  # fmt: skip
    write.created.append(str(playlist.id))
    result.imported += 1
    _map(write, ctx, record, state="exact", playlist=playlist,
         details=_details(record, t, **extra, name_given=playlist.name))  # fmt: skip


def write_smart_playlists(ctx: StageContext, records: list[Any]) -> BatchResult:
    """Write ``SmartPlaylistRecord`` s: translated rules, or the snapshot labelled "smart rules not available"."""
    result = BatchResult()
    owner, problem = migrate_playlists._owner(ctx)
    items: list[rec.SmartPlaylistRecord] = []
    write = _SmartWrite()
    for record in records:
        if isinstance(record, rec.SmartPlaylistRecord):
            items.append(record)
        elif isinstance(record, rec.PlaylistRecord):
            write.snapshots.append(_snapshot_record(record))
        else:
            result.fail(rec.record_key(record), "not a smart playlist", type(record).__name__)
    if owner is None:
        failed: list[rec.SmartPlaylistRecord | rec.PlaylistRecord] = [*items, *write.snapshots]
        for record in failed:
            result.fail(record.source_id, problem or "No Sonara account.", type(record).__name__)
        return result
    opts = smart_options(ctx.options)
    db = ctx.db
    existing = mappings.get_many(db, ctx.source.id, "smart_playlist", [r.source_id for r in items],
                                 source_user_id=ctx.scope.source_user_id)  # fmt: skip
    for record in items:
        mapping = existing.get(record.source_id)
        decision = rule_decision(mapping)
        t = translation_of(record, db)
        replacement = (_replacement(db, ctx.source.id, record.source_id, mapping.id if mapping is not None else None)
                       if decision == "confirmed" else None)  # fmt: skip
        mode = opts.mode_for(record.source_id)
        plan = outcome(t, record, mode, decision, replacement)
        if plan.kind == "skip":
            result.skipped += 1
            _map(write, ctx, record, state="skipped", details=_details(record, t))
        elif plan.kind == "fail":
            result.fail(record.source_id, plan.reason or "Not imported.", "SmartPlaylistRecord")
            _map(
                write,
                ctx,
                record,
                state="unmatched",
                details=_details(record, t, rules_text=_rules_text(record)),
            )
        elif plan.kind == "snapshot":
            write.snapshots.append(_snapshot_record(record))
            _map(write, ctx, record, state="exact", details=_details(record, t, snapshot=True))
        elif plan.kind == "review":
            assert t is not None
            result.review += int(_review(ctx, owner, record, t, mode))
        else:
            assert t is not None
            _create(ctx, write, owner, record, t, result, plan, opts, mapping)
    ids = mappings.upsert_many(db, ctx.source.id, write.maps, job_id=ctx.job.id)
    by_playlist = {str(w.dest_id): ids.get(w.key()) for w in write.maps if w.dest_id is not None}
    journal.record_many(db, ctx.job, "created", "playlists", write.created,
                        mapping_ids={k: v for k, v in by_playlist.items() if v is not None and k in write.created},
                        category=ctx.category, stage=ctx.stage.stage)  # fmt: skip
    if write.snapshots:
        result.merge(migrate_playlists.write_playlists(ctx, list(write.snapshots)))
    return result


def finish(ctx: StageContext) -> None:
    migrate_playlists.finish(ctx)


# --- preview --------------------------------------------------------------------------------------------------------


def _row(record: rec.SmartPlaylistRecord | rec.PlaylistRecord, t: Translation | None, plan: Outcome, mode: str
         ) -> dict[str, Any]:  # fmt: skip
    row: dict[str, Any] = {"source_id": record.source_id[:512], "name": _safe(record.name) or "",
                           "format": getattr(record, "format", "snapshot"), "outcome": plan.kind, "mode": mode,
                           "entries": len(record.items)}  # fmt: skip
    if t is not None:
        row.update(name=_safe(t.name or record.name) or "", conditions=t.conditions, translated=t.translated,
                   untranslated=[_safe(u) for u in t.untranslated[:LIST_MAX]],
                   notes=[_safe(n) for n in t.notes[:LIST_MAX]], can_create_without=t.partial_ok,
                   sort=t.sort, sort_direction=t.sort_direction, limit_tracks=t.limit_tracks)  # fmt: skip
    if plan.reason:
        row["reason"] = plan.reason
    return row


def estimate(pctx: PreviewContext) -> CategoryEstimate:
    """The compatibility table (per playlist: what translates, what doesn't and what will happen) without writing."""
    base = pctx.adapter.estimate(pctx.adapter_ctx, pctx.category, pctx.options)
    if base.unavailable:
        return base
    opts = smart_options(pctx.options)
    deadline = time.monotonic() + ESTIMATE_BUDGET_S
    rows: list[dict[str, Any]] = []
    counts: dict[str, int] = defaultdict(int)
    total = 0
    complete = True
    for scope in pctx.users:
        try:
            for page in pctx.adapter.iter_records(pctx.adapter_ctx, pctx.category, None,
                                                  source_user_id=scope.source_user_id):  # fmt: skip
                smart_records = [r for r in page.records if isinstance(r, rec.SmartPlaylistRecord)]
                decided = mappings.get_many(pctx.db, pctx.source.id, "smart_playlist",
                                            [r.source_id for r in smart_records],
                                            source_user_id=scope.source_user_id)  # fmt: skip
                for record in page.records:
                    if isinstance(record, rec.SmartPlaylistRecord):
                        mapping = decided.get(record.source_id)
                        t = translation_of(record, pctx.db)
                        mode = opts.mode_for(record.source_id)
                        plan = outcome(t, record, mode, rule_decision(mapping))
                    elif isinstance(record, rec.PlaylistRecord):
                        t, mode, plan = None, opts.untranslatable, Outcome("snapshot")
                    else:
                        continue
                    total += 1
                    counts[plan.kind] += 1
                    if t is not None and t.untranslated:
                        counts["untranslated"] += 1
                    if len(rows) < COMPATIBILITY_MAX:
                        rows.append(_row(record, t, plan, mode))
                if time.monotonic() > deadline:
                    complete = page.cursor is None
                    break
        except SourceUnreachable as exc:
            base.warnings.append(f"The source couldn't be read for the preview: {exc.message}")
            complete = False
        if not complete:
            break
    if complete:
        base.records = total
    base.unsupported = counts["untranslated"] or base.unsupported
    base.review = counts["review"] or None
    details = dict(base.details)
    details.update(compatibility=rows, complete=complete, smart=counts["smart"], partial=counts["partial"],
                   snapshots=counts["snapshot"], review=counts["review"], skipped=counts["skip"],
                   failed=counts["fail"], untranslatable=opts.untranslatable)  # fmt: skip
    if counts["untranslated"]:
        what = {
            "keep": "wait for your decision in the review queue",
            "exclude": "are created without those rules",
            "snapshot": "become snapshots of their tracks where the source lists them",
        }[opts.untranslatable]
        base.warnings.append(
            f"{counts['untranslated']} smart playlist(s) have rules Sonara can't express; they {what}."
        )
    if counts["snapshot"]:
        base.warnings.append(f"{counts['snapshot']} smart playlist(s) are imported as snapshots of their tracks: "
                             f"{SMART_LABEL.lower()}.")  # fmt: skip
    base.details = details
    return base


# --- rollback -------------------------------------------------------------------------------------------------------


def _uuid(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


def rollback(
    db: Session, job: MigrationJob, entries: list[MigrationJournalEntry], dry_run: bool
) -> RollbackOutcome:
    """Undo what the job wrote: smart playlists it created (unless someone renamed them or changed their rules since),
    rules it updated (put back unless changed since); snapshots go through the playlists rollback."""
    out = RollbackOutcome()
    rest: list[MigrationJournalEntry] = []
    for entry in entries:
        if entry.target_table == "smart_playlists" and entry.op == "updated":
            _rollback_update(db, entry, dry_run, out)
            continue
        if entry.target_table == "playlists" and entry.op == "created":
            playlist_id = _uuid(entry.target_id)
            playlist = db.get(Playlist, playlist_id) if playlist_id else None
            if playlist is not None and playlist.kind == "smart":
                _rollback_created(db, entry, playlist, dry_run, out)
                continue
        rest.append(entry)
    if rest:
        other = migrate_playlists.rollback(db, job, rest, dry_run)
        out.reverted.extend(other.reverted)
        out.kept_modified.extend(other.kept_modified)
        out.kept_referenced.extend(other.kept_referenced)
        out.review.extend(other.review)
        out.notes.extend(other.notes)
    return out


def _rollback_update(db: Session, entry: MigrationJournalEntry, dry_run: bool, out: RollbackOutcome) -> None:
    playlist_id = _uuid(entry.target_id)
    sp = db.get(SmartPlaylist, playlist_id) if playlist_id else None
    playlist = db.get(Playlist, playlist_id) if playlist_id else None
    before = entry.before or {}
    if sp is None or playlist is None:
        out.reverted.append(entry.id)
        return
    if before.get("written") and _sp_hash(sp) != before.get("written"):
        out.kept_modified.append(entry.id)
        out.notes.append(
            f"{playlist.name}: its rules changed after the import, so the earlier ones weren't put back."
        )
        return
    if not dry_run:
        config = smart_service.Config(rules=before.get("rules") or {"match": "all", "rules": []},
                                      sort=str(before.get("sort") or "added"),
                                      sort_direction=str(before.get("sort_direction") or "desc"),
                                      limit_tracks=before.get("limit_tracks"),
                                      limit_minutes=before.get("limit_minutes"))  # fmt: skip
        smart_service.update_config(db, playlist, sp, config)
    out.reverted.append(entry.id)


def _rollback_created(db: Session, entry: MigrationJournalEntry, playlist: Playlist, dry_run: bool,
                      out: RollbackOutcome) -> None:  # fmt: skip
    sp = db.get(SmartPlaylist, playlist.id)
    changed = False
    for mapping in mappings.by_dest(db, "playlist", playlist.id):
        details = mapping.details or {}
        if details.get("name_given") not in (None, playlist.name):
            changed = True
        if sp is not None and details.get("config_hash") not in (None, _sp_hash(sp)):
            changed = True
    if changed:
        out.kept_modified.append(entry.id)
        out.notes.append(f"{playlist.name}: kept, it was renamed or its rules changed after the import.")
        return
    if not dry_run:
        db.delete(playlist)
        db.flush()
    out.reverted.append(entry.id)


register_category("smart_playlists", estimate=estimate, apply=write_smart_playlists, finish=finish, rollback=rollback,
                  batch_size=BATCH_SIZE)  # fmt: skip

__all__ = ["SMART_LABEL", "UNTRANSLATABLE", "Outcome", "SmartOptions", "Translation", "estimate", "finish", "outcome",
           "rollback", "smart_options", "translate_nsp", "translate_sonara", "translation_of",
           "write_smart_playlists"]  # fmt: skip
