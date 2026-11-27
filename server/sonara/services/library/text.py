"""Text normalization shared by the scanner, search and (later) the matching engine."""

from __future__ import annotations

import re
import unicodedata

_SPACE = re.compile(r"\s+")
_PUNCT = re.compile(r"[^\w\s]", re.UNICODE)
_LEADING_ARTICLE = re.compile(r"^(the|a|an)\s+", re.IGNORECASE)
# Unambiguous separators for several artists in one tag value. "&", "+", "and" and "," are NOT split:
# they are part of many names ("Simon & Garfunkel", "Earth, Wind & Fire"). Multi-value tags
# (ARTISTS, repeated Vorbis ARTIST fields) are preferred over splitting whenever present.
_ARTIST_SPLIT = re.compile(r"\s*(?:;|\s/\s|\x00|\s(?:feat\.?|ft\.?|featuring)\s)\s*", re.IGNORECASE)
_FEAT_IN_TITLE = re.compile(r"[\(\[]\s*(?:feat\.?|ft\.?|featuring)\s+([^\)\]]+)[\)\]]", re.IGNORECASE)


def fold(value: str | None) -> str:
    """Lowercase, strip accents and collapse whitespace: 'Beyoncé  Knowles' -> 'beyonce knowles'."""
    if not value:
        return ""
    decomposed = unicodedata.normalize("NFKD", value)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return _SPACE.sub(" ", stripped.casefold()).strip()


def search_key(value: str | None) -> str:
    """``fold`` plus punctuation removal, used for search documents and queries."""
    return _SPACE.sub(" ", _PUNCT.sub(" ", fold(value))).strip()


def sort_name(name: str) -> str:
    """'The Beatles' -> 'Beatles, The' style sort key (folded)."""
    folded = fold(name)
    match = _LEADING_ARTICLE.match(folded)
    if match:
        return f"{folded[match.end() :]}, {match.group(1)}"
    return folded


def split_artists(value: str | None) -> list[str]:
    """Split a combined artist tag ("A feat. B", "A; B", "A / B") into individual names.

    Only explicit separators are used; duplicates are removed while preserving order.
    """
    if not value:
        return []
    parts = [p.strip() for p in _ARTIST_SPLIT.split(value) if p and p.strip()]
    seen: set[str] = set()
    result = []
    for part in parts:
        key = fold(part)
        if key and key not in seen:
            seen.add(key)
            result.append(part)
    return result


def featured_from_title(title: str) -> list[str]:
    """Extract featured artists written in a title: 'Song (feat. X & Y)' -> ['X', 'Y']."""
    names: list[str] = []
    for match in _FEAT_IN_TITLE.finditer(title or ""):
        names.extend(re.split(r"\s*(?:,|&|\band\b)\s*", match.group(1)))
    return [n.strip() for n in names if n.strip()]


_VERSION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (tag, re.compile(pattern, re.IGNORECASE))
    for tag, pattern in (
        ("live", r"\blive\b"),
        ("remix", r"\b(remix|rmx|mix\))"),
        ("acoustic", r"\bacoustic\b"),
        ("instrumental", r"\binstrumental\b"),
        ("karaoke", r"\bkaraoke\b"),
        ("demo", r"\bdemo\b"),
        ("remaster", r"\bremaster(ed)?\b"),
        ("sped_up", r"\b(sped[\s-]?up|speed[\s-]?up|nightcore)\b"),
        ("slowed", r"\bslowed\b"),
        ("radio_edit", r"\bradio\s+edit\b"),
        ("extended", r"\bextended\b"),
        ("cover", r"\bcover\b"),
    )
)
_BRACKETED = re.compile(r"[\(\[\{]([^\)\]\}]*)[\)\]\}]|\s-\s(.+)$")


def version_tags(title: str | None) -> list[str]:
    """Recognize version markers in bracketed/suffixed title parts: 'Song (Live at X)' -> ['live'].

    Only the decorated parts are inspected so a song literally titled "Live Forever" is not tagged.
    """
    if not title:
        return []
    decorations = " ".join(a or b for a, b in _BRACKETED.findall(title))
    return [tag for tag, pattern in _VERSION_PATTERNS if pattern.search(decorations)]


def clean(value: object, limit: int = 500) -> str | None:
    """Trim a tag value to a non-empty, bounded string (or None)."""
    if value is None:
        return None
    text = str(value).replace("\x00", " ").strip()
    if not text:
        return None
    return text[:limit]
