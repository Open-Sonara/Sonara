"""Which preset or collection shows now (``POST /visualizer/pick``): asked once when a song starts, never in the way of
playing. What the person chose by hand is the player's business (``keep_choice``): it doesn't ask then.

The first of these that can be shown here:

1. their first rule that fits (``rules``), unless they switched rules off;
2. the look a Blend shares when the song is played from it (``blend_theme``), unless they turned that off;
3. their collection that belongs to this device, this kind of device or this theme;
4. the collection they rotate through;
5. the preset of this device, else the one they start with, else the theme's;
6. what they used last, else what Sonara starts with.

Colors come from the first of these that says where they come from, else from the theme.

A choice nobody made by hand never shows a preset with strong flashing unless the person allowed that on this device, nor one
of a category they switched off. What is passed over for that, or because it's gone, is named in ``skipped``.

Only what the enabled rules ask about is looked up, all of it from what the server knows already (nothing is analyzed here).
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import Text, and_, cast, exists, literal, select, union_all
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    AudioFeatures,
    Blend,
    BlendMember,
    Device,
    Genre,
    RecordingVersionAssignment,
    Track,
    TrackArtist,
    TrackGenre,
    User,
    VisualizerMark,
    VisualizerRule,
)
from sonara.services import statistics
from sonara.services.metadata import eras
from sonara.services.visualizer import (
    blend_theme,
    catalog,
    collections,
    devices,
    preferences,
    presets,
    rules,
    theming,
)

__all__ = ["Moment", "Pick", "Skip", "Tried", "gather", "pick", "try_out"]

_SONG = {"album", "year", "decade", "bpm", "energy", "has_synced_lyrics"}  # one row says all of it
_DAYS = tuple(rules.WEEKDAYS)
_RECENT = 5  # of the presets used last that are looked at


@dataclass(frozen=True, slots=True)
class Moment:
    """What the player says about now. ``context``: where the song is played from, as the player keeps it (type, id).
    ``theme``: the look this device shows, when it isn't the person's. ``at`` and ``weekday``: another time than now."""

    track_id: uuid.UUID | None = None
    context: tuple[str, str] | None = None
    device_id: uuid.UUID | None = None
    device_type: str | None = None
    theme: str | None = None
    screen: Collection[str] = ()
    timezone: str | None = None
    at: str | None = None
    weekday: str | None = None


@dataclass(frozen=True, slots=True)
class Skip:
    """Something that would have been shown. ``by``: which step chose it. ``reason``: ``missing``, ``category``, ``strong``,
    or ``empty`` (nothing of a collection can be shown here)."""

    by: str
    reason: str
    name: str | None = None
    ref: str | None = None
    rule_id: uuid.UUID | None = None


@dataclass(slots=True)
class Pick:
    """``by``: ``rule``, ``blend``, ``placed``, ``rotation``, ``device``, ``start``, ``theme``, ``last`` or ``default``: where
    the preset or collection comes from. ``rule`` is set whenever one fits, also when it only changes colors or strength.
    ``palette_from``: ``rule``, ``blend`` or ``theme``."""

    by: str = "default"
    reason: str = ""
    preset: presets.Brief | None = None
    collection: collections.Seen | None = None
    rule: VisualizerRule | None = None
    palette: dict[str, Any] | None = None
    palette_from: str | None = None
    intensity: float | None = None
    brightness: float | None = None
    mode: str | None = None
    transition: str | None = None
    skipped: list[Skip] = field(default_factory=list)


# --- what is known of now -------------------------------------------------------------------------------------------------------


def _ident(value: str) -> str | None:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        return None


def _genres(track_id: uuid.UUID) -> Any:
    """The song's genres (those a person chose, else all found) with everything above them."""
    from sonara.services.metadata.genres import USER_SOURCE

    here = TrackGenre.track_id == track_id
    by_hand = exists(
        select(TrackGenre.genre_id).where(here, TrackGenre.source == USER_SOURCE).correlate(None)
    )
    tree = (
        select(TrackGenre.genre_id.label("id"))
        .where(here, (TrackGenre.source == USER_SOURCE) | ~by_hand)
        .cte("visualizer_genres", recursive=True)
    )
    above = select(Genre.parent_id).join(tree, Genre.id == tree.c.id).where(Genre.parent_id.is_not(None))
    tree = tree.union(above)
    return select(literal("genre"), cast(tree.c.id, Text))


