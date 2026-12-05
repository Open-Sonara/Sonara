"""B1 (identity): catalog knowledge stored in the database (§51.4, §51.7, §51.8). Release groups, editions and their
tracklists come from catalog providers (``providers/catalog``: capabilities ``artist_discography``,
``release_groups``, ``release_tracklists``, ``upcoming_releases``) and link to owned albums; pages read only stored
rows, never call a provider while serving a request. Provider failures never delete or downgrade what was verified
(an edition keeps ``catalog_state`` and its tracklist; the reference records the error).

Grouping: MusicBrainz has real release groups. Services without them (Deezer, modules) list every edition as an
album; those are grouped with the artist's group of the same base title (edition words such as "Deluxe Edition"
removed, other decorations such as "Live" kept) and, when that isn't enough, by barcode. An edition met through two
providers (a MusicBrainz release and a Deezer album with the same barcode) is one row with both references.

An owned album *is* at most one edition (``release_editions.album_id``). :func:`link_album` finds it (by MusicBrainz
release id) or creates a ``provisional`` edition from the album's own tags (``total_tracks``): an honest expectation
until a provider's tracklist replaces it, never presented as a verified tracklist.

Phase 37 (Sonara Watch, release intelligence): every store keeps each provider's own date in the group's provenance
(``provenance[provider].date``) and shows the preferred one at its own precision (a person's override, then
MusicBrainz, then Deezer, then the others; never a day nobody gave); writes ``release_date_history`` before any date is overwritten (both sides of a conflict stay
visible) and ``catalog_change_events`` for what changed (new editions and tracks, dates, statuses, artwork, labels,
credits, removed positions, listings that went away; owned music is never touched); stores labels, catalog numbers,
release events (``release_availability``) and ``available_since`` (the earliest release of the same recording, so a
pre-released single counts before album day); and hands each group to ``watch/lifecycle.after_store`` for its
precision, confidence and lifecycle. A provider album whose title matched nothing joins the group of an edition with
nearly the same recordings (ISRCs) and the same type; different selections and mixes stay apart.
"""

from __future__ import annotations

import hashlib
import re
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Artist,
    Collection,
    ExternalCatalogReference,
    FollowedArtist,
    ReleaseEdition,
    ReleaseEditionStats,
    ReleaseEditionTrack,
    ReleaseGroup,
    Track,
    TrackArtist,
    User,
)
from sonara.models.collections import EDITION_STATUSES, RELEASE_PRIMARY_TYPES
from sonara.providers.catalog.base import (
    Capability,
    ExternalCollection,
    NotFoundError,
    ProviderError,
    Unsupported,
)
from sonara.services.collections import keys
from sonara.services.library.text import fold, search_key
from sonara.services.versions import detect

CATEGORIES = ("studio", "single", "ep", "live", "compilation", "soundtrack", "collaboration", "appearance",
              "re_recording", "remix", "other")  # fmt: skip
EDITION_KINDS = ("deluxe", "expanded", "anniversary", "remastered", "regional", "explicit", "clean", "digital",
                 "physical", "bonus", "standard", "original")  # fmt: skip
_EDITION_WORDS: tuple[tuple[str, re.Pattern[str]], ...] = tuple((kind, re.compile(pattern, re.I)) for kind, pattern in (
    ("deluxe", r"\bdeluxe\b"), ("expanded", r"\bexpanded\b|\bextended edition\b"),
    ("anniversary", r"\banniversary\b"), ("remastered", r"\bremaster(?:ed)?\b"),
    ("regional", r"\b(?:japan(?:ese)?|uk|us|eu|european|international|korean|chinese)\s+(?:edition|version|release)\b"),
    ("explicit", r"\bexplicit\b"), ("clean", r"\bclean\b|\bedited version\b"), ("digital", r"\bdigital\b"),
    ("physical", r"\b(?:cd|vinyl|lp|cassette)\b"), ("bonus", r"\bbonus\b"), ("standard", r"\bstandard\b"),
    ("original", r"\boriginal\s+(?:edition|version|release)\b"),
    ("edition", r"\b(?:edition|version|reissue|expanded)\b"),
))  # fmt: skip
# owned album types -> (primary type, secondary types) of the catalog vocabulary
_ALBUM_TYPES = {"album": ("album", ()), "single": ("single", ()), "ep": ("ep", ()), "compilation": ("album", ("compilation",)),
                "live": ("album", ("live",)), "soundtrack": ("album", ("soundtrack",)), "remix": ("album", ("remix",)),
                "other": ("other", ())}  # fmt: skip
PREFERRED_PROVIDERS = ("musicbrainz", "deezer")
_SPLIT_COST = {"musicbrainz": 1, "deezer": 2}  # requests per tracklist
# Phase 37: a service without release groups lists a group's editions one album at a time; albums it lists within
# this long of its first listing of the group are that first listing (the baseline), never "new editions"
FIRST_LISTING = timedelta(hours=1)


# --- helpers -----------------------------------------------------------------------------------------------------


def _year(value: str | None) -> int | None:
    return int(value[:4]) if value and value[:4].isdigit() else None


def edition_words(title: str | None, label: str | None = None) -> tuple[str | None, list[str]]:
    """The edition label written in a title ("Album (Deluxe Edition)" -> "Deluxe Edition") and the edition kinds of
    the label or title."""
    found_label = (label or "").strip() or None
    if not found_label and title:
        parts, _ = detect.decorations(title)
        for part in parts:
            if any(rule.search(part) for _, rule in _EDITION_WORDS):
                found_label = part.strip()[:200]
                break
    text = " ".join(filter(None, [found_label, title]))
    kinds = [kind for kind, rule in _EDITION_WORDS if kind in EDITION_KINDS and rule.search(text)]
    return found_label, kinds


def group_key(title: str | None) -> str:
    """A release group's title key: the folded title without edition decorations ("Album (Deluxe Edition)" ->
    "album"); other decorations stay ("Album (Live)" -> "album live")."""
    if not title:
        return ""
    parts, base = detect.decorations(title)
    kept = [p for p in parts if not any(rule.search(p) for _, rule in _EDITION_WORDS)]
    return search_key(" ".join([base or title, *kept]))[:500]


def _primary(value: str | None) -> str | None:
    return value if value in RELEASE_PRIMARY_TYPES else ("other" if value else None)


def _secondary(values: list[str] | None) -> list[str]:
    out = []
    for value in values or []:
        word = re.sub(r"[^a-z0-9]+", "_", str(value).lower()).strip("_")[:24]
        if word and word not in out:
            out.append(word)
    return out[:10]


def _reference(db: Session, provider: str, kind: str, external_id: str) -> ExternalCatalogReference | None:
    return db.get(ExternalCatalogReference, (provider, kind, str(external_id)[:200]))


def _record_reference(db: Session, provider: str, kind: str, external_id: str, *, name: str | None = None,
                      url: str | None = None, release_group_id: uuid.UUID | None = None,
                      edition_id: uuid.UUID | None = None, artist_id: uuid.UUID | None = None) -> ExternalCatalogReference:  # fmt: skip
    ref = _reference(db, provider, kind, external_id)
    now = utcnow()
    if ref is None:
        ref = ExternalCatalogReference(provider=provider[:24], kind=kind, external_id=str(external_id)[:200])
        db.add(ref)
    ref.name = (name or ref.name or None) and (name or ref.name or "")[:500]
    ref.url = url or ref.url
    if release_group_id is not None:
        ref.release_group_id = release_group_id
    if edition_id is not None:
        ref.edition_id = edition_id
    if artist_id is not None:
        ref.artist_id = artist_id
    ref.state, ref.fetched_at, ref.last_attempt_at, ref.failures, ref.last_error = "ok", now, now, 0, None
    return ref


def mb_uuid(value: object) -> uuid.UUID | None:
    text = keys.norm_uuid(value)
    return uuid.UUID(text) if text else None


def _artist_for(db: Session, name: str | None, artist_id: uuid.UUID | None) -> uuid.UUID | None:
    if artist_id is not None or not name:
        return artist_id
    return db.scalar(select(Artist.id).where(Artist.name_normalized == fold(name)).limit(1))


# --- storing provider answers ------------------------------------------------------------------------------------


def _find_group(
    db: Session, provider: str, found: ExternalCollection, artist_id: uuid.UUID | None
) -> ReleaseGroup | None:
    if found.kind == "release_group":
        ref = _reference(db, provider, "release_group", found.id)
        if ref is not None and ref.release_group_id is not None:
            group = db.get(ReleaseGroup, ref.release_group_id)
            if group is not None:
                return group
        if provider == "musicbrainz" and (mbid := mb_uuid(found.id)):
            group = db.scalar(select(ReleaseGroup).where(ReleaseGroup.musicbrainz_release_group_id == mbid))
            if group is not None:
                return group
    if found.kind == "album" and found.release_group_id:
        ref = _reference(db, provider, "release_group", found.release_group_id)
        if ref is not None and ref.release_group_id is not None:
            return db.get(ReleaseGroup, ref.release_group_id)
        if provider == "musicbrainz" and (mbid := mb_uuid(found.release_group_id)):
            group = db.scalar(select(ReleaseGroup).where(ReleaseGroup.musicbrainz_release_group_id == mbid))
            if group is not None:
                return group
    return _heuristic_group(db, found, artist_id)


def _heuristic_group(
    db: Session, found: ExternalCollection, artist_id: uuid.UUID | None
) -> ReleaseGroup | None:
    """The artist's group with the same base title (services without release groups)."""
    key = group_key(found.name)
    if not key:
        return None
    stmt = select(ReleaseGroup).where(ReleaseGroup.title_key == key)
    if artist_id is not None:
        stmt = stmt.where(ReleaseGroup.artist_id == artist_id)
    elif found.owner:
        stmt = stmt.where(func.lower(ReleaseGroup.artist_name) == found.owner.lower())
    else:
        return None
    rtype = _primary(found.release_type)
    candidates = list(db.scalars(stmt.order_by(ReleaseGroup.created_at).limit(5)))
    for group in candidates:
        if rtype is None or group.primary_type in (None, rtype):
            return group
    if found.barcode:
        edition = db.scalar(select(ReleaseEdition).where(ReleaseEdition.barcode == found.barcode,
                                                         ReleaseEdition.release_group_id.isnot(None)).limit(1))  # fmt: skip
        if edition is not None:
            return db.get(ReleaseGroup, edition.release_group_id)
    return _isrc_group(db, found, artist_id)


ISRC_OVERLAP = 0.8  # share of both tracklists' recordings two editions must have in common to be one release


