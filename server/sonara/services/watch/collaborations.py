"""WS: credit-role targets, collaborations and artist activity (§53.17, §53.18). Roles are opt-in per target
(:data:`ROLES`); a target's resolved profile (``collaboration_roles``, through ``watch.profiles.resolve``) narrows which
of them are proposed (:func:`proposed_roles`). MusicBrainz browses with strict page caps. Compilation appearances and
uploader channels are kept apart from real involvement (never attribute an uploader's activity to a performer). A
watched artist on someone else's release becomes a change event of type ``collaboration`` +
``watch.collaboration_discovered``; collaborators are proposed in the Discovery Inbox (kind ``artist_proposal``), never
monitored automatically.

A check costs at most 1 + :data:`PAGES` MusicBrainz requests: the artist's relationships (producer, remixer, mix,
engineer, vocals, instruments, arranger, conductor, composer, lyricist, writer… on recordings, releases and works) when
a watched role needs them, and up to :data:`PAGES` pages of the releases the artist appears on as a track artist when
``featured`` is watched. On a release credited to someone else that's a featured appearance (the release's other
artists become collaborators); on a compilation (secondary type compilation, or credited to Various Artists) it's kept
apart, never as involvement. The first check of an artist records what's there as history and only offers what's
dated within :data:`NEW_DAYS`; later checks offer what's new. Library credits of roles ``uploader`` and
``source_channel`` (a video channel that published a recording) are never shown as the artist's work.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.text import plain_text
from sonara.models import (
    Artist,
    CatalogChangeEvent,
    ExternalCatalogReference,
    FollowedArtist,
    MonitoringTarget,
    RecordingArtistCredit,
    ReleaseEdition,
    ReleaseGroup,
    Track,
    TrackArtist,
    User,
)
from sonara.services.watch import changes, clock, events, history, labels, targets
from sonara.services.watch.targets import TargetDraft
from sonara.services.watch.types import (
    InboxItem,
    InboxReason,
    ReferenceKey,
    ReleaseSummary,
    RequestBudget,
    item_key,
)

ROLES = ("featured", "remixer", "producer", "composer", "lyricist", "writer", "performer", "vocalist",
         "instrumentalist", "arranger", "conductor", "mixer", "engineer")  # fmt: skip
ROLE_LABELS = {"featured": "Featured", "remixer": "Remixer", "producer": "Producer", "composer": "Composer",
               "lyricist": "Lyricist", "writer": "Writer", "performer": "Performer", "vocalist": "Vocals",
               "instrumentalist": "Instruments", "arranger": "Arranger", "conductor": "Conductor", "mixer": "Mixing",
               "engineer": "Engineering"}  # fmt: skip
# MusicBrainz relationship types (artist → recording, release, release group, work) and the role they are
RELATION_TYPES = {"remixer": "remixer", "producer": "producer", "composer": "composer", "lyricist": "lyricist",
                  "librettist": "lyricist", "writer": "writer", "vocal": "vocalist", "instrument": "instrumentalist",
                  "performer": "performer", "performing orchestra": "performer", "arranger": "arranger",
                  "instrument arranger": "arranger", "vocal arranger": "arranger", "orchestrator": "arranger",
                  "conductor": "conductor", "chorus master": "conductor", "mix": "mixer", "engineer": "engineer",
                  "audio": "engineer", "sound": "engineer", "recording": "engineer", "mastering": "engineer"}  # fmt: skip
RELATION_ROLES = frozenset(RELATION_TYPES.values())
SUBJECTS = {
    "recording": "recording",
    "release": "edition",
    "release-group": "release_group",
    "work": "artist",
}
# library credits that are real involvement (uploader and source_channel never are)
LOCAL_ROLES = {"featured": "featured", "remixer": "remixer", "producer": "producer", "composer": "composer",
               "songwriter": "writer", "arranger": "arranger", "performer": "performer", "cover_artist": "performer"}  # fmt: skip
VARIOUS_ARTISTS = "89ad4ac3-39f7-470e-963a-56509c546377"  # MusicBrainz's special artist
PAGE, PAGES = 100, 2
RECORD_LIMIT = 200  # collaborations recorded a check (newest first)
NEW_DAYS = 60
MAX_COMPILATIONS = 50
ACTIVITY_LIMIT = 50


@dataclass(slots=True)
class ArtistActivity:
    """What WX's artist panel shows about an artist's activity (§53.18), for one person."""

    releases: list[ReleaseSummary] = field(default_factory=list)  # their own, newest first
    appearances: list[dict[str, Any]] = field(default_factory=list)  # [{release_group_id, title, role, date}]
    compilations: list[dict[str, Any]] = field(default_factory=list)  # kept apart from involvement
    collaborators: list[dict[str, Any]] = field(
        default_factory=list
    )  # [{musicbrainz_artist_id, name, count}]
    roles_watched: list[str] = field(default_factory=list)  # the person's credit-role target's roles
    checked_at: datetime | None = None
    target_id: uuid.UUID | None = None  # WS: the person's credit-role target for this artist, if any
    musicbrainz_artist_id: uuid.UUID | None = None  # WS: whom the activity is about (credit targets need one)


def clean_filters(filters: dict[str, Any]) -> dict[str, Any]:
    """``{"roles": [ROLES]}``: at least one (roles are opt-in)."""
    unknown = sorted(set(filters) - {"roles"})
    if unknown:
        raise ValidationFailed({f"filters.{k}": ["not a credit filter"] for k in unknown})
    roles = filters.get("roles")
    if not isinstance(roles, list) or not roles or any(r not in ROLES for r in roles):
        raise ValidationFailed({"filters.roles": [f"choose at least one of {', '.join(ROLES)}"]})
    order = {r: i for i, r in enumerate(ROLES)}
    return {"roles": sorted(set(roles), key=order.__getitem__)}


def proposed_roles(db: Session, user: User, row: MonitoringTarget) -> set[str]:
    """The roles a credit target proposes (Discovery Inbox, notifications, ``watch.discovery_matched``): its own
    ``filters.roles``, narrowed to its resolved profile's ``collaboration_roles`` when that list isn't empty (the
    target's overrides and profile, the person's default profile, their Collections defaults; an empty list keeps
    every role the target watches). The target's matches list still shows everything its own roles found."""
    from sonara.services.watch import profiles

    own = {r for r in (row.filters or {}).get("roles") or [] if r in ROLES}
    found = profiles.resolve(db, user, target=row, keys=["collaboration_roles"]).get("collaboration_roles")
    narrowed = {r for r in (found.value if found is not None else None) or [] if r in ROLES}
    return own & narrowed if narrowed else own