def _song(db: Session, user: User, track_id: uuid.UUID, facts: rules.Facts, asked: Collection[str]) -> None:
    from sonara.services.videos import service as videos

    row = db.execute(
        select(Track.album_id, Track.lyrics_status, eras.era_year().label("year"), AudioFeatures.bpm, AudioFeatures.energy)
        .outerjoin(Album, Album.id == Track.album_id)
        .outerjoin(AudioFeatures, and_(
            AudioFeatures.audio_file_id == Track.primary_audio_file_id, AudioFeatures.status == "ok"))
        .where(Track.id == track_id, Track.deleted_at.is_(None))
    ).one_or_none()  # fmt: skip
    if row is None:  # gone, or hidden from this person: as if nothing played
        return
    facts.song = True
    facts.has["track"] = {str(track_id)}
    if row.album_id is not None:
        facts.has["album"] = {str(row.album_id)}
    facts.flags["has_synced_lyrics"] = row.lyrics_status == "synced"
    for name in ("bpm", "energy", "year"):
        if getattr(row, name) is not None:
            facts.numbers[name] = float(getattr(row, name))
    facts.has["decade"] = {
        "unknown" if row.year is None else "before-1950" if row.year < 1950 else f"{row.year // 10}0s"
    }
    parts: list[Any] = []
    if "artist" in asked:
        parts.append(
            select(literal("artist"), cast(TrackArtist.artist_id, Text)).where(
                TrackArtist.track_id == track_id
            )
        )
    if "version" in asked:
        made = RecordingVersionAssignment
        parts.append(select(literal("version"), cast(made.version_slug, Text)).where(
            made.track_id == track_id, made.status != "rejected"))  # fmt: skip
    if "genre" in asked:
        parts.append(_genres(track_id))
    if parts:
        together: Any = union_all(*parts) if len(parts) > 1 else parts[0]
        for kind, value in db.execute(together):
            facts.has.setdefault(str(kind), set()).add(str(value))
    if "mood" in asked:
        from sonara.services.metadata import categories

        facts.has["mood"] = {str(m) for m in categories.effective_moods(db, [track_id]).get(track_id, ())}
    if "collection" in asked:
        from sonara.services.collections import flow as music

        facts.has["collection"] = set(music.collections_of_track(db, track_id, user))
    if "has_video" in asked:
        facts.flags["has_video"] = videos.settings(db).enabled and videos.has_video(db, track_id)


def _played_from(
    db: Session, user: User, context: tuple[str, str], asked: Mapping[str, set[str]]
) -> dict[str, set[str]]:
    """What the song is played from, as far as a rule asks for it and the person can see it."""
    kind, value = context
    found: dict[str, set[str]] = {}
    if kind == "timemachine":
        kind, _, value = value.partition(":")
        kind = "era" if kind in ("era", "chapter") else ""
    ident = _ident(value)
    if ident is None:
        return found
    if kind in ("playlist", "collection", "blend", "era") and ident in asked.get(kind, ()):
        named = rules.names_of(db, user, [rules.Condition(kind, "is", [ident])])
        if (kind, ident) in named:
            found[kind] = {ident}
    if kind == "playlist" and asked.get("blend"):  # the playlist a Blend is kept in for them
        stmt = select(BlendMember.blend_id).join(Blend, Blend.id == BlendMember.blend_id)
        found["blend"] = {str(b) for b in db.scalars(
            stmt.where(BlendMember.playlist_id == uuid.UUID(ident), BlendMember.user_id == user.id))}  # fmt: skip
    return found


