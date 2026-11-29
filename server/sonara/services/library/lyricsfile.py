"""Lyricsfile: LRCLIB's lyrics format with word timings (https://github.com/tranxuanthang/lyricsfile, draft 1.0).

Sonara keeps lyrics as LRC text, so a Lyricsfile is read into enhanced LRC: every line starts with ``[mm:ss.xxx]``,
every word is preceded by ``<mm:ss.xxx>``, and a closing ``<mm:ss.xxx>`` marks a word that ends before the next one
starts. Line end times aren't kept (LRC has no place for them); everything shown in Sonara is.

The YAML is read defensively, as the draft asks: size and line limits, no aliases, no duplicate keys, no custom
tags, and only the plain scalars the format uses (``yes`` stays text, ``1:30`` isn't a number).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import yaml

MAX_BYTES = 512 * 1024
MAX_LINES = 5_000
MAX_WORDS = 500  # per line
MAX_MS = 999 * 60_000  # LRC minutes have at most three digits
VERSION = "1.0"

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_WORD_TAG = re.compile(r"<\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?>")
_LINE_TAG = re.compile(r"\[\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?\]")


class Invalid(ValueError):
    """The text isn't a Lyricsfile Sonara can read."""


class _Loader(yaml.SafeLoader):
    """Safe loading with the draft's restrictions and YAML 1.2-style plain scalars."""

    yaml_implicit_resolvers: dict[Any, Any] = {}  # PyYAML keeps these per class

    def compose_node(self, parent: Any, index: Any) -> Any:
        if self.check_event(yaml.AliasEvent):
            raise Invalid("aliases aren't allowed")
        return super().compose_node(parent, index)

    def construct_mapping(self, node: Any, deep: bool = False) -> dict[Any, Any]:
        if isinstance(node, yaml.MappingNode):
            seen: set[Any] = set()
            for key_node, _value in node.value:
                key = self.construct_object(key_node, deep=deep)
                try:
                    duplicate = key in seen
                    seen.add(key)
                except TypeError as exc:
                    raise Invalid("keys must be plain values") from exc
                if duplicate:
                    raise Invalid(f"duplicate key {key!r}")
        return super().construct_mapping(node, deep=deep)


_Loader.add_implicit_resolver(
    "tag:yaml.org,2002:bool", re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"), list("tTfF")
)
_Loader.add_implicit_resolver("tag:yaml.org,2002:int", re.compile(r"^[-+]?[0-9]+$"), list("-+0123456789"))
_Loader.add_implicit_resolver(
    "tag:yaml.org,2002:null", re.compile(r"^(?:~|null|Null|NULL|)$"), ["~", "n", "N", ""]
)


@dataclass(frozen=True, slots=True)
class Word:
    text: str
    start_ms: int
    end_ms: int | None


@dataclass(frozen=True, slots=True)
class Line:
    text: str
    start_ms: int
    end_ms: int | None
    words: tuple[Word, ...]


@dataclass(frozen=True, slots=True)
class Document:
    lines: tuple[Line, ...]
    plain: str | None
    instrumental: bool

    @property
    def word_synced(self) -> bool:
        return any(line.words for line in self.lines)


def _ms(value: Any, what: str, *, required: bool) -> int | None:
    if value is None and not required:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise Invalid(f"{what} must be a whole number of milliseconds")
    return value


def _end(value: Any, start: int, what: str) -> int | None:
    end = _ms(value, what, required=False)
    if end is not None and end < start:
        raise Invalid(f"{what} is before the start")
    return end


def _text(value: Any, what: str) -> str:
    if not isinstance(value, str):
        raise Invalid(f"{what} must be text")
    return value