def _visible_artist(db: Session, user: User, artist_id: uuid.UUID) -> Artist | None:
    from sonara.services import restrictions

    with restrictions.scoped(db, user):
        return db.scalar(select(Artist).where(Artist.id == artist_id))


def _name_for(db: Session, mbid: uuid.UUID) -> tuple[uuid.UUID | None, str | None]:
    artist = db.scalar(select(Artist).where(Artist.musicbrainz_id == mbid).limit(1))
    if artist is not None:
        return artist.id, artist.name
    ref = db.get(ExternalCatalogReference, ("musicbrainz", "artist", str(mbid)))
    if ref is not None and ref.name:
        return ref.artist_id, ref.name
    group = db.scalar(select(ReleaseGroup).where(ReleaseGroup.musicbrainz_artist_id == mbid,
                                                 ReleaseGroup.artist_name.isnot(None)).limit(1))  # fmt: skip
    return (group.artist_id, group.artist_name) if group is not None else (None, None)


def prepare(db: Session, user: User, subject: dict[str, Any], filters: dict[str, Any]) -> TargetDraft:
    """``subject``: ``{"musicbrainz_artist_id"}`` or ``{"artist_id"}``; ``filters``: ``{"roles": [ROLES]}`` (at
    least one)."""
    clean = clean_filters(filters)
    artist_id: uuid.UUID | None = None
    name: str | None = None
    if subject.get("artist_id"):
        try:
            artist = _visible_artist(db, user, uuid.UUID(str(subject["artist_id"])))
        except ValueError as exc:
            raise ValidationFailed({"subject.artist_id": ["an artist id"]}) from exc
        if artist is None:
            raise NotFound("Artist not found.")
        if artist.musicbrainz_id is None:
            raise ValidationFailed({"subject.artist_id": ["this artist has no MusicBrainz id yet, which credits "
                                                          "need"]})  # fmt: skip
        mbid, artist_id, name = artist.musicbrainz_id, artist.id, artist.name
    elif subject.get("musicbrainz_artist_id"):
        mbid = uuid.UUID(labels.mbid(subject["musicbrainz_artist_id"], "subject.musicbrainz_artist_id"))
        artist_id, name = _name_for(db, mbid)
        if artist_id is not None and _visible_artist(db, user, artist_id) is None:
            raise NotFound("Artist not found.")
        name = name or plain_text(subject.get("name"), 300) or None
    else:
        raise ValidationFailed({"subject.musicbrainz_artist_id": ["choose an artist"]})
    label = plain_text(name, 200) or "MusicBrainz artist"
    return TargetDraft(kind="credit_role", name=plain_text(f"{label}: credits", 300),
                       reference=ReferenceKey("musicbrainz", "credits", str(mbid)), filters=clean, artist_id=artist_id,
                       reference_name=label)  # fmt: skip


