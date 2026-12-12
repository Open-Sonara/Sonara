"""Followed artists (for new releases) and administrators' automatic acquisition rules.

Rules acquire, within a weekly limit, for people who turned on automatic acquisition and may request downloads:
recommendations, new releases of followed artists, suggestions in genres, missing originals. A **creator catalog**
rule follows authorized catalogs (a Jamendo artist, an Internet Archive item, a SoundCloud user an administrator
granted) and acquires their tracks for the administrator who made the rule. Every request goes through the
acquisition engine (authorized sources, approvals, duplicate checks) and counts toward the storage quota for
automatic acquisitions; a rule stops when the quota is full.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import (
    Artist,
    DiscoveryAcquisitionRule,
    DiscoveryCandidate,
    FollowedArtist,
    User,
    WishlistItem,
)
from sonara.services.library.text import fold

logger = logging.getLogger(__name__)
RULE_KINDS = ("recommendations", "followed_releases", "genres", "originals", "creator_catalogs")
RULE_SECTIONS = {"recommendations": ("new_for_you", "discovery_mix", "hidden_gems", "similar_songs"),
                 "followed_releases": ("new_releases", "this_week"), "genres": ("trending_genres",)}  # fmt: skip
# Creator catalogs a rule may follow: a Jamendo artist, an Internet Archive item, a SoundCloud user.
CATALOG_PROVIDERS = {"jamendo": "a Jamendo artist", "internet_archive": "an Internet Archive item",
                     "soundcloud": "a SoundCloud user"}  # fmt: skip
CATALOG_ENTRIES = 50


def following(db: Session, user: User) -> list[FollowedArtist]:
    """The artists the person follows (rows that are only monitored aren't follows; decisions 1)."""
    return list(db.scalars(select(FollowedArtist).where(
        FollowedArtist.user_id == user.id, FollowedArtist.followed.is_(True)).order_by(FollowedArtist.name)))  # fmt: skip


def _identity(db: Session, *, name: str | None, artist_id: uuid.UUID | None,
              musicbrainz_artist_id: uuid.UUID | None) -> tuple[Artist | None, str, uuid.UUID | None]:  # fmt: skip
    """The library artist (by id, or by its MusicBrainz id), the name and the MusicBrainz id of an identity."""
    artist: Artist | None = None
    mbid = musicbrainz_artist_id
    if artist_id is not None:
        artist = db.get(Artist, artist_id)
        if artist is None:
            raise NotFound("Artist not found.")
        name, mbid = artist.name, artist.musicbrainz_id or mbid
    elif mbid is not None:
        artist = db.scalar(
            select(Artist).where(Artist.musicbrainz_id == mbid).order_by(Artist.created_at).limit(1)
        )
        if artist is not None and not (name and name.strip()):
            name = artist.name
    if not name or not name.strip():
        raise ValidationFailed({"name": ["enter an artist"]})
    return artist, name.strip()[:300], mbid


def find(db: Session, user_id: uuid.UUID, *, artist: Artist | None, musicbrainz_artist_id: uuid.UUID | None,
         provider: str | None, external_id: str | None, name: str) -> FollowedArtist | None:  # fmt: skip
    """The person's row for an identity: by library artist, MusicBrainz id or a service's id; by name only for rows
    without a MusicBrainz id (two artists with one name stay apart when MusicBrainz tells them apart; WC29)."""
    clauses: list[Any] = []
    if artist is not None:
        clauses.append(FollowedArtist.artist_id == artist.id)
    if musicbrainz_artist_id is not None:
        clauses.append(FollowedArtist.musicbrainz_artist_id == musicbrainz_artist_id)
    if provider and external_id:
        clauses.append(
            (FollowedArtist.provider == provider) & (FollowedArtist.external_id == external_id[:200])
        )
    if clauses:
        row = db.scalar(select(FollowedArtist).where(FollowedArtist.user_id == user_id, or_(*clauses))
                        .order_by(FollowedArtist.artist_id.is_(None), FollowedArtist.created_at).limit(1))  # fmt: skip
        if row is not None and (
            musicbrainz_artist_id is None or row.musicbrainz_artist_id in (None, musicbrainz_artist_id)
        ):
            return row
    key = fold(name)[:300]
    same_name = db.scalar(select(FollowedArtist).where(
        FollowedArtist.user_id == user_id, FollowedArtist.name_key == key,
        FollowedArtist.musicbrainz_artist_id.is_(None)))  # fmt: skip
    if same_name is None:
        if artist is None and musicbrainz_artist_id is None and not (provider and external_id):
            # only a name: the one artist of that name the person has (several: MusicBrainz tells them apart)
            named = list(db.scalars(select(FollowedArtist).where(FollowedArtist.user_id == user_id,
                                                                 FollowedArtist.name_key == key).limit(2)))  # fmt: skip
            return named[0] if len(named) == 1 else None
        return None
    if musicbrainz_artist_id is None:
        return same_name  # one row per name while no MusicBrainz id tells them apart
    # a row known only by name is this artist when nothing says otherwise (it learns the MusicBrainz id)
    return same_name if artist is None or same_name.artist_id in (None, artist.id) else None


def _new_row(db: Session, user: User, *, artist: Artist | None, name: str, mbid: uuid.UUID | None,
             provider: str | None, external_id: str | None, artwork_url: str | None, followed: bool) -> FollowedArtist:  # fmt: skip
    artist_id = artist.id if artist is not None else None
    key = fold(name)[:300]
    if artist_id is None and mbid is None:
        artist_id = db.scalar(select(Artist.id).where(Artist.name_normalized == key,
                                                      Artist.musicbrainz_id.is_(None)).limit(1))  # fmt: skip
    row = FollowedArtist(user_id=user.id, name=name, name_key=key, artist_id=artist_id, provider=provider,
                         external_id=(external_id or None) and external_id[:200],
                         artwork_url=artwork_url if artwork_url and artwork_url.startswith("https://") else None,
                         musicbrainz_artist_id=mbid, followed=followed,
                         followed_at=utcnow() if followed else None)  # fmt: skip
    db.add(row)
    db.flush()
    return row


def _learn(db: Session, row: FollowedArtist, *, artist: Artist | None, mbid: uuid.UUID | None, provider: str | None,
           external_id: str | None, artwork_url: str | None) -> None:  # fmt: skip
    """Fill in what an existing row didn't know yet (library artist, MusicBrainz id, a service id, artwork)."""
    if artist is not None and row.artist_id is None:
        row.artist_id = artist.id
    if mbid is not None and row.musicbrainz_artist_id is None:
        clash = db.scalar(select(FollowedArtist.id).where(FollowedArtist.user_id == row.user_id,
                                                          FollowedArtist.musicbrainz_artist_id == mbid))  # fmt: skip
        if clash is None:
            row.musicbrainz_artist_id = mbid
    if provider and external_id and not row.external_id:
        row.provider, row.external_id = provider, external_id[:200]
    if artwork_url and artwork_url.startswith("https://") and not row.artwork_url:
        row.artwork_url = artwork_url
    db.flush()


def follow(db: Session, user: User, *, name: str | None = None, artist_id: uuid.UUID | None = None,
           provider: str | None = None, external_id: str | None = None, artwork_url: str | None = None,
           musicbrainz_artist_id: uuid.UUID | None = None) -> FollowedArtist:  # fmt: skip
    """Follow an artist (``watch.max_followed_artists_per_user`` per person), in the library or not (a MusicBrainz
    id or a service's id). Following doesn't monitor: an artist the person only monitored stays monitored and is now
    followed too (decisions 1). Idempotent per identity. Records ``followed``, emits ``artist.followed``."""
    artist, title, mbid = _identity(
        db, name=name, artist_id=artist_id, musicbrainz_artist_id=musicbrainz_artist_id
    )
    row = find(db, user.id, artist=artist, musicbrainz_artist_id=mbid, provider=provider, external_id=external_id,
               name=title)  # fmt: skip
    if row is not None and row.followed:
        _learn(
            db,
            row,
            artist=artist,
            mbid=mbid,
            provider=provider,
            external_id=external_id,
            artwork_url=artwork_url,
        )
        return row
    from sonara.services.watch import usage

    usage.check_cap(db, user, "follow")
    if row is None:
        row = _new_row(db, user, artist=artist, name=title, mbid=mbid, provider=provider, external_id=external_id,
                       artwork_url=artwork_url, followed=True)  # fmt: skip
    else:
        _learn(
            db,
            row,
            artist=artist,
            mbid=mbid,
            provider=provider,
            external_id=external_id,
            artwork_url=artwork_url,
        )
        row.followed, row.followed_at = True, utcnow()
        db.flush()
    _followed(db, user, row, True)
    return row


def monitor_row(db: Session, user: User, *, artist_id: uuid.UUID | None = None,
                musicbrainz_artist_id: uuid.UUID | None = None, provider: str | None = None,
                external_id: str | None = None, name: str | None = None) -> FollowedArtist:  # fmt: skip
    """The person's row for an identity, created (``followed`` false) when they have none, for monitoring without
    following. Monitoring and its cap are ``collections/monitoring``'s."""
    artist, title, mbid = _identity(
        db, name=name, artist_id=artist_id, musicbrainz_artist_id=musicbrainz_artist_id
    )
    row = find(db, user.id, artist=artist, musicbrainz_artist_id=mbid, provider=provider, external_id=external_id,
               name=title)  # fmt: skip
    if row is not None:
        _learn(
            db, row, artist=artist, mbid=mbid, provider=provider, external_id=external_id, artwork_url=None
        )
        return row
    return _new_row(db, user, artist=artist, name=title, mbid=mbid, provider=provider, external_id=external_id,
                    artwork_url=None, followed=False)  # fmt: skip


def _followed(db: Session, user: User, row: FollowedArtist, on: bool) -> None:
    from sonara.services import hooks
    from sonara.services.watch import history

    details = {"followed_artist_id": str(row.id), "artist_id": str(row.artist_id) if row.artist_id else None,
               "artist": row.name,
               "musicbrainz_artist_id": str(row.musicbrainz_artist_id) if row.musicbrainz_artist_id else None}  # fmt: skip
    history.record(db, "followed" if on else "unfollowed", user_id=user.id, actor_id=user.id, details=details)
    if on:
        hooks.emit(db, "artist.followed", {"artist_id": details["artist_id"], "name": row.name,
                                           "provider": row.provider}, user_id=user.id)  # fmt: skip
    _library_changed(db, user)
    _smart_changed(db, user)


@dataclass(slots=True)
class BulkFollow:
    """One artist to follow in bulk: a name and what tells it apart (MusicBrainz id, a service's id)."""

    name: str
    musicbrainz_artist_id: uuid.UUID | None = None
    provider: str | None = None
    external_id: str | None = None
    followed_at: datetime | None = None


@dataclass(slots=True)
class BulkFollowResult:
    """Per item index: ``created`` (a new row), ``followed`` (an existing monitor-only row now followed too),
    ``already`` (followed before), ``over_cap`` (past ``watch.max_followed_artists_per_user``: left for review),
    ``ambiguous`` (only a name, and the person has several artists of that name). Rows by index for the first three."""

    created: dict[int, FollowedArtist] = field(default_factory=dict)
    followed: dict[int, FollowedArtist] = field(default_factory=dict)
    already: dict[int, FollowedArtist] = field(default_factory=dict)
    over_cap: list[int] = field(default_factory=list)
    ambiguous: list[int] = field(default_factory=list)
    maximum: int = 0


def bulk_follow(db: Session, user: User, items: Sequence[BulkFollow]) -> BulkFollowResult:
    """Follow many artists at once (an import): like :func:`follow` per identity (library artist by MusicBrainz id,
    one row per identity, existing rows learn what they lacked), the source's dates kept, but cap-aware for the whole
    batch (items past the cap are returned, never dropped silently or half-written) and without ``artist.followed``
    hooks or Watch history per row. Monitoring isn't touched: new rows aren't monitored. The caller refreshes the
    library and smart playlists once (:func:`refresh_after_bulk`)."""
    from sonara.services.watch import usage
    from sonara.services.watch.base import settings as watch_settings

    out = BulkFollowResult(maximum=int(watch_settings(db).max_followed_artists_per_user))
    room = max(0, out.maximum - usage.count(db, user.id, "follow"))
    now = utcnow()
    for index, item in enumerate(items):
        name = (item.name or "").strip()[:300]
        if not name:
            continue
        mbid = item.musicbrainz_artist_id
        artist = (db.scalar(select(Artist).where(Artist.musicbrainz_id == mbid).order_by(Artist.created_at).limit(1))
                  if mbid is not None else None)  # fmt: skip
        row = find(db, user.id, artist=artist, musicbrainz_artist_id=mbid, provider=item.provider,
                   external_id=item.external_id, name=name)  # fmt: skip
        if row is None and artist is None and mbid is None and not (item.provider and item.external_id):
            named = db.scalar(select(func.count()).select_from(FollowedArtist).where(
                FollowedArtist.user_id == user.id, FollowedArtist.name_key == fold(name)[:300]))  # fmt: skip
            if named and named > 1:
                out.ambiguous.append(index)
                continue
        when = item.followed_at if item.followed_at is not None and item.followed_at <= now else now
        if row is not None and row.followed:
            _learn(db, row, artist=artist, mbid=mbid, provider=item.provider, external_id=item.external_id,
                   artwork_url=None)  # fmt: skip
            out.already[index] = row
            continue
        if room <= 0:
            out.over_cap.append(index)
            continue
        room -= 1
        if row is None:
            row = _new_row(db, user, artist=artist, name=name, mbid=mbid, provider=item.provider,
                           external_id=item.external_id, artwork_url=None, followed=True)  # fmt: skip
            row.followed_at = when
            out.created[index] = row
        else:
            _learn(db, row, artist=artist, mbid=mbid, provider=item.provider, external_id=item.external_id,
                   artwork_url=None)  # fmt: skip
            row.followed, row.followed_at = True, when
            out.followed[index] = row
    db.flush()
    return out


def refresh_after_bulk(db: Session, user: User) -> None:
    """After :func:`bulk_follow`: Your Library and smart playlists ("Artist you follow") refresh once."""
    _library_changed(db, user)
    _smart_changed(db, user)


def _smart_changed(db: Session, user: User) -> None:
    """The person's smart playlists may filter on "Artist you follow" (Phase 37): refresh them."""
    from sonara.services.discovery import smart

    smart.mark_dirty(db, owner_id=user.id)


def _library_changed(db: Session, user: User) -> None:
    """Followed artists are listed in Your Library: refresh it on the user's devices."""
    from sonara.services import events

    events.after_commit(db, [user.id], "workspace.updated", {"what": "library"})


def get_row(db: Session, user: User, followed_id: uuid.UUID) -> FollowedArtist:
    row = db.get(FollowedArtist, followed_id)
    if row is None or row.user_id != user.id:
        raise NotFound("You don't follow or monitor this artist.")
    return row


def start_following(db: Session, user: User, row: FollowedArtist) -> FollowedArtist:
    """Follow the artist of a row the person only monitors (within the follow cap)."""
    if row.followed:
        return row
    from sonara.services.watch import usage

    usage.check_cap(db, user, "follow")
    row.followed, row.followed_at = True, utcnow()
    db.flush()
    _followed(db, user, row, True)
    return row


def stop_following(db: Session, user: User, row: FollowedArtist, *, release: bool = True) -> bool:
    """Stop following (``followed`` false); monitoring continues (decisions 1). The row goes when it isn't monitored
    either (``release``), and automatic monitoring won't pick that artist again. True when the row went."""
    if not row.followed:
        return False
    from sonara.services.collections import monitoring
    from sonara.services.collections.base import settings as collection_settings

    row.followed, row.followed_at = False, None
    db.flush()
    _followed(db, user, row, False)
    if row.monitoring == "disabled" and collection_settings(db).enrollment_enabled:
        monitoring.decline(db, user.id, row.artist_id)
    return monitoring.release_row(db, row) if release else False


def unfollow(db: Session, user: User, followed_id: uuid.UUID) -> None:
    """``DELETE /me/following/{id}``: stop following. Monitoring continues (Phase 37, decisions 1: stop it on the
    artist or in Watch); the row goes when it wasn't monitored. Nothing acquired is ever removed."""
    row = db.get(FollowedArtist, followed_id)
    if row is None or row.user_id != user.id or not row.followed:
        raise NotFound("You don't follow this artist.")
    stop_following(db, user, row)


# --- automatic acquisition rules ------------------------------------------------------------------------------


def rules(db: Session) -> list[DiscoveryAcquisitionRule]:
    return list(db.scalars(select(DiscoveryAcquisitionRule).order_by(DiscoveryAcquisitionRule.created_at)))


def _catalog_ref(db: Session, url: str) -> Any:
    """The authorized creator catalog behind ``url`` (ValidationFailed otherwise)."""
    from sonara.providers.acquisition import registry
    from sonara.providers.acquisition.base import InvalidSource
    from sonara.services import acquisition

    try:
        provider, ref = registry.parse(url)
    except InvalidSource as exc:
        raise ValidationFailed({"config.catalogs": [f"{url[:100]}: {exc}"]}) from exc
    if provider.id not in CATALOG_PROVIDERS or ref.kind != "channel":
        raise ValidationFailed(
            {"config.catalogs": [f"{url[:100]}: link {', '.join(CATALOG_PROVIDERS.values())}"]}
        )
    if acquisition.authorization(db, ref, channel_id=ref.id) is None:
        raise ValidationFailed(
            {
                "config.catalogs": [
                    f"{url[:100]}: not authorized; authorize it under Settings → Acquisition first"
                ]
            }
        )
    return provider, ref


def _config(db: Session, kind: str, config: dict[str, Any]) -> dict[str, Any]:
    limit = config.get("limit_per_week", 10)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValidationFailed({"config.limit_per_week": ["1-100"]})
    out: dict[str, Any] = {"limit_per_week": limit}
    if kind == "genres":
        genres = [g.strip()[:100] for g in config.get("genres") or [] if isinstance(g, str) and g.strip()]
        if not genres:
            raise ValidationFailed({"config.genres": ["choose at least one genre"]})
        out["genres"] = genres[:20]
    if kind == "creator_catalogs":
        urls = [u.strip() for u in config.get("catalogs") or [] if isinstance(u, str) and u.strip()]
        if not urls or len(urls) > 20:
            raise ValidationFailed({"config.catalogs": ["add one to 20 authorized catalogs"]})
        out["catalogs"] = list(dict.fromkeys(_catalog_ref(db, u)[1].canonical_url for u in urls))
    min_score = config.get("min_score", 0.0)
    if isinstance(min_score, int | float) and not isinstance(min_score, bool):
        out["min_score"] = float(min_score)
    return out


def create_rule(
    db: Session, user: User, *, name: str, kind: str, config: dict[str, Any], enabled: bool
) -> DiscoveryAcquisitionRule:
    if kind not in RULE_KINDS:
        raise ValidationFailed({"kind": [f"one of {', '.join(RULE_KINDS)}"]})
    row = DiscoveryAcquisitionRule(name=(name.strip() or kind)[:100], kind=kind, config=_config(db, kind, config),
                                   enabled=enabled, created_by_id=user.id)  # fmt: skip
    db.add(row)
    db.flush()
    return row


def update_rule(
    db: Session, rule: DiscoveryAcquisitionRule, fields: dict[str, Any]
) -> DiscoveryAcquisitionRule:
    if fields.get("name"):
        rule.name = str(fields["name"]).strip()[:100]
    if fields.get("config") is not None:
        rule.config = _config(db, rule.kind, fields["config"])
    if fields.get("enabled") is not None:
        rule.enabled = bool(fields["enabled"])
    db.flush()
    return rule


def get_rule(db: Session, rule_id: uuid.UUID) -> DiscoveryAcquisitionRule:
    row = db.get(DiscoveryAcquisitionRule, rule_id)
    if row is None:
        raise NotFound("Rule not found.")
    return row


def _done_this_week(db: Session, rule: DiscoveryAcquisitionRule, user: User | None) -> int:
    query = select(func.count()).where(WishlistItem.origin == "rule", WishlistItem.note == f"rule:{rule.id}",
                                       WishlistItem.created_at >= utcnow() - timedelta(days=7))  # fmt: skip
    if user is not None:
        query = query.where(WishlistItem.user_id == user.id)
    return db.scalar(query) or 0


def _duplicate(db: Session, user: User, media: Any) -> str | None:
    """Why a catalog track must not be requested: already in the library, on its way, or on the wishlist."""
    from sonara.models import DownloadJob
    from sonara.models.acquisition import ACTIVE_JOB_STATES
    from sonara.services import acquisition, matching

    ref = media.ref
    if acquisition.existing_audio(db, f"{ref.provider}:{ref.kind}:{ref.id}") is not None:
        return "in the library"
    if db.scalar(select(DownloadJob.id).where(DownloadJob.job_key == f"acquire:{ref.key}",
                                              DownloadJob.state.in_(ACTIVE_JOB_STATES)).limit(1)):  # fmt: skip
        return "already requested"
    if db.scalar(select(WishlistItem.id).where(WishlistItem.user_id == user.id,
                                               WishlistItem.source_url == ref.canonical_url).limit(1)):  # fmt: skip
        return "on the wishlist"
    artist = media.artist or media.uploader
    wanted = matching.TrackRef(title=media.track or media.title, artists=(artist,) if artist else (), album=media.album,
                               duration_ms=media.duration_s * 1000 if media.duration_s else None)  # fmt: skip
    # Automatic requests are careful: a likely match (review or better) counts as already in the library.
    decision = matching.match(db, wanted, matching.Thresholds(), owned=True).decision  # Phase 40: the bin too
    return "in the library" if decision in ("auto", "review") else None


def _run_catalogs(db: Session, rule: DiscoveryAcquisitionRule, result: dict[str, int]) -> None:
    """Acquire tracks of the rule's authorized creator catalogs for the administrator who made it."""
    from sonara.providers.acquisition.base import AcquisitionError, InvalidSource
    from sonara.services.external_discovery import quota, wishlist

    user = db.get(User, rule.created_by_id) if rule.created_by_id else None
    if user is None or not user.is_active or not user.has_permission("acquisition.request"):
        result["skipped"] += 1
        return
    result["people"] = 1
    room = rule.config.get("limit_per_week", 10) - _done_this_week(db, rule, None)
    for url in rule.config.get("catalogs") or []:
        if room <= 0 or result.get("quota_full"):
            break
        try:
            provider, ref = _catalog_ref(db, url)
            entries = provider.enumerate(ref, limit=CATALOG_ENTRIES).entries
        except ValidationFailed:
            result["not_authorized"] = result.get("not_authorized", 0) + 1  # the grant was revoked since
            continue
        except (AcquisitionError, InvalidSource) as exc:
            logger.info("catalog unavailable", extra={"rule": str(rule.id), "reason": str(exc)})
            result["skipped"] += 1
            continue
        for media in sorted(entries, key=lambda m: -(m.release_year or 0)):  # newest first
            if room <= 0:
                break
            if quota.problem(db):
                result["quota_full"] = 1
                break
            if _duplicate(db, user, media):
                result["skipped"] += 1
                continue
            artist = media.artist or media.uploader or ""
            item = WishlistItem(user_id=user.id, title=(media.track or media.title or "")[:500] or "Untitled",
                                artists=[artist[:300]] if artist else [], album=(media.album or None) and media.album[:500],
                                duration_ms=media.duration_s * 1000 if media.duration_s else None, origin="rule",
                                note=f"rule:{rule.id}", source_url=media.ref.canonical_url, automatic=True)  # fmt: skip
            db.add(item)
            db.flush()
            try:
                wishlist.acquire(db, user, item, media.ref.canonical_url, automatic=True)
                result["requested"] += 1
            except (Conflict, ValidationFailed, Forbidden) as exc:
                item.status, item.message = "unavailable", str(exc)[:500]
                result["skipped"] += 1
            room -= 1


def _original_rows(db: Session, user: User, result: dict[str, int]) -> list[DiscoveryCandidate]:
    """The originals this person's preferences let a rule acquire: the best candidate (not rejected for everyone
    or dismissed by them) of each missing original of a version they care about, when their mode for that version
    type is ``auto``, the original is established and the match reaches their minimum confidence (never below the
    administrator's floor), and neither the version nor the candidate is of a type they excluded."""
    from sonara.models import ExternalRecording, MissingOriginalRecord, Track
    from sonara.services.external_discovery import originals
    from sonara.services.external_discovery.policy import automatic_tracks, policy
    from sonara.services.versions import detect
    from sonara.services.versions.service import active_types

    p = policy(db, user)
    mine = originals._users_tracks(db, user) - automatic_tracks(db)
    records = list(db.scalars(select(MissingOriginalRecord).where(
        MissingOriginalRecord.track_id.in_(mine), MissingOriginalRecord.status.in_(("candidate", "wishlisted"))))) if mine else []  # fmt: skip
    kinds = active_types(db, [r.track_id for r in records])
    rows: list[DiscoveryCandidate] = []
    for record in records:
        track = db.get(Track, record.track_id)
        found = originals.candidates(db, track, user=user) if track is not None else []
        if not found:
            continue
        best = found[0]
        rec = db.get(ExternalRecording, best.recording_id)
        confirmed = record.confirmed_by_id is not None and record.candidate_recording_id == best.recording_id
        confidence = 1.0 if confirmed else float(best.confidence or 0)
        mode = p.automatic_mode(kinds.get(record.track_id, []), detect.parse(rec.title).slugs if rec else ())
        if (
            mode != "auto"
            or (not confirmed and record.identity_source in (None, "none"))
            or confidence < p.min_confidence
        ):
            result["not_allowed"] = result.get("not_allowed", 0) + 1
            continue
        rows.append(best)
    return sorted(rows, key=lambda c: -(c.confidence or 0))


def run_rule(db: Session, rule: DiscoveryAcquisitionRule) -> dict[str, int]:
    """Acquire eligible discoveries for people who allow automatic acquisition (within the weekly limit and the
    storage quota, authorized sources only, never what they already own, wishlisted or dismissed). Originals also
    follow each person's original preferences and their daily and weekly limits for automatic originals.

    Phase 38 (decisions §9): a person a migration brought favorites, follows, playlists or listening into is left out
    (counted in ``followup_pending``) until its follow-up automation is reviewed, since their discoveries are seeded
    from that imported data; a rule never acquires on a migration's behalf. Creator catalogs (explicit, chosen by an
    administrator) aren't affected."""
    from sonara.services.external_discovery import engine, quota, wishlist
    from sonara.services.external_discovery.policy import policy
    from sonara.services.external_discovery.policy import room as auto_room
    from sonara.services.migrate import automation

    result = {"people": 0, "requested": 0, "skipped": 0}
    if quota.problem(db):
        result["quota_full"] = 1
    elif rule.kind == "creator_catalogs":
        _run_catalogs(db, rule, result)
    else:
        for user in db.scalars(select(User).where(User.is_active.is_(True), User.kind == "person")):
            prefs = engine.preferences(db, user)
            if not prefs.auto_acquire or not user.has_permission("acquisition.request"):
                continue
            if automation.followup_pending(db, user.id):
                result["followup_pending"] = result.get("followup_pending", 0) + 1
                continue
            result["people"] += 1
            room = rule.config.get("limit_per_week", 10) - _done_this_week(db, rule, user)
            if rule.kind == "originals":
                room = min(room, auto_room(db, user, policy(db, user)))
            if room <= 0:
                continue
            if rule.kind == "originals":
                rows = _original_rows(db, user, result)
            else:
                query = select(DiscoveryCandidate).where(DiscoveryCandidate.user_id == user.id, DiscoveryCandidate.status == "new",
                                                         DiscoveryCandidate.section.in_(RULE_SECTIONS[rule.kind]),
                                                         DiscoveryCandidate.score >= rule.config.get("min_score", 0.0))  # fmt: skip
                if rule.kind == "genres":
                    query = query.where(
                        func.lower(DiscoveryCandidate.seed).in_(
                            [g.lower() for g in rule.config.get("genres", [])]
                        )
                    )
                rows = list(db.scalars(query.order_by(DiscoveryCandidate.score.desc())))
            for row in rows:
                if room <= 0:
                    break
                if quota.problem(db):
                    result["quota_full"] = 1
                    break
                if db.scalar(
                    select(WishlistItem.id).where(
                        WishlistItem.user_id == user.id, WishlistItem.recording_id == row.recording_id
                    )
                ):
                    result["skipped"] += 1
                    continue
                item = wishlist.add(db, user, recording_id=row.recording_id, origin="rule", related_track_id=row.related_track_id,
                                    note=f"rule:{rule.id}")  # fmt: skip
                if item.status == "added":
                    continue
                try:
                    wishlist.acquire(db, user, item, automatic=True)
                    result["requested"] += 1
                except Exception as exc:
                    item.message = str(exc)[:500]
                    result["skipped"] += 1
                room -= 1
            if result.get("quota_full"):
                break
    rule.last_run_at, rule.last_result = utcnow(), result
    db.flush()
    return result


def run_rules() -> dict[str, int]:
    from sonara.db.session import session_scope

    total = {"rules": 0, "requested": 0}
    with session_scope() as db:
        for rule in [r for r in rules(db) if r.enabled]:
            outcome = run_rule(db, rule)
            total["rules"] += 1
            total["requested"] += outcome["requested"]
    return total