def _mapping(value: Any, what: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise Invalid(f"{what} must be a mapping")
    return value


def _line(raw: Any) -> Line:
    item = _mapping(raw, "a line")
    start = _ms(item.get("start_ms"), "a line's start_ms", required=True)
    assert start is not None
    end = _end(item.get("end_ms"), start, "a line's end_ms")
    words_raw = item.get("words") or []
    if not isinstance(words_raw, list):
        raise Invalid("words must be a list")
    words: list[Word] = []
    for raw_word in words_raw[:MAX_WORDS]:
        word = _mapping(raw_word, "a word")
        word_start = _ms(word.get("start_ms"), "a word's start_ms", required=True)
        assert word_start is not None
        words.append(Word(_text(word.get("text"), "a word's text"), word_start,
                          _end(word.get("end_ms"), word_start, "a word's end_ms")))  # fmt: skip
    return Line(_text(item.get("text"), "a line's text"), start, end, tuple(words))


def parse(text: str) -> Document:
    """Read a Lyricsfile. Raises ``Invalid`` for anything that isn't a version 1.0 document."""
    if len(text.encode("utf-8", "replace")) > MAX_BYTES:
        raise Invalid("the document is too large")
    try:
        data = yaml.load(text, Loader=_Loader)  # noqa: S506 (a SafeLoader subclass)
    except RecursionError as exc:
        raise Invalid("the document is nested too deeply") from exc
    except yaml.YAMLError as exc:
        raise Invalid(f"not valid YAML ({type(exc).__name__})") from exc
    document = _mapping(data, "the document")
    if document.get("version") != VERSION:
        raise Invalid("unsupported Lyricsfile version")
    metadata = _mapping(document.get("metadata"), "metadata")
    lines_raw = document.get("lines") or []
    if not isinstance(lines_raw, list):
        raise Invalid("lines must be a list")
    plain = document.get("plain")
    if plain is not None and not isinstance(plain, str):
        raise Invalid("plain must be text")
    lines = tuple(_line(raw) for raw in lines_raw[:MAX_LINES])
    return Document(lines=lines, plain=plain, instrumental=metadata.get("instrumental") is True)


# --- to LRC ---------------------------------------------------------------------------------------------------


def _clean(text: str) -> str:
    """One line of text that LRC parsing reads back the same: no line breaks, control characters or timestamps."""
    text = _WORD_TAG.sub("", _CONTROL.sub(" ", text))
    while match := _LINE_TAG.match(text.lstrip()):
        text = text.lstrip()[match.end() :]
    return text


def stamp(ms: int, brackets: str = "[]") -> str:
    minutes, rest = divmod(ms, 60_000)
    return f"{brackets[0]}{minutes:02d}:{rest // 1000:02d}.{rest % 1000:03d}{brackets[1]}"


def _words_lrc(words: tuple[Word, ...]) -> str:
    kept = [w for w in words if w.start_ms <= MAX_MS and _clean(w.text)]
    out: list[str] = []
    for i, word in enumerate(kept):
        out.append(stamp(word.start_ms, "<>") + _clean(word.text))
        following = kept[i + 1] if i + 1 < len(kept) else None
        if (
            word.end_ms is not None
            and word.end_ms <= MAX_MS
            and (following is None or following.start_ms > word.end_ms)
        ):
            out.append(stamp(word.end_ms, "<>"))  # the word ends before the next one starts
    return "".join(out)


def to_lrc(document: Document) -> str | None:
    """Enhanced LRC for the document's timed lines, or None when it has none."""
    rows: list[str] = []
    for line in sorted(document.lines, key=lambda x: x.start_ms):
        if line.start_ms > MAX_MS:
            continue
        body = _words_lrc(line.words) if line.words else ""
        rows.append(stamp(line.start_ms) + (body or _clean(line.text).strip()))
    return "\n".join(rows) or None


# --- from Sonara's lyrics ---------------------------------------------------------------------------------------


class _Dumper(yaml.SafeDumper):
    """Block style; text with line breaks as literal blocks (``|``), as the draft asks for ``plain``."""


def _text_representer(dumper: yaml.SafeDumper, value: str) -> yaml.ScalarNode:
    style = "|" if "\n" in value else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)


_Dumper.add_representer(str, _text_representer)


def document(lines: list[Line], *, title: str, artist: str, album: str | None, duration_ms: int | None,
             language: str | None, plain: str | None) -> dict[str, Any]:  # fmt: skip
    """A Lyricsfile document (as data) from timed lines."""
    metadata: dict[str, Any] = {"title": title, "artist": artist}
    if album:
        metadata["album"] = album
    if duration_ms:
        metadata["duration_ms"] = int(duration_ms)
    if language and re.fullmatch(r"[a-z]{2}", language.strip().lower()):
        metadata["language"] = language.strip().lower()
    items: list[dict[str, Any]] = []
    for line in sorted(lines, key=lambda x: x.start_ms):
        item: dict[str, Any] = {"text": line.text, "start_ms": int(line.start_ms)}
        if line.end_ms is not None:
            item["end_ms"] = int(line.end_ms)
        if line.words:
            words = []
            for word in line.words:
                entry: dict[str, Any] = {"text": word.text, "start_ms": int(word.start_ms)}
                if word.end_ms is not None and word.end_ms >= word.start_ms:
                    entry["end_ms"] = int(word.end_ms)
                words.append(entry)
            item["words"] = words
        items.append(item)
    out: dict[str, Any] = {"version": VERSION, "metadata": metadata}
    if items:
        out["lines"] = items
    if plain and plain.strip():
        out["plain"] = plain.strip() + "\n"
    return out


def dump(data: dict[str, Any]) -> str:
    """Lyricsfile YAML text (UTF-8, block style, keys in the draft's order)."""
    return yaml.dump(
        data, Dumper=_Dumper, sort_keys=False, allow_unicode=True, default_flow_style=False, width=4096
    )