def gather(db: Session, user: User, moment: Moment, asked: Mapping[str, set[str]]) -> rules.Facts:
    """What is known of this moment, of the fields in ``asked`` (field → the values rules name)."""
    facts = rules.Facts()
    if moment.track_id is not None and any(rules.FIELDS[name].song for name in asked):
        _song(db, user, moment.track_id, facts, asked)
    if moment.context is not None:
        for name, values in _played_from(db, user, moment.context, asked).items():
            facts.has[name] = facts.has.get(name, set()) | values
    if "time" in asked or "weekday" in asked:
        now: datetime = utcnow().astimezone(statistics.zone_for(db, user, moment.timezone))
        clock = moment.at or now.strftime("%H:%M")
        facts.minute = int(clock[:2]) * 60 + int(clock[3:])
        facts.has["weekday"] = {moment.weekday or _DAYS[now.weekday()]}
    if moment.device_id is not None:
        facts.has["device"] = {str(moment.device_id)}
    if moment.device_type is not None:
        facts.has["device_type"] = {moment.device_type}
    facts.has["theme"] = {moment.theme or rules.DEFAULT_THEME}
    facts.has["screen"] = set(moment.screen)
    return facts


def _here(db: Session, user: User, moment: Moment) -> Moment:
    """The moment with what the server knows better: which kind the device is, and which theme the person uses."""
    device = db.get(Device, moment.device_id) if moment.device_id is not None else None
    if device is not None and device.user_id != user.id:
        device = None
    return Moment(
        moment.track_id, moment.context, device.id if device is not None else None,
        device.device_type if device is not None else moment.device_type, moment.theme or theming.chosen(user),
        moment.screen, moment.timezone, moment.at, moment.weekday,
    )  # fmt: skip


def _asked(found: Sequence[rules.Read]) -> dict[str, set[str]]:
    asked: dict[str, set[str]] = defaultdict(set)
    for r in found:
        for c in r.conditions.conditions() if r.conditions is not None else ():
            asked[c.field] |= (
                set(c.value) if isinstance(c.value, list) and rules.FIELDS[c.field].of else set()
            )
    return asked


# --- choosing ---------------------------------------------------------------------------------------------------------------------


class _Chooser:
    """What can be shown to this person on this device."""

    def __init__(self, db: Session, user: User, device_id: uuid.UUID | None) -> None:
        self.db, self.user = db, user
        self.mine = preferences.get(db, user)
        self.strong = devices.strong_allowed(db, user, device_id)

    def preset(self, ref: str) -> tuple[presets.Brief | None, Skip | None]:
        found = collections.look_up(self.db, self.user, [ref]).get(ref)
        why = collections.why_not(found, self.mine.disabled_categories, self.strong, rotation=False)
        if found is None or why is not None:
            return None, Skip("", why or "missing", found.name if found is not None else None, ref)
        return presets.brief(self.db, self.user, [ref])[ref], None

    def collection(self, collection_id: uuid.UUID) -> tuple[collections.Seen | None, Skip | None]:
        seen = collections.find(self.db, self.user, collection_id)
        if seen is None:
            return None, Skip("", "missing")
        playable, _ = collections.resolved(self.db, self.user, seen.config, strong=self.strong)
        return (seen, None) if playable else (None, Skip("", "empty", seen.row.name))

    def of(self, action: rules.Action) -> tuple[presets.Brief | None, collections.Seen | None, Skip | None]:
        if action.preset is not None:
            preset, skip = self.preset(action.preset)
            return preset, None, skip
        if action.collection is not None:
            seen, skip = self.collection(action.collection)
            return None, seen, skip
        return None, None, None


def pick(db: Session, user: User, moment: Moment) -> Pick:
    """What shows now, and why."""
    here = _here(db, user, moment)
    chooser, mine, chosen = _Chooser(db, user, here.device_id), preferences.get(db, user), Pick()
    if mine.rules_enabled:
        _by_rule(db, user, here, chooser, chosen)
    if chosen.preset is None and chosen.collection is None:
        _by_blend(db, user, here, chooser, chosen)
    look = theming.of(db, user, here.theme)
    if chosen.preset is None and chosen.collection is None:
        _by_setting(db, user, here, chooser, chosen, look)
    if chosen.palette is not None and mine.palette.locked:
        chosen.palette = chosen.palette_from = None
    elif (
        chosen.palette is None
        and look.palette
        and mine.palette.source == "preset"
        and not mine.palette.locked
    ):
        chosen.palette, chosen.palette_from = {"source": look.palette, "colors": []}, "theme"
    if chosen.intensity is not None:
        chosen.intensity = min(chosen.intensity, mine.safety.intensity)
    if chosen.brightness is not None:
        chosen.brightness = min(chosen.brightness, mine.safety.brightness)
    chosen.transition = look.transition
    return chosen