def _isrc_group(db: Session, found: ExternalCollection, artist_id: uuid.UUID | None) -> ReleaseGroup | None:
    """The group of an edition with nearly the same recordings (ISRCs on both sides, :data:`ISRC_OVERLAP` of each
    tracklist), the same artist and the same types: a provider album whose title matched nothing. A different
    selection (a compilation, a live album, other mixes with their own ISRCs) stays apart. Needs a tracklist, so
    it only runs when a release is stored with its tracks."""
    codes = {c for t in found.tracks for c in (keys.norm_isrc(i) for i in [*(t.isrcs or []), t.isrc]) if c}
    if len(codes) < 3:
        return None
    shared = func.count(func.distinct(ReleaseEditionTrack.isrc))
    rows = db.execute(select(ReleaseEditionTrack.edition_id, shared)
                      .where(ReleaseEditionTrack.isrc.in_(sorted(codes)[:500]))
                      .group_by(ReleaseEditionTrack.edition_id).order_by(shared.desc()).limit(5)).all()  # fmt: skip
    size = len(found.tracks)
    for edition_id, count in rows:
        edition = db.get(ReleaseEdition, edition_id)
        if edition is None or edition.release_group_id is None or not edition.track_count:
            continue
        if count < ISRC_OVERLAP * size or count < ISRC_OVERLAP * edition.track_count:
            continue
        group = db.get(ReleaseGroup, edition.release_group_id)
        if group is None or (artist_id is not None and group.artist_id not in (None, artist_id)):
            continue
        rtype = _primary(found.release_type)
        if rtype is not None and group.primary_type not in (None, rtype):
            continue
        if set(_secondary(found.secondary_types)) != set(group.secondary_types or []):
            continue
        return group
    return None


def _period_start(value: str | None) -> str:
    """The first day a catalog date covers, for ordering (undated last)."""
    if not value:
        return "9999"
    return {4: f"{value}-01-01", 7: f"{value}-01"}.get(len(value), value)


def _compatible(a: str, b: str) -> bool:
    """Whether two catalog dates can both be true (one refines the other: 2026, 2026-05, 2026-05-22)."""
    return a.startswith(b) or b.startswith(a)


def chosen_date(values: dict[str, str]) -> str | None:
    """The date a release shows from its providers' dates: the preferred provider's (MusicBrainz, then Deezer, then
    the others by name; decisions 6), at the precision that provider gives (never a made-up day)."""
    order = {p: i for i, p in enumerate(PREFERRED_PROVIDERS)}
    ranked = sorted(values.items(), key=lambda item: (order.get(item[0], len(order)), item[0]))
    return ranked[0][1] if ranked else None


def _provider_dates(provenance: dict[str, Any]) -> dict[str, str]:
    return {p: str(e["date"]) for p, e in provenance.items()
            if p != "library" and isinstance(e, dict) and isinstance(e.get("date"), str) and e["date"]}  # fmt: skip


def _apply_group(group: ReleaseGroup, provider: str, found: ExternalCollection, artist_id: uuid.UUID | None,
                 db: Session, *, new: bool = False) -> None:  # fmt: skip
    from sonara.services.watch import changes, clock

    overrides = group.user_overrides or {}
    title = found.name.strip()[:500] or group.title
    if "title" not in overrides:
        if found.kind == "release_group" or not group.title:
            group.title = title
        group.title_key = group_key(group.title) or search_key(group.title)[:500] or "untitled"
    if artist_id is not None and group.artist_id is None:
        group.artist_id = artist_id
    if found.owner and not group.artist_name:
        group.artist_name = found.owner[:500]
    if group.artist_id is not None and group.musicbrainz_artist_id is None:
        group.musicbrainz_artist_id = db.scalar(
            select(Artist.musicbrainz_id).where(Artist.id == group.artist_id)
        )
    if "primary_type" not in overrides and (found.kind == "release_group" or group.primary_type is None):
        group.primary_type = _primary(found.release_type) or group.primary_type
    if "secondary_types" not in overrides and (found.kind == "release_group" or not group.secondary_types):
        group.secondary_types = _secondary(found.secondary_types) or group.secondary_types or []
    if found.genres and (found.kind == "release_group" or not group.genres):
        genres = [g.strip().lower()[:64] for g in found.genres if g and g.strip()]
        group.genres = list(dict.fromkeys([*genres, *(group.genres or [])]))[:10]
    if provider == "musicbrainz" and found.kind == "release_group" and (mbid := mb_uuid(found.id)):
        group.musicbrainz_release_group_id = group.musicbrainz_release_group_id or mbid
    # each provider's own date; entries stored before Phase 37 gave the date the group shows
    provenance = {p: (dict(e) if isinstance(e, dict) else e) for p, e in (group.provenance or {}).items()}
    for name, item in provenance.items():
        if name != "library" and isinstance(item, dict) and "date" not in item:
            item["date"] = group.first_release_date
    previous = dict(provenance.get(provider) or {})
    before = previous.get("date") if isinstance(previous.get("date"), str) else None
    when = found.release_date or None
    if found.kind == "album":
        # services without groups: the group's date is the earliest of its editions there (as listed now: an edition
        # whose date moved counts with its new date)
        listed = [e.release_date for e in (db.scalars(select(ReleaseEdition).where(
            ReleaseEdition.release_group_id == group.id)) if group.id is not None else [])
            if e.release_date and e.status not in ("cancelled", "withdrawn")
            and isinstance((e.provenance or {}).get(provider), dict)
            and str((e.provenance or {})[provider].get("id")) != str(found.id)]  # fmt: skip
        dated = [v for v in [when, *listed] if v]
        mine = min(dated, key=_period_start) if dated else None
        entry: dict[str, Any] = {"grouped": "title", "fetched_at": utcnow().isoformat(), "date": mine,
                                 "since": previous.get("since") or clock.now().isoformat()}  # fmt: skip
    else:
        entry = {**{k: v for k, v in previous.items() if k == "editions_listed"}, "id": found.id, "url": found.url,
                 "fetched_at": utcnow().isoformat(), "date": when}  # fmt: skip
    provenance[provider] = entry
    values = _provider_dates(provenance)
    conflict = any(not _compatible(a, b) for a in values.values() for b in values.values())
    shown = group.first_release_date
    if "first_release_date" not in overrides:
        chosen = chosen_date(values) or shown  # no provider gives a date: what was known stays
        if chosen != shown:
            if not new:
                changes.record_date(db, group.id, old=shown, new=chosen, provider=provider,
                                    confidence="conflicting" if conflict else "catalog")  # fmt: skip
            group.first_release_date, group.first_release_year = chosen, _year(chosen)
    if not new and entry.get("date") and entry["date"] != before and group.first_release_date and not (
            _compatible(str(entry["date"]), group.first_release_date)):  # fmt: skip
        # this provider gives (or moved to) a date the shown one contradicts: keep its side of the conflict visible
        changes.record_date(db, group.id, old=before, new=str(entry["date"]), provider=provider,
                            confidence="conflicting")  # fmt: skip
    group.provenance = provenance
    group.refreshed_at = utcnow()
    if provider == "musicbrainz":
        group.verified_at = utcnow()


def store_release_group(db: Session, provider: str, found: ExternalCollection, *,
                        artist_id: uuid.UUID | None = None) -> ReleaseGroup:  # fmt: skip
    """Upsert a release group (and its listed editions, without tracklists) from a provider answer; records the
    provider reference. Used by catalog refreshes (B2). A provider album (services without groups) joins the
    artist's group of the same base title, or starts one; it is stored as that group's edition."""
    from sonara.services.watch import lifecycle

    artist_id = _artist_for(db, found.owner, artist_id)
    group = _find_group(db, provider, found, artist_id)
    new = group is None
    before = None if group is None else lifecycle.GroupState.of(group)
    entry = ((group.provenance or {}).get(provider) or {}) if group is not None else {}
    # new editions are news only once a provider's list of them is known (the first listing is the baseline)
    listed = isinstance(entry, dict) and bool(entry.get("editions_listed"))
    known = group is not None and listed_before(group, provider)
    if group is None:
        title = found.name.strip()[:500] or "Untitled"
        if found.kind == "album":
            _, base = detect.decorations(title)
            label, _ = edition_words(title, found.edition_label)
            title = (base if label and base else title)[:500]
        group = ReleaseGroup(title=title, title_key=group_key(title) or search_key(title)[:500] or "untitled",
                             artist_id=artist_id)  # fmt: skip
        db.add(group)
    _apply_group(group, provider, found, artist_id, db, new=new)
    db.flush()
    if found.kind == "release_group":
        _record_reference(db, provider, "release_group", found.id, name=found.name, url=found.url,
                          release_group_id=group.id)  # fmt: skip
        for edition in found.editions:
            _upsert_edition(db, provider, edition, group, announce=listed)
        if found.editions:
            provenance = {
                p: (dict(e) if isinstance(e, dict) else e) for p, e in (group.provenance or {}).items()
            }
            provenance.setdefault(provider, {})["editions_listed"] = True
            group.provenance = provenance
    else:
        _upsert_edition(db, provider, found, group, announce=known)
    db.flush()
    lifecycle.after_store(db, group, provider=provider, before=before)
    return group


def listed_before(group: ReleaseGroup, provider: str) -> bool:
    """Whether ``provider`` listed ``group`` before its current listing: an edition it shows now that wasn't known is
    then a new edition. A service without release groups (``grouped`` by title) lists the albums of its first listing
    one by one: those within :data:`FIRST_LISTING` of the first are that listing. Entries stored before Phase 37
    count as listed."""
    from sonara.services.watch import clock

    entry = (group.provenance or {}).get(provider)
    if not isinstance(entry, dict):
        return False
    since = entry.get("since")
    if not isinstance(since, str):
        return True
    try:
        first = datetime.fromisoformat(since)
    except ValueError:
        return True
    return clock.now() - first >= FIRST_LISTING


def _find_edition(
    db: Session, provider: str, found: ExternalCollection, group: ReleaseGroup | None
) -> ReleaseEdition | None:
    ref = _reference(db, provider, "release", found.id)
    if ref is not None and ref.edition_id is not None:
        edition = db.get(ReleaseEdition, ref.edition_id)
        if edition is not None:
            return edition
    if provider == "musicbrainz" and (mbid := mb_uuid(found.id)):
        edition = db.scalar(select(ReleaseEdition).where(ReleaseEdition.musicbrainz_release_id == mbid))
        if edition is not None:
            return edition
    if found.barcode and group is not None:
        # the same edition through another provider (a MusicBrainz release and a Deezer album share a barcode)
        return db.scalar(select(ReleaseEdition).where(ReleaseEdition.barcode == found.barcode,
                                                      ReleaseEdition.release_group_id == group.id).limit(1))  # fmt: skip
    return None