# --- the check ----------------------------------------------------------------------------------------------------


def _existing(db: Session, key: str) -> bool:
    return db.scalar(select(CatalogChangeEvent.id).where(CatalogChangeEvent.dedupe_key == key)) is not None


def _group_id(db: Session, mbid: str | None) -> uuid.UUID | None:
    try:
        value = uuid.UUID(str(mbid))
    except ValueError:
        return None
    return db.scalar(select(ReleaseGroup.id).where(ReleaseGroup.musicbrainz_release_group_id == value))


def _edition(db: Session, mbid: str | None) -> ReleaseEdition | None:
    try:
        value = uuid.UUID(str(mbid))
    except ValueError:
        return None
    return db.scalar(select(ReleaseEdition).where(ReleaseEdition.musicbrainz_release_id == value))


@dataclass(slots=True)
class _Found:
    role: str
    target_type: str
    target_id: str
    title: str
    date: str | None
    release_group_id: uuid.UUID | None = None
    edition_id: uuid.UUID | None = None
    collaborators: list[dict[str, Any]] = field(default_factory=list)


def _relations(provider: Any, mbid: str, roles: set[str], db: Session) -> list[_Found]:
    out: list[_Found] = []
    for rel in provider.artist_relations(mbid):
        role = RELATION_TYPES.get(rel["type"])
        if role is None or role not in roles or rel["target_type"] not in SUBJECTS:
            continue
        found = _Found(
            role, rel["target_type"], rel["id"], plain_text(rel["title"], 300) or "Untitled", rel["date"]
        )
        if rel["target_type"] == "release-group":
            found.release_group_id = _group_id(db, rel["id"])
        elif rel["target_type"] == "release":
            edition = _edition(db, rel["id"])
            if edition is not None:
                found.edition_id, found.release_group_id = edition.id, edition.release_group_id
        out.append(found)
    return out