def _by_rule(db: Session, user: User, here: Moment, chooser: _Chooser, chosen: Pick) -> None:
    found = [
        r for r in rules.listing(db, user, enabled=True) if r.conditions is not None and r.action is not None
    ]
    if not found:
        return
    facts = gather(db, user, here, _asked(found))
    for r in found:
        assert r.conditions is not None
        assert r.action is not None
        fits, traces = rules.trace(r.conditions, facts)
        if not fits:
            continue
        preset, collection, skip = chooser.of(r.action)
        if skip is not None:
            chosen.skipped.append(Skip("rule", skip.reason, skip.name, skip.ref, r.row.id))
            continue
        action, names = r.action, rules.names_of(db, user, r.conditions.conditions())
        chosen.rule, chosen.preset, chosen.collection = r.row, preset, collection
        which = "Your rule" if rules.unnamed(r.row, r.conditions, names) else f"Rule '{r.row.name}'"
        chosen.by, chosen.reason = "rule", f"{which} matched: {rules.because(traces, names)}"
        chosen.intensity, chosen.brightness, chosen.mode = action.intensity, action.brightness, action.mode
        if action.palette is not None:
            chosen.palette, chosen.palette_from = (
                {"source": action.palette, "colors": list(action.colors)},
                "rule",
            )
        return


def _by_blend(db: Session, user: User, here: Moment, chooser: _Chooser, chosen: Pick) -> None:
    """What the Blend the song is played from shares. A rule that fit and only said colors or strength keeps its colors and
    its reason."""
    using = blend_theme.for_moment(db, user, here.context)
    if using is None:
        return
    action, blend = using.action, using.blend
    preset, collection, skip = chooser.of(action)
    if skip is not None:
        chosen.skipped.append(Skip("blend", skip.reason, skip.name, skip.ref))
    who = using.set_by
    if who is None:
        chose = ""
    elif who["you"]:
        chose = ", chosen by you"
    else:  # somebody who isn't named has no id here: "a participant", "a former participant"
        chose = f", chosen by {who['name'] if who['member_id'] else who['name'].lower()}"
    if preset is not None or collection is not None:
        chosen.by, chosen.preset, chosen.collection = "blend", preset, collection
        chosen.reason = chosen.reason or f"The Blend '{blend.name}' shares it{chose}"
    if action.palette is not None and chosen.palette is None:
        chosen.palette = {"source": action.palette, "colors": list(action.colors)}
        chosen.palette_from = "blend"


