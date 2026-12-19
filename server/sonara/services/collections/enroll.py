"""B2 (monitoring): automatic enrollment (§51.23, extended by Sonara Watch §53.5). Off by default
(``collections.enrollment_enabled`` and each person's opt-in). The daily ``collections.enroll`` pass evaluates rules
in set-based SQL (artist favorited, among the person's most played artists, listened to for N minutes, play count
above a threshold, followed, liked in Discover's recommendations, in a chosen playlist, several albums imported, a
genre), never per playback event, within ``max_monitored_artists_per_user``. Removing a favorite never deletes
acquired music. Enrollment happens only in this pass: liking an artist (``artist.liked``) doesn't enroll it at once,
though a workflow on that trigger can monitor it with Flow's "Monitor artist" action.

A person's rules live in ``/me/collection-preferences`` (``enrollment``). The pass monitors at most
:data:`PER_PERSON` artists per person and run, most clearly wanted first (:data:`RULE_ORDER`), never an artist the
person is already monitoring, stopped monitoring or unfollowed, and never "Various Artists". Enrollment monitors
without following (Phase 37, decisions 1). Each enrolled artist is monitored like the person did it (``origin``
``enrollment``, no actor), with the rules' mode and profile or the person's defaults; one notification per person
and run says which.

Phase 37: :func:`preview` shows what a run would do (``GET /watch/enrollment/candidates``, the ``watch_preview`` job)
and a confirmation threshold applies: when a run would enroll more than ``watch.enrollment_confirm_over`` artists
for a person, it proposes them instead (``enrollment_proposed`` in the activity log, shown in the Discovery Inbox as
``artist_proposal``; ``services/watch/schedule.inbox_items``) and the person confirms each one there.

Phase 38 (Sonara Migration, decisions §9): imported listening never enrolls anyone. A person with imported history
(listening events with an origin, or imported play counts) is judged on their native listening only for the
listening rules, always; favorites and follows a migration brought in count only once its follow-up automation was
reviewed (``migration_jobs.followup_reviewed_at``), so a migration never starts monitoring dozens of artists on its own.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from pydantic import ValidationError
from sqlalchemy import distinct, func, select, true, union_all
from sqlalchemy.orm import Session

from sonara.core.errors import SonaraError
from sonara.models import (
    Album,
    Artist,
    CollectionHistory,
    DiscoveryFeedback,
    Favorite,
    FollowedArtist,
    Genre,
    ListeningEvent,
    Playlist,
    PlaylistEntry,
    TimeMachineMonth,
    TrackArtist,
    TrackGenre,
    User,
    UserPreferences,
    UserTrackStatistics,
)
from sonara.services.collections.base import settings
from sonara.services.watch import clock

PER_PERSON = 20
MAX_PEOPLE = 500
MIN_GENRE_TRACKS = 3
CANDIDATES = 500  # per rule
PROPOSAL_DAYS = 30  # a proposal isn't made again within this many days
SKIP_NAMES = ("various artists", "various", "va")
RULE_ORDER = ("favorites", "top_artists", "min_minutes", "min_plays", "followed", "recommendations", "playlist_ids",
              "min_albums", "genres")  # fmt: skip
ACTIONS = ("enroll", "propose", "over_limit")
_LIKED = ("like", "more")
_REFUSED = ("hide", "dislike", "not_interested", "less")


@dataclass(slots=True)
class Candidate:
    """An artist a rule points to: a library artist, or a followed artist known only by MusicBrainz id."""

    artist_id: uuid.UUID | None
    follow_id: uuid.UUID | None
    musicbrainz_artist_id: uuid.UUID | None
    name: str
    rule: str


def reason(rule: str, rules: dict[str, Any]) -> str:
    """Why a rule picked an artist, in words."""
    if rule == "favorites":
        return "You marked this artist as a favorite."
    if rule == "top_artists":
        return f"One of your {int(rules.get('top_artists') or 0)} most played artists."
    if rule == "min_minutes":
        return f"You listened to this artist for at least {int(rules.get('min_minutes') or 0)} minutes."
    if rule == "min_plays":
        return f"You played this artist at least {int(rules.get('min_plays') or 0)} times."
    if rule == "followed":
        return "You follow this artist."
    if rule == "recommendations":
        return "You liked this artist in Discover's recommendations."
    if rule == "playlist_ids":
        return "This artist is in a playlist you chose."
    if rule == "min_albums":
        return f"At least {int(rules.get('min_albums') or 0)} albums of this artist are in the library."
    return "You listen to this artist in a genre you chose."


def _listening(db: Session, user: User) -> Any:
    """Per-track plays and listening time the listening rules read: the person's statistics, or, when they have
    imported listening (mixed into their statistics, decisions §10), their native listening events alone (counted
    plays and time played), since imported history never enrolls (decisions §9)."""
    from sonara.services.migrate import automation

    if not automation.has_imported_listening(db, user.id):
        return UserTrackStatistics.__table__
    event, month = ListeningEvent, TimeMachineMonth
    single = (select(event.track_id.label("track_id"), func.count().filter(event.counted.is_(True)).label("play_count"),
                     func.coalesce(func.sum(event.played_ms), 0).label("total_listened_ms"))
              .where(event.user_id == user.id, event.origin.is_(None), event.track_id.isnot(None))
              .group_by(event.track_id))  # fmt: skip
    summed = select(month.track_id, month.plays, month.listened_ms).where(  # plays that are only left in sums
        month.user_id == user.id, month.sealed, month.source_key == "native", month.track_id.isnot(None))  # fmt: skip
    each = union_all(single, summed).subquery()
    return (select(each.c.track_id, func.sum(each.c.play_count).label("play_count"),
                   func.sum(each.c.total_listened_ms).label("total_listened_ms"))
            .group_by(each.c.track_id).subquery("native_listening"))  # fmt: skip


def _library(db: Session, user: User, rules: dict[str, Any]) -> dict[uuid.UUID, str]:
    from sonara.services.migrate import automation

    found: dict[uuid.UUID, str] = {}

    def add(ids: Any, rule: str) -> None:
        for artist_id in ids:
            if artist_id is not None:
                found.setdefault(artist_id, rule)

    primary = TrackArtist.role == "primary"
    stats: Any = _listening(db, user)
    mine = stats.c.user_id == user.id if "user_id" in stats.c else true()
    by_stats = TrackArtist.track_id == stats.c.track_id
    if rules.get("favorites"):
        favorites = select(Favorite.entity_id).where(
            Favorite.user_id == user.id, Favorite.entity_type == "artist"
        )
        imported = automation.imported_favorite(db, user.id, Favorite)
        if imported is not None:
            favorites = favorites.where(~imported)
        add(db.scalars(favorites.order_by(Favorite.created_at.desc()).limit(CANDIDATES)), "favorites")
    if rules.get("top_artists"):
        plays = func.sum(stats.c.play_count)
        add(db.scalars(select(TrackArtist.artist_id).join(stats, by_stats).where(mine, primary)
                       .group_by(TrackArtist.artist_id).having(plays > 0).order_by(plays.desc(), TrackArtist.artist_id)
                       .limit(min(int(rules["top_artists"]), CANDIDATES))), "top_artists")  # fmt: skip
    if rules.get("min_minutes"):
        listened = func.sum(stats.c.total_listened_ms)
        add(db.scalars(select(TrackArtist.artist_id).join(stats, by_stats).where(mine, primary)
                       .group_by(TrackArtist.artist_id).having(listened >= int(rules["min_minutes"]) * 60_000)
                       .order_by(listened.desc()).limit(CANDIDATES)), "min_minutes")  # fmt: skip
    if rules.get("min_plays"):
        plays = func.sum(stats.c.play_count)
        add(db.scalars(select(TrackArtist.artist_id).join(stats, by_stats).where(mine, primary)
                       .group_by(TrackArtist.artist_id).having(plays >= int(rules["min_plays"]))
                       .order_by(plays.desc()).limit(CANDIDATES)), "min_plays")  # fmt: skip
    if rules.get("followed"):
        follows = select(FollowedArtist.artist_id).where(
            FollowedArtist.user_id == user.id, FollowedArtist.followed.is_(True), FollowedArtist.artist_id.isnot(None))  # fmt: skip
        imported = automation.imported_follow(db, user.id, FollowedArtist)
        if imported is not None:
            follows = follows.where(~imported)
        add(
            db.scalars(follows.order_by(FollowedArtist.followed_at.desc().nulls_last()).limit(CANDIDATES)),
            "followed",
        )
    if rules.get("recommendations"):
        feedback = DiscoveryFeedback
        liked = select(feedback.subject_key).where(feedback.user_id == user.id, feedback.subject == "artist",
                                                   feedback.action.in_(_LIKED))  # fmt: skip
        refused = select(feedback.subject_key).where(feedback.user_id == user.id, feedback.subject == "artist",
                                                     feedback.action.in_(_REFUSED))  # fmt: skip
        add(db.scalars(select(Artist.id).where(Artist.name_normalized.in_(liked), Artist.name_normalized.not_in(refused))
                       .order_by(Artist.name_normalized).limit(CANDIDATES)), "recommendations")  # fmt: skip
    playlist_ids = [uuid.UUID(str(p)) for p in rules.get("playlist_ids") or []]
    if playlist_ids:
        add(db.scalars(select(distinct(TrackArtist.artist_id)).join(PlaylistEntry, PlaylistEntry.track_id == TrackArtist.track_id)
                       .join(Playlist, Playlist.id == PlaylistEntry.playlist_id)
                       .where(PlaylistEntry.playlist_id.in_(playlist_ids), Playlist.owner_id == user.id, primary)
                       .limit(CANDIDATES)), "playlist_ids")  # fmt: skip
    if rules.get("min_albums"):
        count = func.count(Album.id)
        add(db.scalars(select(Album.album_artist_id).group_by(Album.album_artist_id)
                       .having(count >= int(rules["min_albums"])).order_by(count.desc()).limit(CANDIDATES)), "min_albums")  # fmt: skip
    genres = [g.casefold() for g in rules.get("genres") or []]
    if genres:
        tracks = func.count(distinct(TrackArtist.track_id))
        add(db.scalars(select(TrackArtist.artist_id).join(TrackGenre, TrackGenre.track_id == TrackArtist.track_id)
                       .join(Genre, Genre.id == TrackGenre.genre_id)
                       .where(func.lower(Genre.name).in_(genres), primary).group_by(TrackArtist.artist_id)
                       .having(tracks >= MIN_GENRE_TRACKS).order_by(tracks.desc()).limit(CANDIDATES)), "genres")  # fmt: skip
    return found


def found(db: Session, user: User, rules: dict[str, Any]) -> list[Candidate]:
    """Artists the person's rules point to, most clearly wanted first, with the rule that found each: library
    artists, and (rule ``followed``) artists they follow that are known only by MusicBrainz id."""
    from sonara.services.migrate import automation

    library = _library(db, user, rules)
    out: list[Candidate] = []
    if library:
        rows = db.execute(select(Artist.id, Artist.name, Artist.musicbrainz_id).where(
            Artist.id.in_(list(library)), Artist.name_normalized.not_in(SKIP_NAMES))).all()  # fmt: skip
        known = {row.id: row for row in rows}
        out = [Candidate(artist_id=a, follow_id=None, musicbrainz_artist_id=known[a].musicbrainz_id,
                         name=known[a].name, rule=rule) for a, rule in library.items() if a in known]  # fmt: skip
    if rules.get("followed"):
        follows = select(FollowedArtist).where(
            FollowedArtist.user_id == user.id, FollowedArtist.followed.is_(True), FollowedArtist.artist_id.is_(None),
            FollowedArtist.musicbrainz_artist_id.isnot(None), FollowedArtist.name_key.not_in(SKIP_NAMES))  # fmt: skip
        imported = automation.imported_follow(db, user.id, FollowedArtist)
        if imported is not None:
            follows = follows.where(~imported)
        for row in db.scalars(
            follows.order_by(FollowedArtist.followed_at.desc().nulls_last()).limit(CANDIDATES)
        ):
            out.append(Candidate(artist_id=None, follow_id=row.id, musicbrainz_artist_id=row.musicbrainz_artist_id,
                                 name=row.name, rule="followed"))  # fmt: skip
    return sorted(out, key=lambda c: RULE_ORDER.index(c.rule))


def candidates(db: Session, user: User, rules: dict[str, Any]) -> list[tuple[uuid.UUID, str]]:
    """Library artists the person's rules point to, most clearly wanted first, with the rule that found each."""
    return [(c.artist_id, c.rule) for c in found(db, user, rules) if c.artist_id is not None]