def _changed(db: Session, change_type: str, subject_kind: str, key: tuple[Any, ...], *, group: ReleaseGroup | None,
             edition: ReleaseEdition | None = None, field: str | None = None, old: Any = None, new: Any = None,
             provider: str | None = None, source: tuple[str, str] | None = None, title: str | None = None,
             details: dict[str, Any] | None = None) -> uuid.UUID | None:  # fmt: skip
    """One catalog change event (deduplicated by ``key``) and, when it's new, ``watch.catalog_changed``. Provider
    strings in ``details`` (track titles, credit names, edition labels) are stored as plain text (5.14): they reach
    the Discovery Inbox and the activity log."""
    from sonara.services.watch import changes, events

    group_id = group.id if group is not None else (edition.release_group_id if edition is not None else None)
    event_id = changes.record(
        db, change_type=change_type, subject_kind=subject_kind, key=changes.dedupe_key(*key),
        title=title or (edition.title if edition is not None else group.title if group is not None else None),
        field=field, old_value=_plain(old), new_value=_plain(new), provider=provider,
        source_kind=source[0] if source else None,
        source_id=source[1] if source else None, confidence=group.date_confidence if group is not None else None,
        artist_id=group.artist_id if group is not None else None,
        musicbrainz_artist_id=group.musicbrainz_artist_id if group is not None else None,
        release_group_id=group_id, edition_id=edition.id if edition is not None else None,
        details=_plain(details) if details is not None else None,
    )  # fmt: skip
    if event_id is not None:
        events.emit_system(db, "watch.catalog_changed", {
            "change_event_id": event_id, "change_type": change_type, "subject_kind": subject_kind, "field": field,
            "release_group_id": group_id, "edition_id": edition.id if edition is not None else None,
            "artist_id": group.artist_id if group is not None else None,
            "musicbrainz_artist_id": group.musicbrainz_artist_id if group is not None else None,
            "provider": provider, "confidence": group.date_confidence if group is not None else None,
            "is_new_release": False})  # fmt: skip
    return event_id


def _plain(value: Any) -> Any:
    """Every string inside ``value`` (dicts and lists walked) as plain text of at most 300 characters."""
    from sonara.core.text import plain_text

    if isinstance(value, str):
        return plain_text(value, 300)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(v) for v in value]
    return value


def _fingerprint(value: str) -> str:
    """A short hash standing for a value change events must not carry (an artwork URL)."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def _upsert_edition(db: Session, provider: str, found: ExternalCollection, group: ReleaseGroup | None, *,
                    announce: bool = False) -> ReleaseEdition:  # fmt: skip
    """Upsert one edition from a provider answer. ``announce``: the provider listed this group's editions before,
    so an edition it didn't know is a catalog addition (a change event)."""
    from sonara.services.watch import availability, changes

    edition = _find_edition(db, provider, found, group)
    created = edition is None
    if edition is None:
        edition = ReleaseEdition(title=found.name.strip()[:500] or "Untitled", catalog_state="provisional")
        db.add(edition)
    old_date, old_status = edition.release_date, edition.status
    old_artwork, old_label = edition.artwork_url, edition.label
    overrides = edition.user_overrides or {}
    if group is not None and edition.release_group_id is None:
        edition.release_group_id = group.id
    if "title" not in overrides and found.name.strip():
        edition.title = found.name.strip()[:500]
    edition.artist_name = (found.owner or edition.artist_name or None) and (
        found.owner or edition.artist_name or ""
    )[:500]
    label, kinds = edition_words(found.name, found.edition_label)
    if "edition_label" not in overrides:
        edition.edition_label = label or edition.edition_label
    edition.edition_kinds = sorted(set(kinds) | set(edition.edition_kinds or []))[:12]
    status = found.status if found.status in EDITION_STATUSES else None
    edition.status = status or edition.status
    edition.country = (found.country or edition.country or None) and (found.country or edition.country or "")[
        :8
    ]
    if found.release_date and "release_date" not in overrides and found.release_date != edition.release_date:
        if not created and edition.release_group_id is not None:
            changes.record_date(db, edition.release_group_id, old=edition.release_date, new=found.release_date,
                                provider=provider, edition_id=edition.id)  # fmt: skip
        edition.release_date, edition.release_year = found.release_date, _year(found.release_date)
    if found.label and "label" not in overrides:
        edition.label = found.label.strip()[:300] or edition.label
    if found.catalog_number and "catalog_number" not in overrides:
        edition.catalog_number = found.catalog_number.strip()[:100] or edition.catalog_number
    edition.barcode = (found.barcode or edition.barcode or None) and (found.barcode or edition.barcode or "")[
        :32
    ]
    edition.disc_count = found.disc_count or edition.disc_count
    if found.total and edition.catalog_state != "complete":
        edition.track_count = min(int(found.total), 32767)
    edition.artwork_url = found.artwork_url or edition.artwork_url
    if provider == "musicbrainz" and (mbid := mb_uuid(found.id)) and edition.musicbrainz_release_id is None:
        clash = db.scalar(select(ReleaseEdition.id).where(ReleaseEdition.musicbrainz_release_id == mbid))
        if clash is None:
            edition.musicbrainz_release_id = mbid
    provenance = dict(edition.provenance or {})
    entry = dict(provenance.get(provider) or {})
    entry.update({"id": found.id, "url": found.url, "listed_at": utcnow().isoformat()})
    provenance[provider] = entry
    edition.provenance = provenance
    db.flush()
    _record_reference(db, provider, "release", found.id, name=found.name, url=found.url, edition_id=edition.id,
                      release_group_id=edition.release_group_id)  # fmt: skip
    # where and since when it's out: its release events (MusicBrainz lists them on every release)
    if provider == "musicbrainz" or found.release_events:
        availability.store_release_events(db, edition, [availability.ReleaseEvent(r, d) for r, d in found.release_events],
                                          provider=provider)  # fmt: skip
    since = _earliest([edition.release_date, *(d for _, d in found.release_events)])
    moved = since != edition.available_since or old_status != edition.status
    edition.available_since = since
    _link_owned(db, edition)
    _edition_changes(db, provider, found, edition, group, created=created, announce=announce, old_date=old_date,
                     old_status=old_status, old_artwork=old_artwork, old_label=old_label)  # fmt: skip
    if moved and not created:
        _refresh_available_since(db, edition)
    return edition


def _earliest(values: list[str | None]) -> str | None:
    """The catalog date that passes first (a day on its day, a month or a year once it ended)."""
    from sonara.services.watch import lifecycle

    dated = [(lifecycle.passes_on(v), v) for v in values if v and lifecycle.period(v) is not None]
    return min(dated, key=lambda item: (item[0], -len(item[1])))[1] if dated else None


def _edition_changes(db: Session, provider: str, found: ExternalCollection, edition: ReleaseEdition,
                     group: ReleaseGroup | None, *, created: bool, announce: bool, old_date: str | None,
                     old_status: str | None, old_artwork: str | None, old_label: str | None) -> None:  # fmt: skip
    """The change events of one stored edition (shared facts; no URLs)."""
    from sonara.services.watch import clock, lifecycle

    source = ("release", str(found.id))
    if created:
        if announce and group is not None:
            _changed(db, "addition", "edition", ("addition", "edition", edition.id), group=group, edition=edition,
                     provider=provider, source=source,
                     details={"date": edition.release_date, "country": edition.country,
                              "edition_label": edition.edition_label, "label": edition.label})  # fmt: skip
        return
    if old_date and edition.release_date != old_date:
        upcoming = not lifecycle.date_out(old_date, clock.today_utc())
        kind = "update" if upcoming else "correction"
        _changed(db, kind, "edition", (kind, "edition", edition.id, "date", old_date, edition.release_date),
                 group=group, edition=edition, field="date", old=old_date, new=edition.release_date,
                 provider=provider, source=source)  # fmt: skip
    if old_status and edition.status != old_status:
        _changed(db, "update", "edition", ("update", "edition", edition.id, "status", edition.status), group=group,
                 edition=edition, field="status", old=old_status, new=edition.status, provider=provider,
                 source=source)  # fmt: skip
    if old_artwork and edition.artwork_url and edition.artwork_url != old_artwork:
        _changed(db, "update", "edition", ("update", "edition", edition.id, "artwork",
                                            _fingerprint(edition.artwork_url)),
                 group=group, edition=edition, field="artwork", provider=provider, source=source)  # fmt: skip
    if old_label and edition.label and edition.label != old_label:
        _changed(db, "correction", "edition", ("correction", "edition", edition.id, "label", edition.label),
                 group=group, edition=edition, field="label", old=old_label, new=edition.label, provider=provider,
                 source=source)  # fmt: skip


def _link_owned(db: Session, edition: ReleaseEdition) -> None:
    """Link an edition to the owned album that is it (same MusicBrainz release id, else the same barcode), when the
    album isn't the catalog's edition already. A provisional edition made from the album's tags gives way."""
    if edition.album_id is not None:
        return
    album = None
    if edition.musicbrainz_release_id is not None:
        album = db.scalar(select(Album).where(Album.musicbrainz_release_id == edition.musicbrainz_release_id))
    if album is None and edition.barcode:
        albums = list(db.scalars(select(Album).where(Album.barcode == edition.barcode).limit(2)))
        album = albums[0] if len(albums) == 1 else None
    if album is None:
        return
    current = db.scalar(select(ReleaseEdition).where(ReleaseEdition.album_id == album.id))
    if current is not None and current.id != edition.id:
        if current.catalog_state != "provisional" or current.musicbrainz_release_id not in (
            None,
            edition.musicbrainz_release_id,
        ):
            return
        _merge_editions(db, edition, current)
    else:
        edition.album_id = album.id
    if edition.release_group_id is not None:
        album.release_group_id = edition.release_group_id
    db.flush()
    from sonara.services.collections import completeness

    completeness.mark_editions_dirty(db, [edition.id])


def store_release(db: Session, provider: str, found: ExternalCollection, *,
                  release_group: ReleaseGroup | None = None) -> ReleaseEdition:  # fmt: skip
    """Upsert an edition and its tracklist from a provider answer (positions keyed by disc and position; each
    position gets its ``identity_key``). A partial answer never removes verified positions."""
    from sonara.services.collections import completeness
    from sonara.services.watch import lifecycle

    group = release_group or _find_group(db, provider, found, _artist_for(db, found.owner, None))
    if group is None:
        group = store_release_group(db, provider, found)
    before = lifecycle.GroupState.of(group)
    edition = _upsert_edition(db, provider, found, group, announce=listed_before(group, provider))
    if found.tracks:
        _store_tracklist(db, provider, edition, found)
    edition.refreshed_at = utcnow()
    db.flush()
    completeness.mark_editions_dirty(db, [edition.id])
    if edition.release_group_id == group.id:
        lifecycle.after_store(db, group, provider=provider, before=before)
    return edition


