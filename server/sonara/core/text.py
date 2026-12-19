"""Plain text from external sources (feeds, provider descriptions, module items), standard library only.

:func:`plain_text` is how Sonara stores text it didn't write: tags are dropped (the contents of ``script``, ``style``
and similar elements with them), character references are decoded once, control and bidirectional override
characters are removed, whitespace is collapsed and the length is capped. The result is text, never markup: nothing in
it is executed, followed or rendered as HTML, and links inside it are just words.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from html.parser import HTMLParser

# elements whose contents are never text (scripts, styles, embedded documents)
_DROP = frozenset({"script", "style", "template", "noscript", "iframe", "object", "embed", "svg", "math", "head",
                   "title", "textarea", "select"})  # fmt: skip
# elements that separate words when the tags go
_BREAK = frozenset({"br", "p", "div", "li", "ul", "ol", "tr", "td", "th", "table", "h1", "h2", "h3", "h4", "h5",
                    "h6", "blockquote", "pre", "section", "article", "header", "footer", "hr", "dd", "dt"})  # fmt: skip
# bidirectional embeddings, overrides and isolates (they can disguise text), zero-width characters and the BOM
_INVISIBLE = re.compile("[​-‏‪-‮⁠-⁩﻿]")
_SPACE = re.compile(r"\s+")
ELLIPSIS = "…"
# what PostgreSQL's text and jsonb can't hold: a NUL, and half of a surrogate pair (JSON can write one, UTF-8 can't)
_UNSTORABLE = re.compile("[\x00\ud800-\udfff]")
MAX_NESTING = 40


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.dropping = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _DROP:
            self.dropping += 1
        elif tag in _BREAK:
            self.parts.append(" ")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _BREAK:
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in _DROP:
            self.dropping = max(0, self.dropping - 1)
        elif tag in _BREAK:
            self.parts.append(" ")

    def handle_data(self, data: str) -> None:
        if not self.dropping:
            self.parts.append(data)


def _visible(text: str) -> str:
    text = _INVISIBLE.sub("", text)
    return "".join(
        ch if ch in "\t\n\r " or unicodedata.category(ch) not in ("Cc", "Cf", "Cs", "Co") else " "
        for ch in text
    )


def plain_text(value: object, max_len: int) -> str:
    """``value`` as plain, single-line text of at most ``max_len`` characters (an ellipsis marks a cut). ``None``
    gives ``""``. Never raises for odd markup: unbalanced or broken tags are dropped like any others."""
    if max_len < 1:
        raise ValueError("max_len must be at least 1")
    if value is None:
        return ""
    raw = value if isinstance(value, str) else str(value)
    parser = _Text()
    try:
        parser.feed(raw)
        parser.close()
        text = "".join(parser.parts)
    except Exception:
        # html.parser is lenient; a failure means markup we won't interpret: keep no tags at all
        text = re.sub(r"<[^>]*>", " ", raw)
    text = _SPACE.sub(" ", _visible(text)).strip()
    if len(text) > max_len:
        text = text[: max_len - 1].rstrip() + ELLIPSIS if max_len > 1 else text[:1]
    return text


def storable[T](value: T) -> T:
    """``value`` (text, or something JSON can say) as it is. ValueError when a text in it can't be stored, or when lists and
    objects are in each other more than :data:`MAX_NESTING` deep."""
    waiting: list[tuple[object, int]] = [(value, 0)]
    while waiting:
        node, depth = waiting.pop()
        if isinstance(node, str):
            if _UNSTORABLE.search(node):
                raise ValueError("has a character that can't be stored")
        elif isinstance(node, Mapping | list | tuple):
            if depth >= MAX_NESTING:
                raise ValueError(f"is nested more than {MAX_NESTING} levels deep")
            inner = [*node.keys(), *node.values()] if isinstance(node, Mapping) else node
            waiting += [(child, depth + 1) for child in inner]
    return value


__all__ = ["ELLIPSIS", "MAX_NESTING", "plain_text", "storable"]