def plan(db: Session, user: User, rules: dict[str, Any]) -> list[tuple[Candidate, str]]:
    """What a run would do for the person: each candidate they don't monitor yet (and didn't decline) with
    ``enroll``, ``propose`` (more than ``watch.enrollment_confirm_over`` would be enrolled at once) or ``over_limit``
    (beyond :data:`PER_PERSON` or the person's monitoring limit, which apply first)."""
    from sonara.services.collections import monitoring
    from sonara.services.watch import base as watch_base

    cfg = settings(db)
    monitored = monitoring.monitored_artist_ids(db, user.id)
    monitored_mb = set(db.scalars(select(FollowedArtist.musicbrainz_artist_id).where(
        FollowedArtist.user_id == user.id, FollowedArtist.monitoring != "disabled",
        FollowedArtist.musicbrainz_artist_id.isnot(None))))  # fmt: skip
    declined = monitoring.declined(db, user.id)
    eligible = [c for c in found(db, user, rules)
                if not (c.artist_id in monitored or (c.musicbrainz_artist_id is not None and c.musicbrainz_artist_id
                                                     in monitored_mb) or str(c.artist_id) in declined)]  # fmt: skip
    room = max(
        0, min(PER_PERSON, cfg.max_monitored_artists_per_user - monitoring.monitored_count(db, user.id))
    )
    within = eligible[:room]
    action = "propose" if len(within) > watch_base.settings(db).enrollment_confirm_over else "enroll"
    return [(c, action) for c in within] + [(c, "over_limit") for c in eligible[room:]]