def _store_tracklist(db: Session, provider: str, edition: ReleaseEdition, found: ExternalCollection) -> None:
    existing = {(r.disc_number, r.position): r for r in db.scalars(
        select(ReleaseEditionTrack).where(ReleaseEditionTrack.edition_id == edition.id))}  # fmt: skip
    had = edition.catalog_state in ("complete", "partial") and bool(existing)
    before = {slot: (r.identity_key, r.title, r.artist_name) for slot, r in existing.items()}
    seen: set[tuple[int, int]] = set()
    positioned = all(t.position for t in found.tracks)
    next_free: dict[int, int] = defaultdict(int)
    provider_ids: dict[str, str] = {}
    for item in found.tracks:
        disc = max(1, int(item.disc_number or 1))
        pos = int(item.position) if item.position else next_free[disc] + 1
        next_free[disc] = max(next_free[disc], pos)
        slot = (disc, pos)
        if slot in seen or pos < 1:
            continue
        seen.add(slot)
        isrcs = sorted({c for c in (keys.norm_isrc(i) for i in [*(item.isrcs or []), item.isrc]) if c})
        mbrec = mb_uuid(item.musicbrainz_recording_id) or (
            mb_uuid(item.id) if provider == "musicbrainz" else None
        )
        mbtrack = mb_uuid(item.musicbrainz_track_id)
        row = existing.get(slot)
        if row is None:
            row = ReleaseEditionTrack(
                edition_id=edition.id, disc_number=disc, position=pos, title="", identity_key=""
            )
            db.add(row)
        row.title = (item.title or row.title or "")[:500] or f"Track {pos}"
        row.artist_name = (", ".join(item.artists)[:500] or None) if item.artists else row.artist_name
        row.length_ms = item.duration_ms or row.length_ms
        row.number_text = (item.number_text or row.number_text or None) and (
            item.number_text or row.number_text or ""
        )[:16]
        if isrcs:
            row.isrcs, row.isrc = isrcs[:20], isrcs[0]
        row.musicbrainz_recording_id = mbrec or row.musicbrainz_recording_id
        row.musicbrainz_track_id = mbtrack or row.musicbrainz_track_id
        row.identity_key = keys.identity_key(musicbrainz_recording_id=row.musicbrainz_recording_id, isrc=row.isrc,
                                             edition_id=edition.id, disc_number=disc, position=pos)  # fmt: skip
        if provider != "musicbrainz" and item.id:
            provider_ids[f"{disc}:{pos}"] = str(item.id)[:200]
    complete = positioned and (not found.total or len(seen) >= int(found.total))
    removed: list[dict[str, Any]] = []
    if complete:
        # the whole tracklist: positions the provider no longer lists were wrong (a corrected tracklist)
        for slot, row in existing.items():
            if slot not in seen:
                removed.append({"disc": slot[0], "position": slot[1], "title": before[slot][1]})
                db.delete(row)
        edition.catalog_state = "complete"
    elif edition.catalog_state != "complete":
        edition.catalog_state = "partial"
    # bonus positions: those past the standard edition's tracklist of the same group (when one is known)
    edition.disc_count = (
        max((s[0] for s in seen), default=edition.disc_count or 1) if complete else edition.disc_count
    )
    edition.track_count = len(seen) if complete else max(edition.track_count or 0, len(seen))
    edition.verified_at = utcnow() if provider == "musicbrainz" or complete else edition.verified_at
    if provider_ids:
        provenance = dict(edition.provenance or {})
        entry = dict(provenance.get(provider) or {})
        entry["tracks"] = provider_ids
        provenance[provider] = entry
        edition.provenance = provenance
    db.flush()
    _mark_bonus(db, edition)
    _tracklist_changes(db, provider, edition, found, had=had, before=before, seen=seen, removed=removed)
    _refresh_available_since(db, edition)


def _tracklist_changes(db: Session, provider: str, edition: ReleaseEdition, found: ExternalCollection, *, had: bool,
                       before: dict[tuple[int, int], tuple[str, str, str | None]], seen: set[tuple[int, int]],
                       removed: list[dict[str, Any]]) -> None:  # fmt: skip
    """Change events of a stored tracklist: positions added to a known tracklist (an ``addition``), positions a
    complete tracklist no longer has (recorded with their titles: an ``update`` before release, a ``correction``
    after), changed credits (a ``correction``); a release's first tracklist is news only while it's upcoming or
    recent."""
    from sonara.services.watch import clock, lifecycle

    group = db.get(ReleaseGroup, edition.release_group_id) if edition.release_group_id else None
    source = ("release", str(found.id))
    rows = {(r.disc_number, r.position): r for r in db.scalars(
        select(ReleaseEditionTrack).where(ReleaseEditionTrack.edition_id == edition.id))}  # fmt: skip
    today = clock.today_utc()
    out = group is not None and lifecycle.date_out(group.first_release_date, today)
    if not had:
        if seen and group is not None and (not out or lifecycle.recent(group.first_release_date, today)):
            _changed(db, "addition", "edition", ("addition", "edition", edition.id, "tracklist"), group=group,
                     edition=edition, field="tracklist", new=len(seen), provider=provider, source=source)  # fmt: skip
        return
    added = sorted(slot for slot in seen if slot not in before)
    if added:
        fingerprint = _fingerprint("|".join(rows[s].identity_key for s in added if s in rows))
        _changed(db, "addition", "track", ("addition", "edition", edition.id, "tracks", fingerprint), group=group,
                 edition=edition, field="tracks", new=len(added), provider=provider, source=source,
                 details={"positions": [{"disc": d, "position": p, "title": rows[(d, p)].title}
                                        for d, p in added[:50] if (d, p) in rows]})  # fmt: skip
    if removed:
        kind = "correction" if out else "update"
        fingerprint = _fingerprint("|".join(f"{r['disc']}:{r['position']}:{r['title']}" for r in removed))
        _changed(db, kind, "track", (kind, "edition", edition.id, "removed", fingerprint), group=group,
                 edition=edition, field="tracks", old=len(removed), provider=provider, source=source,
                 details={"removed": removed[:50]})  # fmt: skip
    credits = [slot for slot in seen if slot in before and slot in rows and before[slot][2]
               and rows[slot].artist_name and rows[slot].artist_name != before[slot][2]]  # fmt: skip
    if credits:
        fingerprint = _fingerprint(
            "|".join(f"{d}:{p}:{rows[(d, p)].artist_name}" for d, p in sorted(credits))
        )
        _changed(db, "correction", "track", ("correction", "edition", edition.id, "credits", fingerprint),
                 group=group, edition=edition, field="credits", provider=provider, source=source,
                 details={"positions": [{"disc": d, "position": p, "old": before[(d, p)][2],
                                         "new": rows[(d, p)].artist_name} for d, p in sorted(credits)[:50]]})  # fmt: skip


def _refresh_available_since(db: Session, edition: ReleaseEdition) -> int:
    """``available_since`` of this edition's tracks and of every other position of the same recording (the same
    MusicBrainz recording or ISRC, never the same title): the earliest date an edition carrying it came out (or
    comes out), cancelled and withdrawn editions left out. A pre-released single's recording is out before its
    album (WC22); an album mix or another version has its own identifiers and stays apart. Returns rows changed."""
    own = list(db.scalars(select(ReleaseEditionTrack).where(ReleaseEditionTrack.edition_id == edition.id)))
    if not own:
        return 0
    ids = {r.identity_key for r in own if keys.kind_of(r.identity_key) != "pos"}
    codes = {c for r in own for c in [*(r.isrcs or []), r.isrc] if c}
    clauses = [ReleaseEditionTrack.edition_id == edition.id]
    if ids:
        clauses.append(ReleaseEditionTrack.identity_key.in_(sorted(ids)))
    if codes:
        clauses.append(ReleaseEditionTrack.isrc.in_(sorted(codes)))
    rows = db.execute(select(ReleaseEditionTrack, ReleaseEdition.available_since, ReleaseEdition.release_date,
                             ReleaseEdition.status)
                      .join(ReleaseEdition, ReleaseEdition.id == ReleaseEditionTrack.edition_id)
                      .where(or_(*clauses)).limit(5000)).all()  # fmt: skip
    # recordings: positions joined by a shared identifier
    parent: dict[uuid.UUID, uuid.UUID] = {}

    def find(x: uuid.UUID) -> uuid.UUID:
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    by_key: dict[str, uuid.UUID] = {}
    for row, _, _, _ in rows:
        names = [*(c for c in [*(row.isrcs or []), row.isrc] if c)]
        if keys.kind_of(row.identity_key) != "pos":
            names.append(row.identity_key)
        for name in names:
            if name in by_key:
                parent[find(row.id)] = find(by_key[name])
            else:
                by_key[name] = row.id
    earliest: dict[uuid.UUID, str | None] = {}
    for row, since, released, status in rows:
        if status in ("cancelled", "withdrawn"):
            continue
        root = find(row.id)
        earliest[root] = _earliest([earliest.get(root), since or released])
    changed = 0
    moved: set[uuid.UUID] = set()
    for row, _, _, _ in rows:
        value = earliest.get(find(row.id))
        if row.available_since != value:
            row.available_since = value
            changed += 1
            moved.add(row.edition_id)
    if changed:
        db.flush()
        from sonara.services.collections import completeness
        from sonara.services.watch import lifecycle

        completeness.mark_editions_dirty(db, list({row.edition_id for row, _, _, _ in rows}))
        # other releases of these recordings (an album whose single just came out): their lifecycle moves now
        others = set(db.scalars(select(ReleaseEdition.release_group_id).where(
            ReleaseEdition.id.in_(list(moved)), ReleaseEdition.release_group_id.isnot(None),
            ReleaseEdition.release_group_id != edition.release_group_id)))  # fmt: skip
        for group in db.scalars(select(ReleaseGroup).where(ReleaseGroup.id.in_(list(others)),
                                                           ReleaseGroup.lifecycle.in_(lifecycle.UPCOMING))):  # fmt: skip
            after, reason = lifecycle.derive(db, group)
            lifecycle.transition(db, group, after, reason=reason)
    return changed


def _mark_bonus(db: Session, edition: ReleaseEdition) -> None:
    """A position is a bonus when the group's standard edition (the official one with the fewest tracks and a full
    tracklist) doesn't have its recording."""
    if edition.release_group_id is None:
        return
    siblings = list(db.scalars(select(ReleaseEdition).where(ReleaseEdition.release_group_id == edition.release_group_id,
                                                            ReleaseEdition.catalog_state == "complete")))  # fmt: skip
    if len(siblings) < 2:
        return
    standard = min(siblings, key=lambda e: (e.status not in (None, "official"), e.track_count or 10_000,
                                            e.release_date or "9999"))  # fmt: skip
    base = {_recording_key(r) for r in db.scalars(select(ReleaseEditionTrack).where(
        ReleaseEditionTrack.edition_id == standard.id))}  # fmt: skip
    for sibling in siblings:
        for row in db.scalars(
            select(ReleaseEditionTrack).where(ReleaseEditionTrack.edition_id == sibling.id)
        ):
            row.is_bonus = sibling.id != standard.id and _recording_key(row) not in base