def _by_setting(
    db: Session, user: User, here: Moment, chooser: _Chooser, chosen: Pick, look: theming.Look
) -> None:
    def rotates(collection_id: uuid.UUID, by: str, reason: str) -> bool:
        seen, skip = chooser.collection(collection_id)
        if skip is not None:
            chosen.skipped.append(Skip(by, skip.reason, skip.name))
            return False
        assert seen is not None
        chosen.by, chosen.collection = by, seen
        chosen.reason = chosen.reason or reason.format(seen.row.name)
        return True

    def shows(ref: str | None, by: str, reason: str) -> bool:
        if ref is None:
            return False
        preset, skip = chooser.preset(ref)
        if skip is not None:
            chosen.skipped.append(Skip(by, skip.reason, skip.name, ref))
            return False
        chosen.by, chosen.preset, chosen.reason = by, preset, chosen.reason or reason
        return True

    theme = here.theme or rules.DEFAULT_THEME
    placed = list(collections.placed(db, user))
    places: tuple[tuple[Callable[[collections.CollectionConfig], bool], str], ...] = (
        (lambda c: here.device_id in c.devices, "Your collection '{}' plays on this device"),
        (lambda c: here.device_type in c.device_types, "Your collection '{}' plays on devices like this one"),
        (lambda c: theme in c.themes, "Your collection '{}' plays with this theme"),
    )
    for fits, reason in places:
        for collection_id, _, config in placed:
            if fits(config) and rotates(collection_id, "placed", reason):
                return
    if chooser.mine.rotation_collection is not None and rotates(
        chooser.mine.rotation_collection, "rotation", "You rotate through '{}'"
    ):
        return
    device = (
        devices.get(db, user, here.device_id).settings.default_preset if here.device_id is not None else None
    )
    if (
        shows(device, "device", "The preset of this device")
        or shows(chooser.mine.start_preset, "start", "The preset you start with")
        or shows(look.preset, "theme", "Comes with the theme you use")
    ):
        return
    model = VisualizerMark
    stmt = select(model.preset_ref).where(model.user_id == user.id, model.last_used_at.is_not(None))
    recent = list(db.scalars(stmt.order_by(model.last_used_at.desc(), model.preset_ref).limit(_RECENT)))
    known = collections.look_up(db, user, recent)
    for ref in recent:  # what can't be shown of these isn't worth a word: nobody asked for it
        found = known.get(ref)
        if collections.why_not(found, chooser.mine.disabled_categories, chooser.strong) is None and shows(
            ref, "last", "What you used last"
        ):
            return
    first = catalog.default_ref()
    chosen.by, chosen.preset = "default", presets.brief(db, user, [first])[first]
    chosen.reason = chosen.reason or "What Sonara starts with"


# --- trying rules out ---------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Tried:
    """One rule against a moment. ``conditions``: (the condition as a sentence, whether it fits, what is known about that
    here or None), in the order they are written. ``skipped``: it fits, but what it shows can't be shown. ``wins``: it's the
    one that decides."""

    rule: rules.Read
    fits: bool
    conditions: list[tuple[str, bool, str | None]]
    skipped: str | None
    wins: bool


def _known(c: rules.Condition, facts: rules.Facts, names: rules.Names) -> str | None:
    known = rules.FIELDS[c.field]
    if known.song and not facts.song:
        return None
    if known.kind == "number":
        value = facts.numbers.get(c.field)
        return f"{value:g}{f' {known.unit}' if known.unit else ''}" if value is not None else None
    if known.kind == "yes_no":
        there = facts.flags.get(c.field)
        return None if there is None else "yes" if there else "no"
    if known.kind == "time":
        return f"{facts.minute // 60:02}:{facts.minute % 60:02}" if facts.minute is not None else None
    there_ = sorted(facts.has.get(c.field, ()))
    if not there_:
        return None
    return rules.listed(rules.Condition(c.field, "is", there_), names)


def try_out(db: Session, user: User, moment: Moment, draft: rules.Read | None = None) -> list[Tried]:
    """How the person's rules come out for a moment, all of them, also those that are off (they never win). ``draft``: only
    this one, which isn't kept."""
    here = _here(db, user, moment)
    chooser = _Chooser(db, user, here.device_id)
    found = [draft] if draft is not None else rules.listing(db, user)
    readable = [r for r in found if r.conditions is not None and r.action is not None]
    facts = gather(db, user, here, _asked(readable))
    wanted = [c for r in readable if r.conditions is not None for c in r.conditions.conditions()]
    there = [
        rules.Condition(c.field, "is", sorted(facts.has[c.field])) for c in wanted if facts.has.get(c.field)
    ]
    names = rules.names_of(db, user, [*wanted, *there])
    tried, won = [], False
    for r in found:
        if r.conditions is None or r.action is None:
            tried.append(Tried(r, False, [], "unreadable", False))
            continue
        fits, traces = rules.trace(r.conditions, facts)
        skip = chooser.of(r.action)[2] if fits else None
        wins = fits and skip is None and not won and (draft is not None or r.row.enabled)
        won = won or wins
        said = [(rules.words(t.condition, names), t.fits, _known(t.condition, facts, names)) for t in traces]
        tried.append(Tried(r, fits, said, skip.reason if skip is not None else None, wins))
    return tried