def checked_rules(rules: dict[str, Any]) -> dict[str, Any]:
    """Enrollment rules as the person's preferences store them (ValidationFailed on bad input)."""
    from sonara.services.collections import monitoring

    try:
        return monitoring._Enrollment.model_validate(rules).model_dump(mode="json")
    except ValidationError as exc:
        raise monitoring._fields_error(exc, "rules") from exc


def preview(
    db: Session, user: User, *, rules: dict[str, Any] | None = None, limit: int = 50
) -> list[dict[str, Any]]:
    """What automatic enrollment would do for the person now, with their rules (or ``rules`` to try others),
    whether enrollment is on or not: ``[{artist_id, musicbrainz_artist_id, name, rule, reason, action}]``.
    Nothing changes."""
    from sonara.services.collections import monitoring

    chosen = (checked_rules(rules) if rules is not None
              else monitoring.enrollment_rules(monitoring.prefs(db, user.id)))  # fmt: skip
    return [{"artist_id": c.artist_id, "musicbrainz_artist_id": c.musicbrainz_artist_id, "name": c.name,
             "rule": c.rule, "reason": reason(c.rule, chosen), "action": action}
            for c, action in plan(db, user, chosen)[:max(0, limit)]]  # fmt: skip


def _key(artist_id: Any, mbid: Any) -> str | None:
    if artist_id:
        return f"artist:{artist_id}"
    return f"mb:{mbid}" if mbid else None