def _recording_key(row: ReleaseEditionTrack) -> str:
    """What makes two positions the same recording across editions: an identifier, else the folded title with its
    version words ("Song (Live)" is another recording than "Song")."""
    if keys.kind_of(row.identity_key) != "pos":
        return row.identity_key
    versions = sorted(d.slug for d in detect.parse(row.title).versions)
    return f"title:{detect.title_key(row.title)}:{'+'.join(versions)}"


@dataclass(slots=True)
class _Budget:
    run_left: int
    day_left: int

    def take(self, n: int = 1) -> bool:
        if n > self.run_left or n > self.day_left:
            return False
        self.run_left -= n
        self.day_left -= n
        return True


def budget(db: Session) -> Any:
    """The catalog request budget (B3's ``limits.catalog_budget``; until it's built, this run's share of the
    settings ``catalog_requests_per_run``)."""
    from sonara.services.collections import base, limits

    try:
        return limits.catalog_budget(db)
    except base.NotSupported:
        cfg = base.settings(db)
        return _Budget(cfg.catalog_requests_per_run, cfg.catalog_requests_per_day)


def _spend(db: Session, budget: Any, n: int, provider: str | None = None) -> bool:
    """Spend ``n`` catalog requests; inside a monitoring pass they also count against ``provider``'s daily cap and
    respect its 429 block (``limits.spend_catalog``)."""
    from sonara.services.collections import base, limits

    try:
        return bool(limits.spend_catalog(db, budget, n, provider=provider))
    except base.NotSupported:
        return bool(budget.take(n))


def _provider(provider_id: str) -> Any:
    from sonara.providers.catalog import registry

    try:
        return registry.get(provider_id)
    except Exception:
        return None


def fetch_release(db: Session, edition: ReleaseEdition, *, budget: Any) -> bool:
    """Fetch an edition's tracklist from the best provider within ``budget`` (catalog requests, see
    ``limits.CatalogBudget``); returns whether it was fetched. Failures are recorded on the reference and never
    change what is stored."""
    refs = list(db.scalars(select(ExternalCatalogReference).where(ExternalCatalogReference.edition_id == edition.id,
                                                                  ExternalCatalogReference.kind == "release")))  # fmt: skip
    choices: list[tuple[str, str]] = [(r.provider, r.external_id) for r in refs if r.state != "not_found"]
    if edition.musicbrainz_release_id and ("musicbrainz", str(edition.musicbrainz_release_id)) not in choices:
        choices.append(("musicbrainz", str(edition.musicbrainz_release_id)))
    order = {p: i for i, p in enumerate(PREFERRED_PROVIDERS)}
    choices.sort(key=lambda c: order.get(c[0], 10))
    for provider_id, external_id in choices:
        provider = _provider(provider_id)
        if provider is None or not provider.supports(Capability.RELEASE_TRACKLISTS):
            continue
        if not _spend(db, budget, _SPLIT_COST.get(provider_id, 1), provider_id):
            return False
        ref = _reference(db, provider_id, "release", external_id) or _record_reference(
            db, provider_id, "release", external_id, edition_id=edition.id
        )
        ref.last_attempt_at = utcnow()
        try:
            found = provider.get_release(external_id)
        except Unsupported:
            continue
        except NotFoundError:
            listed = ref.state == "ok"
            ref.state, ref.last_error = "not_found", "The service doesn't know this release."
            if listed:
                _listing_removed(db, ref)
            db.flush()
            continue
        except ProviderError as exc:
            ref.failures = min((ref.failures or 0) + 1, 32000)
            ref.last_error = str(exc)[:500]
            ref.state = "error" if ref.fetched_at is None else ref.state
            ref.next_refresh_at = utcnow() + timedelta(hours=min(2 ** min(ref.failures, 8), 168))
            if (
                edition.catalog_state == "provisional"
                and not edition.track_count
                and edition.verified_at is None
            ):
                edition.catalog_state = "error"
            db.flush()
            continue
        group = db.get(ReleaseGroup, edition.release_group_id) if edition.release_group_id else None
        stored = store_release(db, provider_id, found, release_group=group)
        if stored.id != edition.id:
            _merge_editions(db, stored, edition)
        return True
    return False


def _attempt(fn: Any, ref: ExternalCatalogReference) -> Any:
    """Call a provider; record a failure on the reference (backoff) and return None instead of raising."""
    ref.last_attempt_at = utcnow()
    try:
        return fn()
    except Unsupported:
        return None
    except NotFoundError:
        listed = ref.state == "ok"
        ref.state, ref.last_error = "not_found", "The service doesn't know it."
        if listed:
            _listing_removed(db_of(ref), ref)
        return None
    except ProviderError as exc:
        ref.failures = min((ref.failures or 0) + 1, 32000)
        ref.last_error = str(exc)[:500]
        ref.state = "error" if ref.fetched_at is None else ref.state
        ref.next_refresh_at = utcnow() + timedelta(hours=min(2 ** min(ref.failures, 8), 168))
        return None


def db_of(row: Any) -> Session:
    from sqlalchemy.orm import object_session

    session = object_session(row)
    assert session is not None
    return session


def _listing_removed(db: Session, ref: ExternalCatalogReference) -> None:
    """A provider no longer knows a release or a release group it listed: a ``removal`` change event (what was
    stored, the editions and owned music, stays)."""
    if ref.kind not in ("release", "release_group"):
        return
    edition = db.get(ReleaseEdition, ref.edition_id) if ref.kind == "release" and ref.edition_id else None
    group_id = ref.release_group_id or (edition.release_group_id if edition is not None else None)
    group = db.get(ReleaseGroup, group_id) if group_id else None
    if group is None and edition is None:
        return
    _changed(db, "removal", "edition" if ref.kind == "release" else "release_group",
             ("removal", ref.provider, ref.kind, ref.external_id), group=group, edition=edition, field="listing",
             old=ref.provider, provider=ref.provider, source=(ref.kind, ref.external_id), title=ref.name)  # fmt: skip


def artist_references(db: Session, artist: Artist | None, musicbrainz_artist_id: uuid.UUID | None = None) -> list[
        tuple[str, str]]:  # fmt: skip
    """Provider ids of an artist that can list a discography: MusicBrainz (the artist's id) first, then stored
    references and follows (``followed_artists.provider`` / ``external_id``)."""
    out: list[tuple[str, str]] = []
    mbid = musicbrainz_artist_id or (artist.musicbrainz_id if artist else None)
    if mbid:
        out.append(("musicbrainz", str(mbid)))
    if artist is not None:
        for provider, external_id in db.execute(select(ExternalCatalogReference.provider, ExternalCatalogReference.external_id)
                                                .where(ExternalCatalogReference.kind == "artist",
                                                       ExternalCatalogReference.artist_id == artist.id,
                                                       ExternalCatalogReference.state != "not_found")):  # fmt: skip
            out.append((str(provider), str(external_id)))
        for followed_provider, followed_id in db.execute(select(FollowedArtist.provider, FollowedArtist.external_id).where(
                FollowedArtist.artist_id == artist.id, FollowedArtist.provider.isnot(None),
                FollowedArtist.external_id.isnot(None)).distinct()):  # fmt: skip
            out.append((str(followed_provider), str(followed_id)))
    order = {p: i for i, p in enumerate(PREFERRED_PROVIDERS)}
    unique = list(dict.fromkeys(out))
    unique.sort(key=lambda c: order.get(c[0], 10))
    return unique


def fetch_discography(db: Session, *, artist: Artist | None, musicbrainz_artist_id: uuid.UUID | None = None,
                      budget: Any, max_pages: int = 10) -> dict[str, int]:  # fmt: skip
    """Fetch an artist's release groups from the first provider that lists discographies, within ``budget`` (one
    request per page of a hundred), and store them (:func:`store_release_group`). A failure or a budget cut keeps
    what is stored; the artist reference records it. Used by collection scans; catalog refreshes (B2) may use it as
    well. Returns ``{groups, requests, complete}``."""
    stored = requests = 0
    for provider_id, external_id in artist_references(db, artist, musicbrainz_artist_id):
        provider = _provider(provider_id)
        if provider is None or not provider.supports(Capability.ARTIST_DISCOGRAPHY):
            continue
        ref = _reference(db, provider_id, "artist", external_id)
        if ref is None:
            ref = ExternalCatalogReference(provider=provider_id, kind="artist", external_id=external_id,
                                           artist_id=artist.id if artist else None, name=artist.name if artist else None,
                                           state="pending")  # fmt: skip
            db.add(ref)
            db.flush()
        offset, complete = 0, False
        for _ in range(max_pages):
            if not _spend(db, budget, 1, provider_id):
                break
            requests += 1
            page = _attempt(
                lambda o=offset, p=provider, x=external_id: p.get_artist_discography(x, limit=100, offset=o),
                ref,
            )
            if page is None:
                break
            for found in page:
                store_release_group(db, provider_id, found, artist_id=artist.id if artist else None)
                stored += 1
            if len(page) < 100:
                complete = True
                break
            offset += 100
        if complete:
            ref.state, ref.fetched_at, ref.failures, ref.last_error = "ok", utcnow(), 0, None
            if artist is not None:
                ref.artist_id = artist.id
        db.flush()
        if complete or stored:
            return {"groups": stored, "requests": requests, "complete": int(complete)}
    return {"groups": stored, "requests": requests, "complete": 0}