def _appearances(db: Session, provider: Any, mbid: str, budget: RequestBudget,
                 compilations: dict[str, dict[str, Any]]) -> tuple[list[_Found], bool]:  # fmt: skip
    """Featured appearances (and compilations, kept apart in ``compilations``); True when the budget cut it short."""
    out: list[_Found] = []
    for page in range(PAGES):
        if not budget.spend("musicbrainz"):
            return out, True
        items, total = provider.artist_appearances(mbid, limit=PAGE, offset=page * PAGE)
        for item in items:
            group, release, credit = item["group"], item["release"], item["credit"]
            credit_ids = {c.get("id") for c in credit if c.get("id")}
            if mbid in credit_ids:
                continue  # their own release: the artist's discography, not an appearance
            title = plain_text(group.name, 300) or "Untitled"
            if VARIOUS_ARTISTS in credit_ids or "compilation" in (group.secondary_types or []):
                compilations.setdefault(group.id, {"musicbrainz_release_group_id": group.id, "title": title,
                                                   "date": group.release_date})  # fmt: skip
                continue
            others = [{"musicbrainz_artist_id": c["id"], "name": plain_text(c["name"], 300)}
                      for c in credit if c.get("id") and c["id"] != mbid][:5]  # fmt: skip
            out.append(_Found("featured", "release-group", group.id, title, group.release_date,
                              collaborators=others))  # fmt: skip
            out[-1].release_group_id = _group_id(db, group.id)
            if out[-1].release_group_id is None:
                group.editions = [release]
                out[-1].release_group_id = _store_group(db, group)
        if (page + 1) * PAGE >= total or not items:
            break
    return out, False


def _store_group(db: Session, group: Any) -> uuid.UUID | None:
    from sonara.services.collections import catalog

    try:
        with db.begin_nested():
            return catalog.store_release_group(db, "musicbrainz", group).id
    except Exception:
        return None


def check(
    db: Session, ref: ExternalCatalogReference, targets_: list[MonitoringTarget], budget: RequestBudget
) -> int:
    """Browse the artist's relationships for the watched roles; record collaborations; returns new matches."""
    provider = labels.musicbrainz()
    mbid = ref.external_id
    roles = {r for t in targets_ for r in (t.filters or {}).get("roles") or [] if r in ROLES}
    if not roles:
        return 0
    found: list[_Found] = []
    waiting = False
    details = dict(ref.details or {})
    compilations = {c["musicbrainz_release_group_id"]: c for c in details.get("compilations") or []
                    if isinstance(c, dict) and c.get("musicbrainz_release_group_id")}  # fmt: skip
    if roles & RELATION_ROLES:
        if not budget.spend("musicbrainz"):
            raise targets.Deferred()
        found += _relations(provider, mbid, roles, db)
    if "featured" in roles:
        more, waiting = _appearances(db, provider, mbid, budget, compilations)
        if waiting and not found and not more:
            raise targets.Deferred()
        found += more
    found.sort(key=lambda f: f.date or "", reverse=True)
    today = clock.today_utc()
    new_after = (today - timedelta(days=NEW_DAYS)).isoformat()
    baseline = ref.checked_at is None
    monitored = plain_text(ref.name, 300) or None
    artist_uuid = uuid.UUID(mbid)
    matches: list[targets.Match] = []
    recorded = 0
    for f in found:
        if recorded >= RECORD_LIMIT:
            waiting = True
            break
        key = changes.dedupe_key("collaboration", mbid, f.target_type, f.target_id, f.role)
        if _existing(db, key):
            continue
        recorded += 1
        first = f.collaborators[0] if f.collaborators else None
        offered = not baseline or bool(f.date and f.date >= new_after)
        event_id = changes.record(
            db, change_type="collaboration", subject_kind=SUBJECTS[f.target_type], key=key, title=f.title,
            provider="musicbrainz", source_kind="credits", source_id=mbid, confidence="catalog",
            artist_id=ref.artist_id, musicbrainz_artist_id=artist_uuid, release_group_id=f.release_group_id,
            edition_id=f.edition_id,
            details={"role": f.role, "target_type": f.target_type, "musicbrainz_id": f.target_id, "date": f.date,
                     "artist": monitored, "collaborators": f.collaborators,
                     "subtitle": plain_text(f"{ROLE_LABELS[f.role]}" + (f" · {first['name']}" if first else ""), 300),
                     **({} if offered else {"offered": False})},
        )  # fmt: skip
        if event_id is None or not offered:
            continue  # seen before, or history: kept for the artist's activity, not offered as new
        matches.append(targets.Match(event_id, item_key("rg", f.release_group_id) if f.release_group_id
                                     else item_key("change", event_id), "collaboration", f.title,
                                     release_group_id=f.release_group_id, artist_id=ref.artist_id,
                                     facets={"role": f.role}))  # fmt: skip
        events.emit_system(db, "watch.collaboration_discovered", {
            "change_event_id": event_id, "artist_id": ref.artist_id, "musicbrainz_artist_id": artist_uuid,
            "collaborator_musicbrainz_artist_id": first["musicbrainz_artist_id"] if first else None,
            "collaborator": first["name"] if first else None, "role": f.role,
            "release_group_id": f.release_group_id, "title": f.title})  # fmt: skip
    details["compilations"] = sorted(compilations.values(), key=lambda c: c.get("date") or "",
                                     reverse=True)[:MAX_COMPILATIONS]  # fmt: skip
    ref.details = details
    db.flush()
    owners = {u.id: u for u in db.scalars(select(User).where(User.id.in_({t.user_id for t in targets_})))}
    allowed = {t.id: proposed_roles(db, owners[t.user_id], t) for t in targets_ if t.user_id in owners}

    def accept(row: MonitoringTarget, match: targets.Match) -> bool:
        return match.facets.get("role") in allowed.get(row.id, set())

    delivered = targets.deliver(
        db, targets_, matches, discovery_type="collaboration", notify_kind="collaboration", accept=accept
    )
    rows = {t.id: t for t in targets_}
    for target_id, mine in delivered.items():
        row = rows[target_id]
        history.record(db, "collaboration_discovered", user_id=row.user_id,
                       details={"target_id": str(row.id), "name": row.name, "count": len(mine),
                                "roles": sorted({m.facets.get("role") or "" for m in mine})})  # fmt: skip
    matched = sum(len(v) for v in delivered.values())
    if waiting:
        raise targets.Deferred(matched)
    return matched