def _proposed(db: Session, user_id: uuid.UUID) -> set[str]:
    """The artists proposed to the person recently (not proposed again)."""
    rows = db.scalars(select(CollectionHistory.details).where(
        CollectionHistory.user_id == user_id, CollectionHistory.action == "enrollment_proposed",
        CollectionHistory.created_at >= clock.now() - timedelta(days=PROPOSAL_DAYS)))  # fmt: skip
    keys = set()
    for details in rows:
        details = details or {}
        for key in (_key(details.get("artist_id"), None), _key(None, details.get("musicbrainz_artist_id"))):
            if key:
                keys.add(key)
    return keys


def enroll_person(db: Session, user: User, rules: dict[str, Any], result: dict[str, Any]) -> list[str]:
    """Monitor the artists one person's rules point to, within their limit (or propose them, above the confirmation
    threshold). Returns the names monitored."""
    from sonara.services.collections import monitoring
    from sonara.services.watch import history as watch_history

    values: dict[str, Any] = {}
    if rules.get("mode"):
        values["mode"] = rules["mode"]
    if rules.get("profile_id"):
        values["profile_id"] = uuid.UUID(str(rules["profile_id"]))
    names: list[str] = []
    proposed = _proposed(db, user.id)
    for cand, action in plan(db, user, rules):
        details = {"artist_id": str(cand.artist_id) if cand.artist_id else None,
                   "musicbrainz_artist_id": str(cand.musicbrainz_artist_id) if cand.musicbrainz_artist_id else None,
                   "artist": cand.name, "rule": cand.rule, "reason": reason(cand.rule, rules)}  # fmt: skip
        if action == "over_limit":
            result["limited"] += 1
            break
        if action == "propose":
            keys = {_key(cand.artist_id, None), _key(None, cand.musicbrainz_artist_id)} - {None}
            if not keys & proposed:
                watch_history.record(db, "enrollment_proposed", user_id=user.id, details=details)
                result["proposed"] = result.get("proposed", 0) + 1
            continue
        try:
            with db.begin_nested():
                if cand.artist_id is not None:
                    monitoring.monitor_artist(db, user, cand.artist_id, dict(values), origin="enrollment",
                                              actor_id=None, follow=False)  # fmt: skip
                else:
                    row = db.get(FollowedArtist, cand.follow_id) if cand.follow_id else None
                    if row is None:
                        continue
                    monitoring.monitor_follow(db, user, row, dict(values), origin="enrollment", actor_id=None)
        except SonaraError:  # a limit, a profile that needs review…: tried again tomorrow
            result["failed"] += 1
            continue
        watch_history.record(db, "enrolled", user_id=user.id, details=details)
        names.append(cand.name)
    return names


