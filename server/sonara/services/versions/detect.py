"""Version detection from text: titles, source titles (video titles), tags and MusicBrainz attributes.

Only *decorations* are inspected — bracketed parts, a trailing " - …" part and a leading "Nightcore - " — so a
song literally called "Live Forever" or "Cover Me Up" is not tagged. Several types can apply at once ("Acoustic
Cover" is a cover and acoustic). Names found in decorations become credit hints: "(X Remix)" credits X as the
remixer, "(cover by Y)" credits Y as the cover artist, "(X cover)" and "(originally by X)" name the original
artist. Titles themselves are never changed: the base title is only used to find other versions.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass, field

from sonara.services.library.text import fold, search_key

TITLE, SOURCE, TAGS, MUSICBRAINZ = 0.8, 0.75, 0.9, 0.95
# Phase 33: tags from external providers (Last.fm) are weak evidence: never enough to confirm a type on their own.
PROVIDER = 0.45


@dataclass(frozen=True, slots=True)
class Detection:
    slug: str
    confidence: float
    evidence: str
    origin: str  # title | source_title | tags | musicbrainz | audio | provider | module


@dataclass(frozen=True, slots=True)
class CreditHint:
    name: str
    role: str  # remixer | cover_artist | original_artist | editor
    evidence: str


@dataclass(slots=True)
class Parsed:
    base_title: str  # display form without version decorations ("Song")
    key: str  # folded base title used to find other versions ("song")
    versions: list[Detection] = field(default_factory=list)
    credits: list[CreditHint] = field(default_factory=list)

    @property
    def slugs(self) -> set[str]:
        return {d.slug for d in self.versions}


# (slug, pattern) applied to each decoration. Order matters only for readability; overlaps are resolved below.
_RULES: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (slug, re.compile(pattern, re.IGNORECASE))
    for slug, pattern in (
        ("nightcore", r"\bnightcore\b"),
        ("daycore", r"\bdaycore\b"),
        ("slowed_reverb", r"\bslowed\s*(?:\+|&|and|n'?|x|/)\s*reverb(?:ed)?\b|\bslowed\s+reverb\b"),
        ("slowed", r"\bslowed(?:\s+down)?\b"),
        ("sped_up", r"\b(?:sped|speed)[\s-]?up\b"),
        ("8d_audio", r"\b8d(?:\s+audio)?\b"),
        ("original", r"\boriginal\s+(?:mix|version)\b"),
        ("extended_mix", r"\bextended(?:\s+(?:mix|version|edit))?\b"),
        ("radio_edit", r"\bradio\s+(?:edit|version|mix)\b"),
        ("mashup", r"\bmash[\s-]?up\b"),
        ("medley", r"\bmedley\b"),
        ("remix", r"\b(?:remix(?:ed)?|rmx|re-?edit|bootleg|vip\s+mix|club\s+mix|dub\s+mix)\b"),
        ("cover", r"\bcover(?:ed)?\b"),
        ("acoustic", r"\bacoustic\b|\bunplugged\b"),
        ("instrumental", r"\binstrumental\b|\boff[\s-]?vocal\b"),
        ("karaoke", r"\bkaraoke\b|\bbacking\s+track\b|\bsing[\s-]?along\b"),
        ("live", r"\blive\b|\bin\s+concert\b"),
        ("orchestral", r"\borchestral\b|\borchestra\b|\bsymphonic\b"),
        ("piano", r"\bpiano\b"),
        ("vocal_arrangement", r"\ba\s?cappella\b|\bvocal\s+(?:version|arrangement)\b|\bchoir\b"),
        ("music_box", r"\bmusic\s?box\b"),
        ("lofi", r"\blo-?fi\b"),
        ("chiptune", r"\b(?:8|16)[\s-]?bit\b|\bchiptune\b"),
        ("remastered", r"\bremaster(?:ed)?\b"),
        ("re_recorded", r"\bre-?record(?:ed|ing)?\b|\bnew\s+recording\b"),
        ("clean", r"\bclean(?:\s+(?:version|edit))?\b|\bradio\s+clean\b"),
        ("explicit", r"\bexplicit(?:\s+version)?\b"),
        ("demo", r"\bdemo\b"),
        ("unreleased", r"\bunreleased(?:\s+(?:version|song|track|demo))?\b|\bleak(?:ed)?\b"),
        ("fan_edit", r"\bfan[\s-]?(?:edit|made)\b"),
        ("translation", r"\btranslat(?:ed|ion)\b|\b(?:english|spanish|french|german|japanese|korean|italian|"
                        r"portuguese|russian|chinese)\s+(?:version|ver\.?|cover)\b"),
    )
)  # fmt: skip

_BRACKETED = re.compile(r"[\(\[\{【「『]([^\)\]\}】」』]*)[\)\]\}】」』]")
_TRAILING = re.compile(r"\s[-–—|]\s+(.+)$")  # noqa: RUF001
_DASHES = "-–—"  # noqa: RUF001
_PREFIX = re.compile(
    r"^\s*(nightcore|daycore|8d(?:\s+audio)?|lo-?fi|sped\s*up|slowed)\s*[" + _DASHES + r":|]\s*",
    re.IGNORECASE,
)
_FEAT = re.compile(r"[\(\[]\s*(?:feat\.?|ft\.?|featuring|with)\s+[^\)\]]+[\)\]]", re.IGNORECASE)
_REMIXER = re.compile(r"^\s*(.+?)\s+(?:remix|rmx|re-?edit|bootleg|vip\s+mix|mix)\s*$", re.IGNORECASE)
_COVER_BY = re.compile(r"\bcover(?:ed)?\s+by\s+(.+)$", re.IGNORECASE)
_X_COVER = re.compile(r"^\s*(.+?)\s+(?:acoustic\s+|piano\s+|rock\s+|metal\s+)?cover\s*$", re.IGNORECASE)
_ORIGINALLY = re.compile(r"\boriginal(?:ly)?\s+(?:performed\s+)?by\s+(.+)$", re.IGNORECASE)
_EDIT_BY = re.compile(r"\b(?:edit(?:ed)?|nightcore|sped\s*up|slowed)\s+by\s+(.+)$", re.IGNORECASE)
# "X Mix" words that are not a remixer's name.
_NOT_REMIXERS = {"original", "extended", "radio", "album", "single", "main", "club", "dub", "vip", "clean",
                 "explicit", "instrumental", "the", "a", "new", "full", "short", "long", "official"}  # fmt: skip
_NOT_ORIGINAL_ARTISTS = {"acoustic", "piano", "rock", "metal", "live", "a", "the", "my", "female", "male",
                         "band", "official", "guitar", "violin", "cello", "orchestral", "instrumental"}  # fmt: skip


Rules = tuple[tuple[str, re.Pattern[str]], ...]


def decorations(title: str, extra: Rules = ()) -> tuple[list[str], str]:
    """(decorated parts, the title with them removed). ``extra``: the keyword rules of custom types, which also make a
    trailing " - …" part a decoration."""
    parts: list[str] = []
    rest = title
    prefix = _PREFIX.match(rest)
    if prefix:
        parts.append(prefix.group(1))
        rest = rest[prefix.end() :]
    for match in _BRACKETED.finditer(rest):
        parts.append(match.group(1))
    rest = _BRACKETED.sub(" ", rest)
    trailing = _TRAILING.search(rest)
    if trailing and any(rule.search(trailing.group(1)) for _, rule in (*_RULES, *extra)):
        parts.append(trailing.group(1))
        rest = rest[: trailing.start()]
    return [p.strip() for p in parts if p and p.strip()], re.sub(r"\s+", " ", rest).strip(" -–—|")  # noqa: RUF001


def _credits(part: str, slugs: set[str]) -> list[CreditHint]:
    hints: list[CreditHint] = []
    if "remix" in slugs and (m := _REMIXER.match(part)):
        name = m.group(1).strip(" -")
        if name and fold(name) not in _NOT_REMIXERS and len(name) <= 100:
            hints.append(CreditHint(name, "remixer", part))
    if m := _COVER_BY.search(part):
        hints.append(CreditHint(m.group(1).strip(" -"), "cover_artist", part))
    elif "cover" in slugs and (m := _X_COVER.match(part)):
        name = m.group(1).strip(" -")
        words = fold(name).split()
        if (
            name
            and words
            and words[-1] not in _NOT_ORIGINAL_ARTISTS
            and fold(name) not in _NOT_ORIGINAL_ARTISTS
        ):
            hints.append(CreditHint(name, "original_artist", part))
    if m := _ORIGINALLY.search(part):
        hints.append(CreditHint(m.group(1).strip(" -"), "original_artist", part))
    if m := _EDIT_BY.search(part):
        hints.append(CreditHint(m.group(1).strip(" -"), "editor", part))
    return hints


def parse(
    title: str | None, *, origin: str = "title", confidence: float | None = None, extra: Rules = ()
) -> Parsed:
    """Version types and credit hints written in a title. ``extra``: keyword rules of custom and module types
    (:func:`keyword_rules`), checked like the built-in patterns."""
    text = title or ""
    weight = confidence if confidence is not None else (SOURCE if origin == "source_title" else TITLE)
    parts, rest = decorations(_FEAT.sub(" ", text), extra)
    found: dict[str, Detection] = {}
    credits: list[CreditHint] = []
    for part in parts:
        slugs: set[str] = set()
        for slug, rule in (*_RULES, *extra):
            if rule.search(part):
                slugs.add(slug)
        if "slowed_reverb" in slugs:
            slugs.discard("slowed")
        if slugs & {"extended_mix", "radio_edit", "original"} and not re.search(r"\bremix\b", part, re.I):
            slugs.discard("remix")
        if "mashup" in slugs:
            slugs.discard("remix")
        if "remix" not in slugs and _REMIXER.match(part) and not (slugs - {"remix"}):
            name = _REMIXER.match(part).group(1)  # type: ignore[union-attr]
            if fold(name) not in _NOT_REMIXERS:
                slugs.add("remix")  # "(Someone Mix)"
        for slug in slugs:
            if slug not in found:
                found[slug] = Detection(slug, weight, part[:300], origin)
        credits.extend(_credits(part, slugs))
    base = rest or text
    return Parsed(base_title=base, key=title_key(base), versions=list(found.values()), credits=credits)


def title_key(title: str | None) -> str:
    """The folded base title used to look for other versions ("Song (Live) [feat. X]" -> "song")."""
    if not title:
        return ""
    _, rest = decorations(_FEAT.sub(" ", title))
    return search_key(rest or title)[:500]


# Display names of built-in types for folder templates, and which one names a recording's version first.
NAMES = {"original": "Original", "cover": "Cover", "nightcore": "Nightcore", "daycore": "Daycore", "sped_up": "Sped Up",
         "slowed": "Slowed", "slowed_reverb": "Slowed + Reverb", "remix": "Remix", "mashup": "Mashup",
         "acoustic": "Acoustic", "instrumental": "Instrumental", "karaoke": "Karaoke", "live": "Live",
         "orchestral": "Orchestral", "piano": "Piano", "vocal_arrangement": "Vocal", "music_box": "Music Box",
         "lofi": "Lo-Fi", "chiptune": "Chiptune", "extended_mix": "Extended Mix", "radio_edit": "Radio Edit",
         "remastered": "Remastered", "re_recorded": "Re-recorded", "clean": "Clean", "explicit": "Explicit",
         "demo": "Demo", "fan_edit": "Fan Edit", "translation": "Translation", "medley": "Medley",
         "8d_audio": "8D Audio", "unreleased": "Unreleased", "other": "Other", "unknown": "Unknown"}  # fmt: skip
PRECEDENCE = ("nightcore", "daycore", "slowed_reverb", "sped_up", "slowed", "8d_audio", "mashup", "medley", "remix",
              "cover", "karaoke", "instrumental", "live", "acoustic", "piano", "orchestral", "vocal_arrangement",
              "music_box", "lofi", "chiptune", "translation", "re_recorded", "unreleased", "demo", "fan_edit",
              "extended_mix", "radio_edit", "clean", "explicit", "remastered")  # fmt: skip


def main_type(slugs: set[str] | list[str]) -> str | None:
    """The version type that best names a recording ("nightcore" over "remastered"); None for an original."""
    kinds = set(slugs) - {"original", "unknown"}
    for slug in PRECEDENCE:
        if slug in kinds:
            return slug
    return sorted(kinds)[0] if kinds else None


def template_fields(title: str, artists: list[str], tags: dict[str, object] | None = None) -> dict[str, str]:
    """Values for the version placeholders of folder templates, from what the file says about itself."""
    parsed = parse(title)
    tagged = from_tags(tags or {})
    slugs = parsed.slugs | {d.slug for d in tagged.versions}
    hints = parsed.credits + tagged.credits
    main = main_type(slugs)

    def credit(role: str) -> str:
        return next((h.name for h in hints if h.role == role), "")

    return {"version_type": NAMES.get(main, main.replace("_", " ").title()) if main else "",
            "original_artist": credit("original_artist"), "original_title": parsed.base_title if main else "",
            "performing_artist": ", ".join(artists), "remix_artist": credit("remixer"), "editor": credit("editor"),
            "composition_id": ""}  # fmt: skip


# Tags some taggers use for versions (Picard's ``SUBTITLE``/``VERSION``, ID3 ``TIT3``, ``MIXARTIST``/``REMIXER``).
def from_tags(tags: dict[str, object], extra: Rules = ()) -> Parsed:
    lowered = {str(k).lower(): v for k, v in (tags or {}).items()}
    out = Parsed(base_title="", key="")
    for key in ("version", "subtitle", "tit3", "mixname"):
        value = lowered.get(key)
        if isinstance(value, list):
            value = value[0] if value else None
        if value:
            parsed = parse(f"x ({value})", origin="tags", confidence=TAGS, extra=extra)
            out.versions.extend(parsed.versions)
            out.credits.extend(parsed.credits)
    for key in ("remixer", "mixartist", "tpe4"):
        value = lowered.get(key)
        if isinstance(value, list):
            value = value[0] if value else None
        if value:
            out.credits.append(CreditHint(str(value)[:200], "remixer", f"{key}={value}"[:300]))
            if not any(d.slug == "remix" for d in out.versions):
                out.versions.append(Detection("remix", TAGS, f"{key}={value}"[:300], "tags"))
    return out


# MusicBrainz work-relationship attributes and recording-relationship types.
MB_WORK_ATTRIBUTES = {"cover": "cover", "live": "live", "instrumental": "instrumental", "medley": "medley",
                      "karaoke": "karaoke"}  # fmt: skip
MB_RECORDING_LINKS = {"remix": "remix", "edit": "radio_edit", "mashes up": "mashup", "DJ-mix": "remix"}


FASTER_EDITS = frozenset({"nightcore", "sped_up"})
SLOWER_EDITS = frozenset({"daycore", "slowed", "slowed_reverb"})


def tempo_relation(
    ratio_bpm: float | None,
    ratio_duration: float | None,
    key_shift: float | None,
    declared: Collection[str] = (),
) -> tuple[str, float] | None:
    """Is recording A a speed-changed edit of B? Ratios are A/B. Nightcore raises tempo and pitch together
    (about 1.2-1.35 times, 3-5 semitones up); daycore lowers both; sped up/slowed may keep the pitch.

    Returns (slug, evidence strength 0-1) or None. A plain fingerprint comparison misses these edits, so this
    uses the local analysis (BPM, key) and durations; it is evidence for review, never proof. The measured tempo
    is required: two songs nearly always differ in length, so the lengths only back the tempo up. ``declared`` is
    what A says it is (its version types); a change the other way ("Nightcore" on a slower recording) is no
    evidence.
    """
    import math

    if not ratio_bpm or ratio_bpm <= 0:
        return None
    ratio = ratio_bpm
    if ratio_duration and abs(ratio_bpm * ratio_duration - 1) > 0.08:
        return None  # tempo and length disagree: not a pure speed change
    if 0.95 <= ratio <= 1.05:
        return None
    expected_shift = 12 * math.log2(ratio)
    pitch_follows = key_shift is not None and min(abs(((key_shift - expected_shift) + 6) % 12 - 6), 12) <= 1.0
    if 1.08 <= ratio <= 1.5:
        found = ("nightcore", 0.8) if pitch_follows else ("sped_up", 0.6)
    elif 0.65 <= ratio <= 0.92:
        found = ("daycore", 0.75) if pitch_follows else ("slowed", 0.6)
    else:
        return None
    said = set(declared)
    if (said & SLOWER_EDITS and not said & FASTER_EDITS and found[0] in FASTER_EDITS) or (
        said & FASTER_EDITS and not said & SLOWER_EDITS and found[0] in SLOWER_EDITS
    ):
        return None  # it says it was sped up but it is slower, or the other way round
    return found


# --- Phase 33: custom keywords, mashup titles, work identifiers and provider tags --------------------------------

MAX_KEYWORDS = 20
KEYWORD = re.compile(r"^[^\W_](?:[\w '&+.-]{0,58}[^\W_])?$")


def clean_keywords(values: Collection[str]) -> list[str]:
    """The keywords of a custom type, checked: plain words or phrases (letters, digits, spaces, ' & + . -), 1 to 60
    characters, at most 20, duplicates dropped. They're matched as whole words, never as patterns. Raises
    ``ValueError`` with a message for people."""
    out: list[str] = []
    for value in values:
        text = " ".join(str(value).split())
        if not text:
            continue
        if not KEYWORD.fullmatch(text):
            raise ValueError(
                f"“{text[:60]}”: use letters, numbers, spaces and ' & + . - (up to 60 characters)"
            )
        if text.casefold() not in {k.casefold() for k in out}:
            out.append(text)
    if len(out) > MAX_KEYWORDS:
        raise ValueError(f"at most {MAX_KEYWORDS} keywords")
    return out


def keyword_pattern(keywords: Collection[str]) -> re.Pattern[str] | None:
    """One case-insensitive pattern matching any of the keywords as whole words (spaces match any spacing). Built
    from escaped literals only, so it can't backtrack badly whatever people type."""
    parts = [r"\s+".join(re.escape(word) for word in k.split()) for k in keywords if k.split()]
    if not parts:
        return None
    return re.compile(
        r"(?<!\w)(?:" + "|".join(sorted(parts, key=len, reverse=True)) + r")(?!\w)", re.IGNORECASE
    )


def keyword_rules(types: Collection[tuple[str, Collection[str]]]) -> Rules:
    """Detection rules for custom and module types: (slug, keywords) pairs → (slug, pattern)."""
    out = []
    for slug, keywords in types:
        pattern = keyword_pattern(keywords)
        if pattern is not None:
            out.append((slug, pattern))
    return tuple(out)


_MASHUP_SPLIT = re.compile(r"\s+(?:x|×|vs\.?|versus|/)\s+", re.IGNORECASE)  # noqa: RUF001
_MASHUP_WORD = re.compile(r"^\s*(?:mash[\s-]?up|medley)\s*[:" + _DASHES + r"]\s*", re.IGNORECASE)


def mashup_parts(title: str | None) -> list[str]:
    """The songs a mashup title names: "A x B", "A vs. B", "A / B" (on the base title, without its decorations, and
    without a leading "Mashup:"). Each part may still be "Artist - Song". Empty unless at least two parts."""
    if not title:
        return []
    _, rest = decorations(_FEAT.sub(" ", title))
    rest = _MASHUP_WORD.sub("", rest)
    parts = [p.strip(" -–—|") for p in _MASHUP_SPLIT.split(rest)]  # noqa: RUF001
    parts = [p for p in parts if len(p) >= 2]
    return parts[:6] if len(parts) >= 2 else []


def song_of(part: str) -> list[str]:
    """The song a mashup part names: "Artist - Song" gives ["Song", "Artist"] (either side may be the song), a bare
    title gives itself."""
    pieces = [p.strip() for p in re.split(r"\s+[" + _DASHES + r"]\s+", part, maxsplit=1) if p.strip()]
    return [pieces[1], pieces[0]] if len(pieces) == 2 else pieces


_ISWC = re.compile(r"^T-?(\d{3})\.?(\d{3})\.?(\d{3})-?(\d)$", re.IGNORECASE)
_WORK_KEYS = ("musicbrainz_workid", "musicbrainz work id", "txxx:musicbrainz work id",
              "----:com.apple.itunes:musicbrainz work id")  # fmt: skip
_ISWC_KEYS = ("iswc", "txxx:iswc", "----:com.apple.itunes:iswc")


def normalize_iswc(value: str | None) -> str | None:
    """ "T0345246801", "T-034.524.680-1" → "T-034.524.680-1"; None when it isn't an ISWC."""
    match = _ISWC.fullmatch((value or "").strip())
    return f"T-{match.group(1)}.{match.group(2)}.{match.group(3)}-{match.group(4)}" if match else None


def work_identifiers(tags: dict[str, object]) -> tuple[str | None, str | None]:
    """(MusicBrainz work id, ISWC) from a file's raw tags (Picard writes ``MUSICBRAINZ_WORKID`` /
    ``TXXX:MusicBrainz Work Id``; ``ISWC``), checked; (None, None) when absent."""
    import uuid

    lowered = {str(k).lower(): v for k, v in (tags or {}).items()}

    def first(keys: tuple[str, ...]) -> str | None:
        for key in keys:
            value = lowered.get(key)
            if isinstance(value, list):
                value = value[0] if value else None
            if value:
                return str(value).strip()
        return None

    work = first(_WORK_KEYS)
    try:
        work = str(uuid.UUID(work)) if work else None
    except ValueError:
        work = None
    return work, normalize_iswc(first(_ISWC_KEYS))


# Tags people give versions on Last.fm (folded with spaces removed) → version types.
PROVIDER_TAGS = {"nightcore": "nightcore", "daycore": "daycore", "spedup": "sped_up", "slowed": "slowed",
                 "slowedandreverb": "slowed_reverb", "slowedreverb": "slowed_reverb", "cover": "cover",
                 "covers": "cover", "coversong": "cover", "remix": "remix", "remixes": "remix", "mashup": "mashup",
                 "live": "live", "acoustic": "acoustic", "acousticcover": "acoustic", "instrumental": "instrumental",
                 "karaoke": "karaoke", "pianocover": "piano", "pianoversion": "piano", "orchestral": "orchestral",
                 "musicbox": "music_box", "chiptune": "chiptune", "8bit": "chiptune", "demo": "demo",
                 "unreleased": "unreleased", "leaked": "unreleased"}  # fmt: skip


def from_provider_tags(tags: Collection[str], provider: str = "Last.fm") -> list[Detection]:
    """Weak evidence from community tags of the recording itself (never artist tags): suggestions at most."""
    found: dict[str, Detection] = {}
    for tag in tags:
        key = re.sub(r"[^a-z0-9]", "", fold(str(tag)).replace("&", "and").replace("+", "and"))
        slug = PROVIDER_TAGS.get(key)
        if slug and slug not in found:
            found[slug] = Detection(slug, PROVIDER, f"{provider} tag: {str(tag)[:100]}", "provider")
    return list(found.values())