# --- what people see ----------------------------------------------------------------------------------------------


def activity(db: Session, user: User, *, artist_id: uuid.UUID | None = None,
             musicbrainz_artist_id: uuid.UUID | None = None) -> ArtistActivity:  # fmt: skip
    """``GET /watch/artist-activity``: an artist's activity from stored data only (no provider request)."""
    artist: Artist | None = None
    if artist_id is not None:
        artist = _visible_artist(db, user, artist_id)
        if artist is None:
            raise NotFound("Artist not found.")
        musicbrainz_artist_id = musicbrainz_artist_id or artist.musicbrainz_id
    elif musicbrainz_artist_id is not None:
        found_id, _ = _name_for(db, musicbrainz_artist_id)
        if found_id is not None:
            artist = _visible_artist(db, user, found_id)
            if artist is None:
                raise NotFound("Artist not found.")
    out = ArtistActivity(musicbrainz_artist_id=musicbrainz_artist_id)
    out.releases = _own_releases(db, user, artist, musicbrainz_artist_id)
    if musicbrainz_artist_id is not None:
        ref = db.get(ExternalCatalogReference, ("musicbrainz", "credits", str(musicbrainz_artist_id)))
        if ref is not None:
            out.checked_at = ref.checked_at
            out.compilations = [
                c for c in (ref.details or {}).get("compilations") or [] if isinstance(c, dict)
            ][:20]
        rows = list(db.scalars(select(CatalogChangeEvent).where(
            CatalogChangeEvent.change_type == "collaboration", CatalogChangeEvent.source_kind == "credits",
            CatalogChangeEvent.source_id == str(musicbrainz_artist_id),
        ).order_by(CatalogChangeEvent.observed_at.desc()).limit(ACTIVITY_LIMIT * 2)))  # fmt: skip
        rows = targets.allowed_events(db, user, rows)
        # appearances on releases the person may not see (a hidden artist on the release, an explicit-only release)
        from sonara.services.watch import inbox

        hidden = inbox.hidden_groups(db, user, {e.release_group_id for e in rows if e.release_group_id})
        rows = [e for e in rows if e.release_group_id is None or e.release_group_id not in hidden]
        rows.sort(
            key=lambda e: ((e.details or {}).get("date") or "", e.observed_at.isoformat()), reverse=True
        )
        counts: dict[str, dict[str, Any]] = {}
        for event in rows:
            d = event.details or {}
            out.appearances.append({"release_group_id": event.release_group_id, "title": event.title,
                                    "role": d.get("role"), "date": d.get("date"), "source": "musicbrainz",
                                    "change_event_id": event.id, "target_type": d.get("target_type")})  # fmt: skip
            for c in d.get("collaborators") or []:
                if isinstance(c, dict) and c.get("musicbrainz_artist_id"):
                    entry = counts.setdefault(c["musicbrainz_artist_id"], {
                        "musicbrainz_artist_id": c["musicbrainz_artist_id"], "name": c.get("name"), "count": 0})  # fmt: skip
                    entry["count"] += 1
        out.collaborators = sorted(counts.values(), key=lambda c: (-c["count"], c["name"] or ""))[:20]
        target = db.scalar(select(MonitoringTarget).where(
            MonitoringTarget.user_id == user.id, MonitoringTarget.kind == "credit_role",
            MonitoringTarget.ref_provider == "musicbrainz", MonitoringTarget.ref_kind == "credits",
            MonitoringTarget.ref_external_id == str(musicbrainz_artist_id), MonitoringTarget.state != "archived"))  # fmt: skip
        if target is not None:
            out.target_id = target.id
            out.roles_watched = list((target.filters or {}).get("roles") or [])
    if artist is not None:
        out.appearances += _local_credits(db, user, artist)
    out.appearances = out.appearances[:ACTIVITY_LIMIT]
    return out