def run(db: Session) -> dict[str, Any]:
    """The scheduled pass (``collections.enroll``). Returns counts."""
    from sonara.services.collections import digest, monitoring

    cfg = settings(db)
    if not cfg.enrollment_enabled:
        return {"skipped": "enrollment_disabled"}
    if not cfg.monitoring_enabled:
        return {"skipped": "monitoring_disabled"}
    result = {"people": 0, "enrolled": 0, "proposed": 0, "limited": 0, "failed": 0}
    day = clock.today_utc().isoformat()
    opted = UserPreferences.preferences["collections"]["enrollment"]["enabled"].astext == "true"
    for user_id in list(db.scalars(select(UserPreferences.user_id).where(opted).limit(MAX_PEOPLE))):
        user = db.get(User, user_id)
        if (
            user is None
            or not user.is_active
            or user.kind != "person"
            or not user.has_permission("collections.use")
        ):
            continue
        rules = monitoring.enrollment_rules(monitoring.prefs(db, user_id))
        if not rules.get("enabled") or not any(rules.get(k) for k in RULE_ORDER):
            continue
        result["people"] += 1
        before = result["proposed"]
        names = enroll_person(db, user, rules, result)
        if names:
            result["enrolled"] += len(names)
            shown = ", ".join(names[:5]) + (f" and {len(names) - 5} more" if len(names) > 5 else "")
            digest.notify(db, user.id, "monitoring_started",
                          f"Sonara started monitoring {len(names)} artist{'s' if len(names) != 1 else ''}",
                          f"Following your automatic monitoring rules: {shown}. Stop monitoring any of them from its "
                          "page; nothing is removed.", group_key=f"collections-enrolled:{day}")  # fmt: skip
        if result["proposed"] > before:
            n = result["proposed"] - before
            digest.notify(db, user.id, "monitoring_started",
                          f"Sonara suggests monitoring {n} artist{'s' if n != 1 else ''}",
                          "Your automatic monitoring rules found more artists than you asked to confirm at once. "
                          "Choose which to monitor in Watch's Discovery Inbox.",
                          group_key=f"collections-proposed:{day}")  # fmt: skip
    db.flush()
    return result