def fetch_group(db: Session, group: ReleaseGroup, *, budget: Any) -> bool:
    """Fetch a release group's editions (without tracklists) within ``budget``; returns whether it was fetched."""
    refs = list(db.scalars(select(ExternalCatalogReference).where(ExternalCatalogReference.release_group_id == group.id,
                                                                  ExternalCatalogReference.kind == "release_group",
                                                                  ExternalCatalogReference.state != "not_found")))  # fmt: skip
    choices = [(r.provider, r.external_id) for r in refs]
    if (
        group.musicbrainz_release_group_id
        and ("musicbrainz", str(group.musicbrainz_release_group_id)) not in choices
    ):
        choices.append(("musicbrainz", str(group.musicbrainz_release_group_id)))
    for provider_id, external_id in choices:
        provider = _provider(provider_id)
        if provider is None or not provider.supports(Capability.RELEASE_GROUPS):
            continue
        if not _spend(db, budget, 1, provider_id):
            return False
        ref = _reference(db, provider_id, "release_group", external_id) or _record_reference(
            db, provider_id, "release_group", external_id, release_group_id=group.id
        )
        found = _attempt(lambda p=provider, x=external_id: p.get_release_group(x), ref)
        if found is None:
            db.flush()
            continue
        if len(found.editions) > 100:
            _spend(db, budget, len(found.editions) // 100, provider_id)
        store_release_group(db, provider_id, found, artist_id=group.artist_id)
        return True
    return False


def _merge_editions(db: Session, keep: ReleaseEdition, other: ReleaseEdition) -> None:
    """``other`` turned out to be the same edition as ``keep`` (a provisional edition of an owned album and the
    catalog's): references, collections and the album link move to ``keep``."""
    if other.album_id is not None and keep.album_id is None:
        album_id, other.album_id = other.album_id, None
        db.flush()
        keep.album_id = album_id
    db.execute(update(ExternalCatalogReference).where(ExternalCatalogReference.edition_id == other.id)
               .values(edition_id=keep.id))  # fmt: skip
    db.execute(update(Collection).where(Collection.edition_id == other.id).values(edition_id=keep.id))
    db.flush()
    if other.catalog_state == "provisional":
        db.delete(other)
        db.flush()


# --- owned albums ------------------------------------------------------------------------------------------------


def _album_group(db: Session, album: Album) -> ReleaseGroup | None:
    if album.release_group_id is not None:
        group = db.get(ReleaseGroup, album.release_group_id)
        if group is not None:
            return group
    if album.musicbrainz_release_group_id is None:
        return None
    group = db.scalar(
        select(ReleaseGroup).where(
            ReleaseGroup.musicbrainz_release_group_id == album.musicbrainz_release_group_id
        )
    )
    if group is None:
        primary, secondary = _ALBUM_TYPES.get(album.album_type, ("other", ()))
        _, base = detect.decorations(album.title)
        title = (base or album.title)[:500]
        group = ReleaseGroup(title=title, title_key=group_key(title) or search_key(title)[:500] or "untitled",
                             artist_id=album.album_artist_id, artist_name=album.album_artist.name if album.album_artist else None,
                             musicbrainz_release_group_id=album.musicbrainz_release_group_id, primary_type=primary,
                             secondary_types=list(secondary), first_release_year=album.original_year or album.release_year,
                             first_release_date=str(album.original_year or album.release_year) if (album.original_year or album.release_year) else None,
                             provenance={"library": {"album_id": str(album.id)}})  # fmt: skip
        db.add(group)
        db.flush()
        from sonara.services.watch import lifecycle

        lifecycle.after_store(db, group, provider=None, before=None)
    return group


def link_album(db: Session, album: Album) -> ReleaseEdition | None:
    """The edition an owned album is (``release_editions.album_id``), created from its MusicBrainz release id or its
    stored tracklist when there is none yet (``catalog_state`` ``provisional`` from ``total_tracks``); None when
    nothing is known. Never calls a provider."""
    edition = db.scalar(select(ReleaseEdition).where(ReleaseEdition.album_id == album.id))
    if edition is None and album.musicbrainz_release_id is not None:
        edition = db.scalar(
            select(ReleaseEdition).where(
                ReleaseEdition.musicbrainz_release_id == album.musicbrainz_release_id
            )
        )
        if edition is not None:
            if edition.album_id not in (None, album.id):
                edition = None
            else:
                edition.album_id = album.id
                db.flush()
    if edition is None:
        if album.musicbrainz_release_id is None and not album.total_tracks:
            return None
        group = _album_group(db, album)
        label, kinds = edition_words(album.title, album.edition_label)
        mbid = album.musicbrainz_release_id
        if mbid is not None and db.scalar(
            select(ReleaseEdition.id).where(ReleaseEdition.musicbrainz_release_id == mbid)
        ):
            mbid = None
        year = album.release_year or album.original_year
        edition = ReleaseEdition(
            release_group_id=group.id if group else None, album_id=album.id, title=album.title[:500],
            artist_name=album.album_artist.name[:500] if album.album_artist else None, edition_label=label,
            edition_kinds=kinds, status=album.release_status if album.release_status in EDITION_STATUSES else None,
            country=album.release_country, release_date=album.release_date.isoformat() if album.release_date else (str(year) if year else None),
            release_year=year, barcode=album.barcode, disc_count=album.total_discs, track_count=album.total_tracks,
            musicbrainz_release_id=mbid, catalog_state="provisional",
            provenance={"library": {"album_id": str(album.id), "total_tracks": album.total_tracks,
                                    "total_discs": album.total_discs}},
        )  # fmt: skip
        db.add(edition)
        db.flush()
    elif edition.catalog_state == "provisional" and not edition.verified_at:
        # a provisional expectation follows the album's tags
        edition.track_count, edition.disc_count = album.total_tracks, album.total_discs
    if edition.release_group_id is None:
        group = _album_group(db, album)
        if group is not None:
            edition.release_group_id = group.id
    if edition.release_group_id is not None and album.release_group_id != edition.release_group_id:
        album.release_group_id = edition.release_group_id
    db.flush()
    from sonara.services.collections import completeness

    completeness.mark_editions_dirty(db, [edition.id])
    return edition


# --- reading -----------------------------------------------------------------------------------------------------


def category_of(primary: str | None, secondary: list[str] | None, *, appearance: bool = False,
                collaboration: bool = False, re_recording: bool = False) -> str:  # fmt: skip
    """The discography category of §51.7 for a release."""
    words = set(secondary or [])
    if appearance:
        return "appearance"
    if re_recording:
        return "re_recording"
    if "live" in words:
        return "live"
    if "soundtrack" in words:
        return "soundtrack"
    if "compilation" in words:
        return "compilation"
    if "remix" in words or "dj_mix" in words:
        return "remix"
    if collaboration:
        return "collaboration"
    if primary == "album" and not words:
        return "studio"
    if primary in ("single", "ep"):
        return primary
    return "other"


def _album_category(album: Album, artist_id: uuid.UUID, re_recorded: set[uuid.UUID]) -> str:
    primary, secondary = _ALBUM_TYPES.get(album.album_type, ("other", ()))
    if album.compilation and "compilation" not in secondary:
        secondary = (*secondary, "compilation")
    return category_of(primary, list(secondary), appearance=album.album_artist_id != artist_id,
                       re_recording=album.id in re_recorded)  # fmt: skip


def _stats_out(stats: ReleaseEditionStats | None, *, expected_hint: int | None = None) -> dict[str, Any]:
    if stats is None or stats.computed_at is None:
        return {"expected": expected_hint, "owned": None, "missing": None, "unverified": None, "playable": None,
                "quality_fail": None, "completion": None, "provisional": True, "computed": False}  # fmt: skip
    expected = int(stats.expected)
    completion = round(stats.owned * 100.0 / expected, 2) if expected > 0 else None
    return {"expected": expected or None, "owned": int(stats.owned), "missing": int(stats.missing),
            "unverified": int(stats.unverified), "playable": int(stats.playable),
            "quality_fail": int(stats.quality_fail), "completion": completion, "provisional": bool(stats.provisional),
            "computed": True}  # fmt: skip


def _restricted(db: Session) -> bool:
    from sonara.services import restrictions

    current = restrictions.current(db)
    return bool(current and current.active)


def _stats_for(db: Session, *, edition_ids: list[uuid.UUID], album_ids: list[uuid.UUID]) -> tuple[
        dict[uuid.UUID, ReleaseEditionStats], dict[uuid.UUID, ReleaseEditionStats]]:  # fmt: skip
    by_edition: dict[uuid.UUID, ReleaseEditionStats] = {}
    by_album: dict[uuid.UUID, ReleaseEditionStats] = {}
    conditions = []
    if edition_ids:
        conditions.append(in_values(ReleaseEditionStats.edition_id, edition_ids))
    if album_ids:
        conditions.append(in_values(ReleaseEditionStats.album_id, album_ids))
    if conditions:
        for row in db.scalars(select(ReleaseEditionStats).where(or_(*conditions))):
            if row.edition_id:
                by_edition[row.edition_id] = row
            if row.album_id:
                by_album[row.album_id] = row
    return by_edition, by_album


@dataclass(slots=True)
class _Release:
    sort: tuple[Any, ...]
    data: dict[str, Any]


def discography(db: Session, user: User, artist_id: uuid.UUID, *, release_type: str | None = None,
                ownership: str | None = None, completion: str | None = None, year: int | None = None,
                monitored: bool | None = None, limit: int = 50, cursor: str | None = None) -> dict[str, Any]:  # fmt: skip
    """``GET /artists/{id}/discography``: the artist's releases from stored catalog rows next to owned albums, grouped
    in the categories of §51.7 (``studio``, ``single``, ``ep``, ``live``, ``compilation``, ``soundtrack``,
    ``collaboration``, ``appearance``, ``re_recording``, ``other``; ``remix`` too). Filters: ``release_type`` (a
    category), ``ownership`` (``owned``, ``partial``, ``missing``), ``completion`` (``complete``, ``incomplete``),
    ``year``, ``monitored``. Returns ``{artist, items: [release], next_cursor, refreshed_at, provisional}``; a release
    is ``{release_group_id, edition_id, album_id, title, artwork_url, release_date, category, edition, expected,
    owned, missing, completion, monitored, external (not in the library), availability, quality}``. Sorted by
    release date (oldest first), then title. Restricted people see owned counts of the music they may see."""
    artist = db.get(Artist, artist_id)
    if artist is None:
        raise NotFound("Artist not found.")
    if release_type is not None and release_type not in CATEGORIES:
        raise ValidationFailed({"release_type": [f"one of {', '.join(CATEGORIES)}"]})
    group_filter = [ReleaseGroup.artist_id == artist.id]
    if artist.musicbrainz_id:
        group_filter.append(ReleaseGroup.musicbrainz_artist_id == artist.musicbrainz_id)
    groups = list(db.scalars(select(ReleaseGroup).where(or_(*group_filter))))
    group_ids = [g.id for g in groups]
    editions_by_group: dict[uuid.UUID, list[ReleaseEdition]] = defaultdict(list)
    if group_ids:
        for edition in db.scalars(
            select(ReleaseEdition).where(in_values(ReleaseEdition.release_group_id, group_ids))
        ):
            editions_by_group[edition.release_group_id].append(edition)  # type: ignore[index]
    # owned albums (ORM: content restrictions apply): the artist's own and the ones they appear on
    own_albums = list(db.scalars(select(Album).where(Album.album_artist_id == artist.id)))
    featured = (select(Track.album_id).join(TrackArtist, TrackArtist.track_id == Track.id)
                .where(TrackArtist.artist_id == artist.id, TrackArtist.role.in_(("primary", "featured"))))  # fmt: skip
    appears = list(
        db.scalars(select(Album).where(Album.album_artist_id != artist.id, Album.id.in_(featured)).limit(500))
    )
    albums = {a.id: a for a in [*own_albums, *appears]}
    linked = {e.album_id: e for es in editions_by_group.values() for e in es if e.album_id}
    for edition in (
        db.scalars(select(ReleaseEdition).where(in_values(ReleaseEdition.album_id, list(albums))))
        if albums
        else []
    ):
        linked.setdefault(edition.album_id, edition)  # type: ignore[arg-type]
    re_recorded = _re_recorded_albums(db, list(albums))
    collaboration = _collaboration_albums(db, artist.id, [a.id for a in own_albums])
    edition_ids = [e.id for es in editions_by_group.values() for e in es] + [e.id for e in linked.values()]
    by_edition, by_album = _stats_for(db, edition_ids=edition_ids, album_ids=list(albums))
    album_quality = _album_quality(db, list(albums))
    restricted = _restricted(db)
    monitored_groups = _monitored_groups(db, user, group_ids)
    monitored_artist = bool(db.scalar(select(FollowedArtist.id).where(
        FollowedArtist.user_id == user.id, FollowedArtist.artist_id == artist.id,
        FollowedArtist.monitoring != "disabled").limit(1)))  # fmt: skip

    def live_stats(edition: ReleaseEdition | None, album: Album | None) -> dict[str, Any] | None:
        if not restricted:
            return None
        from sonara.services.collections import completeness

        return completeness.edition_counts(db, edition, album) if (edition or album) else None

    releases: list[_Release] = []
    shown_albums: set[uuid.UUID] = set()
    for group in groups:
        editions = editions_by_group.get(group.id, [])
        owned_editions = [e for e in editions if e.album_id and e.album_id in albums]
        chosen = owned_editions[0] if owned_editions else _default_edition(editions)
        album = albums.get(chosen.album_id) if chosen and chosen.album_id else None
        if album is not None:
            shown_albums.add(album.id)
        for other in owned_editions[1:]:
            if other.album_id:
                shown_albums.add(other.album_id)
        stats = live_stats(chosen, album) or _stats_out(by_edition.get(chosen.id) if chosen else None,
                                                        expected_hint=chosen.track_count if chosen else None)  # fmt: skip
        category = category_of(group.primary_type, group.secondary_types, appearance=group.artist_id not in (None, artist.id)
                               and group.musicbrainz_artist_id != artist.musicbrainz_id,
                               collaboration=bool(group.artist_name and artist.name and fold(group.artist_name) != fold(artist.name)
                                                  and fold(artist.name) in fold(group.artist_name)),
                               re_recording=bool(album and album.id in re_recorded))  # fmt: skip
        releases.append(_Release((group.first_release_date or "9999", fold(group.title), str(group.id)), {
            "release_group_id": str(group.id), "edition_id": str(chosen.id) if chosen else None,
            "album_id": str(album.id) if album else None, "title": group.title,
            "artwork_url": _album_art(album) or (chosen.artwork_url if chosen else None),
            "release_date": group.first_release_date, "year": group.first_release_year, "category": category,
            "primary_type": group.primary_type, "secondary_types": list(group.secondary_types or []),
            "edition": ({"label": chosen.edition_label, "kinds": list(chosen.edition_kinds or []), "status": chosen.status,
                         "country": chosen.country, "catalog_state": chosen.catalog_state} if chosen else None),
            "editions": len(editions), "owned_editions": len(owned_editions),
            **stats, "monitored": group.id in monitored_groups or monitored_artist,
            "monitored_release": group.id in monitored_groups, "external": album is None,
            "availability": _availability(stats), "quality": album_quality.get(album.id) if album else None,
            "upcoming": _upcoming(group.first_release_date),
        }))  # fmt: skip
    for album in albums.values():
        if album.id in shown_albums:
            continue
        owned_edition = linked.get(album.id)
        stats = live_stats(owned_edition, album) or _stats_out(
            by_album.get(album.id) or (by_edition.get(owned_edition.id) if owned_edition else None),
            expected_hint=owned_edition.track_count if owned_edition else album.total_tracks)  # fmt: skip
        category = _album_category(album, artist.id, re_recorded)
        if category == "studio" and album.id in collaboration:
            category = "collaboration"
        when = album.release_date.isoformat() if album.release_date else (str(album.original_year or album.release_year)
                                                                           if (album.original_year or album.release_year) else None)  # fmt: skip
        releases.append(_Release((when or "9999", fold(album.title), str(album.id)), {
            "release_group_id": str(album.release_group_id) if album.release_group_id else None,
            "edition_id": str(owned_edition.id) if owned_edition else None, "album_id": str(album.id), "title": album.title,
            "artwork_url": _album_art(album), "release_date": when, "year": album.original_year or album.release_year,
            "category": category, "primary_type": _ALBUM_TYPES.get(album.album_type, ("other", ()))[0],
            "secondary_types": list(_ALBUM_TYPES.get(album.album_type, ("other", ()))[1]),
            "edition": ({"label": owned_edition.edition_label, "kinds": list(owned_edition.edition_kinds or []),
                         "status": owned_edition.status, "country": owned_edition.country,
                         "catalog_state": owned_edition.catalog_state} if owned_edition else None),
            "editions": 1, "owned_editions": 1, **stats,
            "monitored": monitored_artist or bool(album.release_group_id and album.release_group_id in monitored_groups),
            "monitored_release": bool(album.release_group_id and album.release_group_id in monitored_groups),
            "external": False, "availability": _availability(stats), "quality": album_quality.get(album.id),
            "upcoming": False,
        }))  # fmt: skip
    items = [r for r in releases if _keep(r.data, release_type, ownership, completion, year, monitored)]
    items.sort(key=lambda r: r.sort)
    if cursor:
        after = tuple(decode_cursor(cursor, 3))
        items = [r for r in items if r.sort > after]
    page = items[:limit]
    nxt = encode_cursor(list(page[-1].sort)) if len(items) > limit else None
    refreshed = max((g.refreshed_at for g in groups if g.refreshed_at), default=None)
    counts: dict[str, int] = defaultdict(int)
    for r in releases:
        counts[r.data["category"]] += 1
    return {
        "artist": {"id": str(artist.id), "name": artist.name, "musicbrainz_id": str(artist.musicbrainz_id)
                   if artist.musicbrainz_id else None},
        "items": [r.data for r in page], "next_cursor": nxt,
        "refreshed_at": refreshed.isoformat() if refreshed else None,
        "provisional": not groups or any(r.data.get("provisional") for r in releases),
        "catalog_known": bool(groups), "categories": dict(counts), "total": len(items),
    }  # fmt: skip


def _album_art(album: Album | None) -> str | None:
    from sonara.schemas.library import artwork_url

    return artwork_url(album.artwork_id) if album is not None else None


def _availability(stats: dict[str, Any]) -> str | None:
    owned, playable = stats.get("owned"), stats.get("playable")
    if not owned:
        return None
    return "available" if playable is not None and playable >= owned else "partly_unavailable"


def _album_quality(db: Session, album_ids: list[uuid.UUID]) -> dict[uuid.UUID, str]:
    """Sonara Quality's word for each owned album, from its recordings' quality status under their own (shared)
    profiles (QD8): ``upgrade_available`` when a real upgrade candidate exists for one of them, ``below_quality`` when
    one is below its minimum or a temporary fallback, ``meets`` only when every recording is assessed preferred or
    acceptable; left out (null) while anything is unknown or no profile applies. Album statistics never judged quality
    (no collection profile applies to an album), so nothing is claimed without Quality's assessment."""
    from sonara.models import RecordingQualityStatus

    if not album_ids:
        return {}
    rows = db.execute(select(Track.album_id, RecordingQualityStatus.compliance, RecordingQualityStatus.upgrade_available,
                             RecordingQualityStatus.accepted_permanently)
                      .outerjoin(RecordingQualityStatus, RecordingQualityStatus.track_id == Track.id)
                      .where(in_values(Track.album_id, album_ids))).all()  # fmt: skip
    by_album: dict[uuid.UUID, list[tuple[str | None, bool, bool]]] = defaultdict(list)
    for album_id, compliance, upgrade, accepted in rows:
        if album_id is None:
            continue
        by_album[album_id].append((compliance, bool(upgrade), bool(accepted)))
    out: dict[uuid.UUID, str] = {}
    for album_id, found in by_album.items():
        if any(upgrade for _, upgrade, _ in found):
            out[album_id] = "upgrade_available"
        elif any(c == "below_minimum" or (c == "temporary" and not accepted) for c, _, accepted in found):
            out[album_id] = "below_quality"
        elif found and all(
            c in ("preferred", "acceptable") or (c == "temporary" and accepted) for c, _, accepted in found
        ):
            out[album_id] = "meets"
    return out


def _upcoming(when: str | None) -> bool:
    from sonara.services.watch import clock

    if not when:
        return False
    today = clock.today_utc().isoformat()
    return when[: len(when)] > today[: len(when)]


def _keep(data: dict[str, Any], release_type: str | None, ownership: str | None, completion: str | None,
          year: int | None, monitored: bool | None) -> bool:  # fmt: skip
    if release_type and data["category"] != release_type:
        return False
    owned, expected, external = data.get("owned") or 0, data.get("expected"), data["external"]
    if ownership == "owned" and (external or (expected and owned < expected)):
        return False
    if ownership == "partial" and not (owned and expected and owned < expected):
        return False
    if ownership == "missing" and (owned or not external):
        return False
    if completion == "complete" and not (expected and owned >= expected):
        return False
    if completion == "incomplete" and not (expected and owned < expected):
        return False
    if year is not None and data.get("year") != year:
        return False
    return monitored is None or bool(data.get("monitored")) == monitored


def _default_edition(editions: list[ReleaseEdition]) -> ReleaseEdition | None:
    """The edition a release group stands for when none is owned or preferred: an official one with a full
    tracklist, the earliest, the standard (fewest tracks) one first."""
    if not editions:
        return None
    return min(editions, key=lambda e: (e.status not in (None, "official"), e.catalog_state != "complete",
                                        "deluxe" in (e.edition_kinds or []), e.release_date or "9999",
                                        e.track_count or 10_000, str(e.id)))  # fmt: skip


def default_edition(db: Session, group: ReleaseGroup) -> ReleaseEdition | None:
    editions = list(db.scalars(select(ReleaseEdition).where(ReleaseEdition.release_group_id == group.id)))
    owned = [e for e in editions if e.album_id]
    return owned[0] if owned else _default_edition(editions)


def _re_recorded_albums(db: Session, album_ids: list[uuid.UUID]) -> set[uuid.UUID]:
    """Albums most of whose tracks are re-recordings (version type ``re_recorded``)."""
    if not album_ids:
        return set()
    from sonara.models import RecordingVersionAssignment

    rows = db.execute(select(Track.album_id, func.count(Track.id), func.count(RecordingVersionAssignment.track_id))
                      .outerjoin(RecordingVersionAssignment, and_(RecordingVersionAssignment.track_id == Track.id,
                                                                  RecordingVersionAssignment.version_slug == "re_recorded",
                                                                  RecordingVersionAssignment.status != "rejected"))
                      .where(in_values(Track.album_id, album_ids)).group_by(Track.album_id)).all()  # fmt: skip
    return {album_id for album_id, total, rerecorded in rows if album_id and total and rerecorded * 2 > total}


def _collaboration_albums(db: Session, artist_id: uuid.UUID, album_ids: list[uuid.UUID]) -> set[uuid.UUID]:
    """The artist's own albums where most tracks credit another primary artist as well."""
    if not album_ids:
        return set()
    others = (select(TrackArtist.track_id).where(TrackArtist.role == "primary", TrackArtist.artist_id != artist_id)
              .correlate(Track).where(TrackArtist.track_id == Track.id).exists())  # fmt: skip
    rows = db.execute(select(Track.album_id, func.count(Track.id), func.count(Track.id).filter(others))
                      .where(in_values(Track.album_id, album_ids)).group_by(Track.album_id)).all()  # fmt: skip
    return {album_id for album_id, total, shared in rows if album_id and total and shared * 2 > total}


def _monitored_groups(db: Session, user: User, group_ids: list[uuid.UUID]) -> set[uuid.UUID]:
    if not group_ids:
        return set()
    from sonara.services.collections import access

    return set(db.scalars(select(Collection.release_group_id).where(
        access.visible(user), Collection.kind == "release_group", Collection.monitoring != "disabled",
        Collection.state == "active", in_values(Collection.release_group_id, group_ids))))  # fmt: skip


def _edition_out(db: Session, edition: ReleaseEdition, stats: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"id": str(edition.id), "release_group_id": str(edition.release_group_id) if edition.release_group_id else None,
            "album_id": str(edition.album_id) if edition.album_id else None, "title": edition.title,
            "artist_name": edition.artist_name, "edition_label": edition.edition_label,
            "edition_kinds": list(edition.edition_kinds or []), "status": edition.status, "country": edition.country,
            "release_date": edition.release_date, "barcode": edition.barcode, "disc_count": edition.disc_count,
            "track_count": edition.track_count, "artwork_url": edition.artwork_url,
            "musicbrainz_release_id": str(edition.musicbrainz_release_id) if edition.musicbrainz_release_id else None,
            "catalog_state": edition.catalog_state,
            "refreshed_at": edition.refreshed_at.isoformat() if edition.refreshed_at else None,
            "providers": sorted(k for k in (edition.provenance or {}) if k != "library"),
            "stats": stats}  # fmt: skip


def _edition_stats(db: Session, edition: ReleaseEdition) -> dict[str, Any]:
    if _restricted(db):
        from sonara.services.collections import completeness

        return completeness.edition_counts(
            db, edition, db.get(Album, edition.album_id) if edition.album_id else None
        )
    stats = db.scalar(select(ReleaseEditionStats).where(ReleaseEditionStats.edition_id == edition.id))
    return _stats_out(stats, expected_hint=edition.track_count)


def release_group(db: Session, user: User, group_id: uuid.UUID) -> dict[str, Any]:
    """``GET /release-groups/{id}``: the group, its editions (with ownership counts) and the preferred edition of the
    user's monitoring, if any."""
    group = db.get(ReleaseGroup, group_id)
    if group is None:
        raise NotFound("Release group not found.")
    editions = list(db.scalars(select(ReleaseEdition).where(ReleaseEdition.release_group_id == group.id)
                               .order_by(ReleaseEdition.release_date.nulls_last(), ReleaseEdition.title)))  # fmt: skip
    from sonara.services.collections import access

    monitoring = db.scalar(select(Collection).where(access.visible(user), Collection.kind == "release_group",
                                                    Collection.release_group_id == group.id,
                                                    Collection.state != "archived")
                           .order_by(Collection.owner_id.is_(None), Collection.created_at).limit(1))  # fmt: skip
    default = _default_edition(editions)
    return {
        "id": str(group.id), "title": group.title, "artist_id": str(group.artist_id) if group.artist_id else None,
        "artist_name": group.artist_name, "primary_type": group.primary_type,
        "secondary_types": list(group.secondary_types or []), "first_release_date": group.first_release_date,
        "category": category_of(group.primary_type, group.secondary_types),
        "musicbrainz_release_group_id": str(group.musicbrainz_release_group_id) if group.musicbrainz_release_group_id else None,
        "refreshed_at": group.refreshed_at.isoformat() if group.refreshed_at else None,
        "upcoming": _upcoming(group.first_release_date),
        "editions": [_edition_out(db, e, _edition_stats(db, e)) for e in editions],
        "default_edition_id": str(default.id) if default else None,
        "preferred_edition_id": str(monitoring.edition_id) if monitoring and monitoring.edition_id else None,
        "collection_id": str(monitoring.id) if monitoring else None,
    }  # fmt: skip


def edition(db: Session, user: User, edition_id: uuid.UUID) -> dict[str, Any]:
    """``GET /release-editions/{id}``: an edition with its tracklist; each position has its match state and the owned
    track that satisfies it (if any)."""
    row = db.get(ReleaseEdition, edition_id)
    if row is None:
        raise NotFound("Edition not found.")
    from sonara.services.collections import completeness

    evaluation = completeness.evaluate_edition(db, row)
    out = _edition_out(db, row, evaluation.counts())
    out["tracks"] = [p.out() for p in evaluation.positions]
    out["issues"] = evaluation.issues_out()
    return out


def album_editions(db: Session, user: User, album_id: uuid.UUID) -> dict[str, Any]:
    """``GET /albums/{id}/editions``: the editions of the owned album's release group, which one the album is, and
    the comparison of §51.8 (shared, exclusive, bonus, other masterings, extra discs, ordering, owned, missing)."""
    album = db.get(Album, album_id)
    if album is None:
        raise NotFound("Album not found.")
    edition_row = db.scalar(select(ReleaseEdition).where(ReleaseEdition.album_id == album.id))
    group_id = edition_row.release_group_id if edition_row else album.release_group_id
    editions = list(db.scalars(select(ReleaseEdition).where(ReleaseEdition.release_group_id == group_id)
                               .order_by(ReleaseEdition.release_date.nulls_last(), ReleaseEdition.title))) if group_id else []  # fmt: skip
    if edition_row is not None and edition_row not in editions:
        editions.insert(0, edition_row)
    comparison = (
        compare_editions(db, user, [e.id for e in editions[:6]], _check_group=False)
        if len(editions) >= 2
        else None
    )
    return {
        "album_id": str(album.id), "release_group_id": str(group_id) if group_id else None,
        "edition_id": str(edition_row.id) if edition_row else None,
        "editions": [{**_edition_out(db, e, _edition_stats(db, e)), "this_album": e.album_id == album.id} for e in editions],
        "comparison": comparison, "more": max(0, len(editions) - 6),
    }  # fmt: skip


def compare_editions(
    db: Session, user: User, edition_ids: list[uuid.UUID], *, _check_group: bool = True
) -> dict[str, Any]:
    """``GET /release-editions/compare?ids=``: the comparison of 2-6 editions of one group: each recording (rows)
    across the editions (columns) with its position there, whether it is shared or exclusive, a bonus, an alternate
    mastering (another recording of the same title), owned or missing; and per edition its extra discs and whether
    the shared recordings come in a different order."""
    ids = list(dict.fromkeys(edition_ids))
    if not 2 <= len(ids) <= 6:
        raise ValidationFailed({"ids": ["choose between two and six editions"]})
    rows = {e.id: e for e in db.scalars(select(ReleaseEdition).where(ReleaseEdition.id.in_(ids)))}
    if len(rows) != len(ids):
        raise NotFound("Edition not found.")
    editions = [rows[i] for i in ids]
    groups = {e.release_group_id for e in editions}
    if _check_group and (len(groups) != 1 or None in groups):
        raise ValidationFailed({"ids": ["editions of one release group"]})
    from sonara.services.collections import completeness

    evaluations = [completeness.evaluate_edition(db, e) for e in editions]
    recordings: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    by_title: dict[str, set[str]] = defaultdict(set)
    for index, evaluation in enumerate(evaluations):
        for p in evaluation.positions:
            key = p.recording_key
            if key not in recordings:
                recordings[key] = {"key": key, "title": p.title, "length_ms": p.length_ms, "in": [None] * len(editions),
                                   "owned": False, "track_id": None}  # fmt: skip
                order.append(key)
            recordings[key]["in"][index] = {"disc_number": p.disc_number, "position": p.position, "bonus": p.is_bonus,
                                            "state": p.satisfaction}  # fmt: skip
            if p.satisfaction == "owned":
                recordings[key]["owned"] = True
                recordings[key]["track_id"] = recordings[key]["track_id"] or (
                    str(p.track_id) if p.track_id else None
                )
            by_title[detect.title_key(p.title)].add(key)
    out_rows = []
    for key in order:
        data = recordings[key]
        present = [i for i, x in enumerate(data["in"]) if x is not None]
        data["shared"] = len(present) == len(editions)
        data["exclusive_to"] = str(editions[present[0]].id) if len(present) == 1 else None
        data["bonus"] = any(x and x["bonus"] for x in data["in"])
        siblings = by_title.get(detect.title_key(data["title"]), set()) - {key}
        data["alternate_mastering"] = bool(siblings) and not data["shared"]
        data["missing"] = not data["owned"]
        out_rows.append(data)
    shared_keys = [r["key"] for r in out_rows if r["shared"]]
    columns = []
    base_discs = min((e.disc_count or 1 for e in editions), default=1)
    reference_order = [p.recording_key for p in evaluations[0].positions if p.recording_key in shared_keys]
    for edition_row, evaluation in zip(editions, evaluations, strict=True):
        own_order = [p.recording_key for p in evaluation.positions if p.recording_key in shared_keys]
        columns.append({**_edition_out(db, edition_row, evaluation.counts()),
                        "extra_discs": max(0, (edition_row.disc_count or 1) - base_discs),
                        "different_order": own_order != reference_order,
                        "exclusive": sum(1 for r in out_rows if r["exclusive_to"] == str(edition_row.id))})  # fmt: skip
    return {"editions": columns, "recordings": out_rows,
            "summary": {"shared": len(shared_keys), "exclusive": sum(1 for r in out_rows if r["exclusive_to"]),
                        "bonus": sum(1 for r in out_rows if r["bonus"]),
                        "alternate_masterings": sum(1 for r in out_rows if r["alternate_mastering"]),
                        "owned": sum(1 for r in out_rows if r["owned"]),
                        "missing": sum(1 for r in out_rows if r["missing"])}}  # fmt: skip


def recording_key(row: ReleaseEditionTrack) -> str:
    """What makes positions of two editions the same recording (identifier, else title and versions)."""
    return _recording_key(row)