def _own_releases(db: Session, user: User, artist: Artist | None,
                  mbid: uuid.UUID | None) -> list[ReleaseSummary]:  # fmt: skip
    clauses = []
    if artist is not None:
        clauses.append(ReleaseGroup.artist_id == artist.id)
    if mbid is not None:
        clauses.append(ReleaseGroup.musicbrainz_artist_id == mbid)
    if not clauses:
        return []
    from sqlalchemy import or_

    from sonara.services.watch import releases

    stmt = select(ReleaseGroup).where(or_(*clauses))
    visible = releases.visible_clause(user)  # restrictions: explicit-only releases, hidden artists
    if visible is not None:
        stmt = stmt.where(visible)
    groups = list(db.scalars(stmt.order_by(ReleaseGroup.first_release_date.desc().nulls_last()).limit(20)))
    return [ReleaseSummary.from_group(g) for g in groups]


def _local_credits(db: Session, user: User, artist: Artist) -> list[dict[str, Any]]:
    """Library credits on other artists' recordings (never uploader or source channel), the person's view."""
    from sonara.services import restrictions

    own = select(TrackArtist.track_id).where(TrackArtist.artist_id == artist.id)
    with restrictions.scoped(db, user):
        rows = db.execute(select(RecordingArtistCredit.role, Track.id, Track.title).join(
            Track, Track.id == RecordingArtistCredit.track_id,
        ).where(RecordingArtistCredit.artist_id == artist.id, RecordingArtistCredit.role.in_(list(LOCAL_ROLES)),
                Track.id.not_in(own)).order_by(Track.created_at.desc()).limit(ACTIVITY_LIMIT)).all()  # fmt: skip
    return [{"release_group_id": None, "title": plain_text(title, 300), "role": LOCAL_ROLES[role], "date": None,
             "source": "library", "track_id": track_id} for role, track_id, title in rows]  # fmt: skip


def inbox_items(db: Session, user: User, *, since: datetime | None, limit: int) -> list[InboxItem]:
    """Discovery Inbox source ``collaborations``: the person's monitored artists on other releases (kind
    ``collaboration``) and proposed collaborators (kind ``artist_proposal``, key ``artist:<mbid>``)."""
    if not user.has_permission("collections.use") or limit <= 0:
        return []
    rows = list(db.scalars(select(MonitoringTarget).where(MonitoringTarget.user_id == user.id,
                                                          MonitoringTarget.kind == "credit_role",
                                                          MonitoringTarget.state != "archived")))  # fmt: skip
    if not rows:
        return []
    by_source = {r.ref_external_id: r for r in rows}
    stmt = select(CatalogChangeEvent).where(CatalogChangeEvent.change_type == "collaboration",
                                            CatalogChangeEvent.source_kind == "credits",
                                            CatalogChangeEvent.source_id.in_(list(by_source)),
                                            CatalogChangeEvent.observed_at >= min(r.created_at for r in rows)
                                            - timedelta(minutes=1))  # fmt: skip
    if since is not None:
        stmt = stmt.where(CatalogChangeEvent.observed_at >= since)
    found = targets.allowed_events(db, user, list(db.scalars(
        stmt.order_by(CatalogChangeEvent.observed_at.desc()).limit(limit * 3))))  # fmt: skip
    followed = {str(m) for m in db.scalars(select(FollowedArtist.musicbrainz_artist_id).where(
        FollowedArtist.user_id == user.id, FollowedArtist.musicbrainz_artist_id.isnot(None)))}  # fmt: skip
    roles = {r.id: proposed_roles(db, user, r) for r in by_source.values()}
    out: dict[str, InboxItem] = {}
    proposals: dict[str, InboxItem] = {}
    for event in found:
        row = by_source.get(event.source_id or "")
        d = event.details or {}
        if (
            row is None
            or event.observed_at < row.created_at - timedelta(minutes=1)
            or d.get("offered") is False
        ):
            continue  # someone else's, from before the target, or history (an older credit)
        if d.get("role") not in roles.get(row.id, set()):
            continue  # a role the target doesn't watch, or its profile doesn't propose
        key = (
            item_key("rg", event.release_group_id) if event.release_group_id else item_key("change", event.id)
        )
        if key not in out and len(out) < limit:
            role = ROLE_LABELS.get(str(d.get("role")), "Credited")
            out[key] = InboxItem(
                item_key=key, kind="collaboration", title=event.title or "Untitled",
                subtitle=plain_text(f"{d.get('artist') or row.name} · {role}", 300), source="collaborations",
                observed_at=event.observed_at,
                reasons=[InboxReason("monitors_credits", f"{d.get('artist') or row.name} is credited ({role.lower()}); "
                                                         "you monitor their credits.")],
                actions=(["monitor_release", "remind"] if event.release_group_id else [])
                + ["dismiss", "snooze", "ignore", "done"],
                release_group_id=event.release_group_id, artist_id=event.artist_id,
                musicbrainz_artist_id=event.musicbrainz_artist_id, target_id=row.id, change_event_id=event.id,
                details={"role": d.get("role"), "date": d.get("date"), "target_type": d.get("target_type")},
            )  # fmt: skip
        for c in d.get("collaborators") or []:
            mb = c.get("musicbrainz_artist_id") if isinstance(c, dict) else None
            if not mb or mb in followed or mb == event.source_id or mb == VARIOUS_ARTISTS:
                continue
            pkey = item_key("artist", mb)
            if pkey in proposals or len(proposals) >= limit:
                continue
            with_whom = d.get("artist") or row.name
            proposals[pkey] = InboxItem(
                item_key=pkey, kind="artist_proposal", title=plain_text(c.get("name"), 300) or "Artist",
                subtitle=plain_text(f"Worked with {with_whom} on {event.title}", 300), source="collaborations",
                observed_at=event.observed_at,
                reasons=[InboxReason("collaborator", f"Worked with {with_whom}, whose credits you monitor.")],
                actions=["monitor_artist", "dismiss", "snooze", "ignore"],
                musicbrainz_artist_id=_uuid(mb), target_id=row.id, change_event_id=event.id,
                details={"proposed_from": "collaboration"},
            )  # fmt: skip
    items = sorted([*out.values(), *proposals.values()], key=lambda i: i.observed_at, reverse=True)
    return items[:limit]


def _uuid(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


__all__ = [
    "ROLES",
    "ArtistActivity",
    "activity",
    "check",
    "clean_filters",
    "inbox_items",
    "prepare",
    "proposed_roles",
]
