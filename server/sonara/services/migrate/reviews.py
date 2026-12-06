"""The review center (builder MX; spec §54.40): items a person decides — unmatched or ambiguous recordings, conflicting
editions, metadata conflicts, unsupported rules, user mapping conflicts, unresolved paths, items over a cap… — fed by
every builder through :func:`add`.

:func:`add` keeps one open item per ``(source_id, kind, source_key)`` (the partial unique index
``uq_migration_review_items_open``: adding the same problem again on a later run updates the open item instead of
duplicating it), payload plain JSON (no secrets, no paths), the actions that apply. A writer offers only actions its
kind can take (:data:`KIND_ACTIONS`; anything else is a programming error), and nothing is added for a source record
whose decision a person already made (its mapping is settled), so a decision is never asked about twice. Decisions are
written to the mapping (``mappings.decide``) so later runs keep them (MX54); ownership is enforced (a personal item is
only its owner's).

**Who sees an item.** Its owner (the Sonara account the data belongs to, or the job's owner for library data).
Administrators (``migration.manage``) also see library-level items (categories that aren't personal) and the items of
accounts nobody has claimed yet (an inactive account made by a migration can't sign in to decide), never another
active person's personal items. Anyone else gets 404.

**Actions** (each item lists those that apply; ``defer`` always does). Recordings, albums and artists:

- ``confirm`` the suggested match (the mapping's destination or the payload's single ``candidate``), ``choose`` another
  one (``data.track_id``, or ``data.dest_type``/``dest_id``: ``track`` or ``external_recording`` for a recording,
  ``album``, ``artist``, or one of the person's ``followed_artist`` rows for a follow), ``correct_mapping`` (the same
  with an explicit destination; for a user mapping conflict ``data.action``/``user_id`` change the plan's user
  mapping): the mapping is confirmed through MI's ``identity.correct``, which also re-points what the source's jobs
  created. Someone who may not correct the source's shared matches (a person mapped from a server source) decides
  only for their own data: the decision goes to their own scoped mapping and applies from the next run;
- ``reject`` the suggestion, ``keep_separate`` (keep it a separate recording), ``skip`` (later runs leave it alone):
  the mapping's decision;
- ``create_wishlist``: a wishlist entry for the item's owner (``origin`` ``migration``, never acquired by itself),
  and the recording is kept separate;
- ``search``: search the library for ``data.query`` (default: the item's title and artist) with the owner's content
  restrictions; the matches go to ``payload.candidates`` and the item stays open for ``choose``.

The other kinds reach the service that owns the decision:

- ``metadata_conflict``: ``choose`` with ``data.fields: {<field>: source | current}`` (every field the item lists),
  ``confirm`` (the source's value for every field), ``skip`` (Sonara's values): MI's ``metadata.resolve_conflict``
  makes each choice a person's edit (locked), so later runs leave the field alone. The recording's mapping is never
  touched;
- ``unsupported_smart_rule``: ``confirm`` (create it with the rules that translate), ``keep_separate`` (a static
  snapshot of its tracks), ``choose`` with ``data.rules`` (a Sonara rule tree, with ``sort``, ``sort_direction``,
  ``limit_tracks``, ``limit_minutes`` beside it or inside it), validated by the smart playlist rule validator and kept
  in ``resolution_data.rules`` for ML's writer, ``skip``;
- ``playlist_conflict``: ``keep_separate`` (create it beside yours), ``choose`` with ``data.playlist_id`` (one of the
  owner's own playlists) and ``data.mode`` (``merge``, default, ``append``, or ``replace``: administrators only, with
  ``data.confirm_destructive``; the old entries are journaled for rollback), ``skip``;
- ``ambiguous_listen``: ``choose`` with ``data.event_id`` (one of the listed plays): MH's ``history.merge_events``
  merges the imported play into it; ``keep_separate`` keeps both;
- ``unsupported_quality_rule`` ``confirm``: acknowledged (the profile keeps the safe defaults; the rule stays on the
  item); ``rollback_conflict`` ``skip``: the row is kept as it is;
- ``retry``: the item is resolved and its job's failed categories run again when the job finished with errors
  (otherwise on the next run); ``defer`` (stays in the queue as deferred), ``dismiss`` (closed without a decision).

Decisions are stored against the item's source identity (its mapping, created when the item had none: entity type
from ``payload.entity_type`` or the kind, ``payload.source_user_id``, the item's ``source_key``), so later runs
and syncs see ``mappings.settled`` and leave it alone (for the kinds in ``_RETRY_KINDS`` only a ``skip`` settles
it). :func:`bulk_resolve` applies one action without per-item arguments to many items, each on its own (one failing
never undoes the others); what changes values a person should see per item (:data:`BULK_ONE_AT_A_TIME`) is decided
one at a time.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, NotFound, SonaraError, ValidationFailed
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.core.text import plain_text
from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Artist,
    ExternalRecording,
    FollowedArtist,
    ListeningEvent,
    MigrationJob,
    MigrationPlan,
    MigrationReviewItem,
    MigrationSource,
    MigrationSourceMapping,
    Playlist,
    Track,
    User,
)
from sonara.models.migrate import MAPPING_ENTITY_TYPES, REVIEW_KINDS, REVIEW_OPEN, REVIEW_STATES
from sonara.services.migrate import mappings
from sonara.services.migrate.base import Page
from sonara.services.migrate.categories import PERSONAL_CATEGORIES
from sonara.services.migrate.events import clean
from sonara.services.migrate.journal import jsonable
from sonara.services.migrate.views import REVIEW_ACTIONS, ReviewItemView, review_view

_OPEN = "state IN ('open', 'deferred')"
MAX_PAYLOAD = 16 * 1024

# What each kind can be decided with (the resolution below implements every one of them). A writer offers a subset:
# :func:`add` refuses anything else, so an offered action never answers 422 for its kind. Conditions per item are the
# writer's to check (``confirm`` only with a single suggestion, a smart playlist's ``keep_separate`` only when the
# source lists its tracks…).
KIND_ACTIONS: dict[str, tuple[str, ...]] = {
    "unmatched_recording": ("confirm", "reject", "choose", "search", "correct_mapping", "keep_separate", "skip",
                            "create_wishlist", "defer", "dismiss"),
    "incorrect_version": ("confirm", "reject", "choose", "search", "correct_mapping", "keep_separate", "skip",
                          "create_wishlist", "defer", "dismiss"),
    "duplicate_candidate": ("keep_separate", "skip", "defer", "dismiss"),
    "ambiguous_artist": ("choose", "correct_mapping", "keep_separate", "skip", "defer", "dismiss"),
    "conflicting_edition": ("confirm", "choose", "correct_mapping", "keep_separate", "skip", "defer", "dismiss"),
    "metadata_conflict": ("confirm", "choose", "skip", "defer", "dismiss"),
    "unsupported_smart_rule": ("confirm", "choose", "keep_separate", "skip", "defer", "dismiss"),
    "user_mapping_conflict": ("correct_mapping", "skip", "defer", "dismiss"),
    "unresolved_path": ("retry", "skip", "defer", "dismiss"),
    "unavailable_file": ("retry", "skip", "defer", "dismiss"),
    "ambiguous_listen": ("choose", "keep_separate", "defer", "dismiss"),
    "unsupported_quality_rule": ("confirm", "defer", "dismiss"),
    "unsupported_monitoring_rule": ("retry", "skip", "defer", "dismiss"),
    "over_limit": ("retry", "skip", "defer", "dismiss"),
    "playlist_conflict": ("keep_separate", "choose", "skip", "defer", "dismiss"),
    "rollback_conflict": ("skip", "defer", "dismiss"),
}  # fmt: skip
# kinds whose decision isn't a mapping's: a metadata choice is a person's edit of the track (the recording's own
# mapping must stay as it is), a rollback conflict keeps a row as it is
_UNMAPPED_KINDS = ("metadata_conflict", "rollback_conflict")
# kinds decided per item (several items share the mapping the writer named): the decision goes to a mapping keyed by
# the item's own source key
_ITEM_KEYED_KINDS = ("unsupported_quality_rule",)
# kinds asking something other than what the record is (a limit, a missing file): only skipping it settles them, a
# person's match for the record doesn't
_RETRY_KINDS = ("over_limit", "unresolved_path", "unavailable_file", "unsupported_monitoring_rule")


def add(db: Session, *, job: MigrationJob | None, source_id: uuid.UUID, owner_id: uuid.UUID, kind: str,
        source_key: str, category: str | None = None, payload: dict[str, Any] | None = None,
        actions: list[str] | None = None, mapping_id: uuid.UUID | None = None) -> uuid.UUID | None:  # fmt: skip
    """Put an item in the review queue (or refresh the open item for the same source, kind and key). Returns the item
    id, or None when a person already decided this source record (its mapping is settled: never asked twice).
    ``owner_id`` is who decides it: the Sonara account the data belongs to (personal items) or the job's owner."""
    if kind not in REVIEW_KINDS:
        raise ValueError(f"unknown review kind {kind!r}")
    unknown = [a for a in actions or [] if a not in REVIEW_ACTIONS]
    if unknown:
        raise ValueError(f"unknown review actions {unknown}")
    unfit = [a for a in actions or [] if a not in KIND_ACTIONS[kind]]
    if unfit:
        raise ValueError(f"{kind} items can't be decided with {unfit}")
    if "search" in (actions or []) and "choose" not in (actions or []):
        raise ValueError("search is offered only with choose (the matches are chosen from)")
    data = clean(jsonable(payload or {}))
    if len(json.dumps(data, default=str)) > MAX_PAYLOAD:
        raise ValueError("review payloads are small (at most 16 KB)")
    decided = _decision_mapping(db, source_id=source_id, kind=kind, category=category, source_key=source_key[:512],
                                payload=data, mapping_id=mapping_id)  # fmt: skip
    if mappings.skipped(decided) if kind in _RETRY_KINDS else mappings.settled(decided):
        return None
    values = {"id": uuid.uuid4(), "job_id": job.id if job is not None else None, "source_id": source_id,
              "owner_id": owner_id, "mapping_id": mapping_id, "kind": kind, "category": category,
              "source_key": source_key[:512], "state": "open", "payload": data,
              "actions": list(actions or ["skip", "defer"])}  # fmt: skip
    stmt = insert(MigrationReviewItem).values(**values)
    stmt = stmt.on_conflict_do_update(
        index_elements=["source_id", "kind", "source_key"], index_where=text(_OPEN),
        set_={"job_id": stmt.excluded.job_id, "payload": stmt.excluded.payload, "actions": stmt.excluded.actions,
              "mapping_id": func.coalesce(stmt.excluded.mapping_id, MigrationReviewItem.mapping_id),
              "category": stmt.excluded.category, "updated_at": func.now()},
    )  # fmt: skip
    item_id = db.execute(stmt.returning(MigrationReviewItem.id)).scalar()
    assert item_id is not None
    return item_id


def count_open(db: Session, *, job_id: uuid.UUID | None = None, owner_id: uuid.UUID | None = None) -> int:
    query = (
        select(func.count())
        .select_from(MigrationReviewItem)
        .where(MigrationReviewItem.state.in_(REVIEW_OPEN))
    )
    if job_id is not None:
        query = query.where(MigrationReviewItem.job_id == job_id)
    if owner_id is not None:
        query = query.where(MigrationReviewItem.owner_id == owner_id)
    return int(db.scalar(query) or 0)


# --- who sees what --------------------------------------------------------------------------------------------------

# actions that take no per-item argument, so one choice can apply to many items
BULK_ACTIONS = ("confirm", "reject", "keep_separate", "skip", "defer", "create_wishlist", "retry", "dismiss")
# bulk actions that change something a person should look at per item (the source's values over Sonara's, a smart
# playlist without some of its rules): decided one at a time
BULK_ONE_AT_A_TIME = frozenset({("metadata_conflict", "confirm"), ("unsupported_smart_rule", "confirm")})
LIST_STATES = (*REVIEW_STATES, "all")
MAX_CANDIDATES = 10
# what a decision action writes to the mapping (mappings.MAPPING_DECISIONS)
_DECISIONS = {"confirm": "confirmed", "choose": "confirmed", "correct_mapping": "confirmed", "reject": "rejected",
              "keep_separate": "separate", "skip": "skip", "create_wishlist": "separate"}  # fmt: skip
# the mapping entity an item is about, when the writer didn't say (payload.entity_type) and gave no mapping
_KIND_ENTITY = {"unmatched_recording": "track", "conflicting_edition": "album", "incorrect_version": "track",
                "metadata_conflict": "track", "duplicate_candidate": "track", "ambiguous_artist": "artist",
                "unsupported_smart_rule": "smart_playlist", "user_mapping_conflict": "user", "unresolved_path": "file",
                "unavailable_file": "file", "ambiguous_listen": "listen", "unsupported_quality_rule": "quality_profile",
                "unsupported_monitoring_rule": "monitor", "playlist_conflict": "playlist"}  # fmt: skip
_CATEGORY_ENTITY = {"playlists": "playlist", "smart_playlists": "smart_playlist", "favorites": "favorite",
                    "ratings": "rating", "follows": "follow", "history": "listen", "play_counts": "aggregate",
                    "tags": "tag", "collections": "collection", "monitoring": "monitor",
                    "quality_profiles": "quality_profile", "users": "user"}  # fmt: skip
# destinations a person may point a mapping at, and the table each one names
_DEST_MODELS: dict[str, Any] = {"track": Track, "album": Album, "artist": Artist, "user": User,
                                "external_recording": ExternalRecording, "followed_artist": FollowedArtist}  # fmt: skip
# what each mapping entity may point at (a favorite's album or artist, a follow's row among the person's followed
# artists)
_ENTITY_DESTS: dict[str, tuple[str, ...]] = {"track": ("track", "external_recording"), "album": ("album",),
                                             "artist": ("artist",), "favorite": ("album", "artist"),
                                             "follow": ("followed_artist",), "user": ("user",)}  # fmt: skip
# entities whose corrections are MI's (``identity.correct``: audited, and what the source's jobs created moves along)
_CORRECTED = ("track", "album", "artist")
PLAYLIST_MODES = ("merge", "append", "replace")
METADATA_USE = ("source", "current")


def _manage(user: User) -> bool:
    return user.has_permission("migration.manage")


def _personal(category: str | None) -> bool:
    return category in PERSONAL_CATEGORIES


def can_see(db: Session, user: User, item: MigrationReviewItem) -> bool:
    """The owner; administrators for library-level items and for accounts nobody has claimed yet."""
    if item.owner_id == user.id:
        return True
    if not _manage(user):
        return False
    if not _personal(item.category):
        return True
    owner = db.get(User, item.owner_id)
    return owner is not None and owner.kind == "person" and not owner.is_active


def get_for(db: Session, user: User, item_id: uuid.UUID) -> MigrationReviewItem:
    item = db.get(MigrationReviewItem, item_id)
    if item is None or not can_see(db, user, item):
        raise NotFound("Review item not found.")
    return item


def _visible(user: User, *, everyone: bool) -> Any:
    """The SQL condition for the items a person sees (the query joins the owner as ``User`` and the job)."""
    mine = MigrationReviewItem.owner_id == user.id
    if not _manage(user):
        return mine
    unclaimed = and_(User.is_active.is_(False), User.kind == "person")
    if everyone:
        library = or_(MigrationReviewItem.category.is_(None),
                      MigrationReviewItem.category.notin_(PERSONAL_CATEGORIES))  # fmt: skip
        return or_(mine, library, unclaimed)
    # an administrator's own queue: their items, and those of unclaimed accounts their migrations filled
    return or_(mine, and_(unclaimed, MigrationJob.owner_id == user.id))


def _states(state: str | None) -> tuple[str, ...] | None:
    if state is None:
        return REVIEW_OPEN
    if state == "all":
        return None
    if state not in REVIEW_STATES:
        raise ValidationFailed({"state": [f"one of {', '.join(LIST_STATES)}"]})
    return (state,)


def _query(user: User, *, everyone: bool) -> Any:
    return (select(MigrationReviewItem).join(User, User.id == MigrationReviewItem.owner_id)
            .outerjoin(MigrationJob, MigrationJob.id == MigrationReviewItem.job_id)
            .where(_visible(user, everyone=everyone)))  # fmt: skip


def list_items(db: Session, user: User, *, state: str | None = None, kind: str | None = None,
               job_id: uuid.UUID | None = None, source_id: uuid.UUID | None = None, everyone: bool = False,
               cursor: str | None = None, limit: int = 50) -> Page[ReviewItemView]:  # fmt: skip
    """The review queue the person may see, filtered, with a cursor. ``state``: ``open`` items and ``deferred`` ones
    when left out, one state, or ``all``. A job's own list (``job_id``) shows administrators everything of the job
    they may see."""
    if kind is not None and kind not in REVIEW_KINDS:
        raise ValidationFailed({"kind": ["unknown kind"]})
    if job_id is not None and _manage(user):
        everyone = True
    query = _query(user, everyone=everyone and _manage(user))
    states = _states(state)
    if states is not None:
        query = query.where(MigrationReviewItem.state.in_(states))
    if kind is not None:
        query = query.where(MigrationReviewItem.kind == kind)
    if job_id is not None:
        query = query.where(MigrationReviewItem.job_id == job_id)
    if source_id is not None:
        query = query.where(MigrationReviewItem.source_id == source_id)
    if cursor:
        created, last = decode_cursor(cursor, 2)
        try:
            at, last_id = datetime.fromisoformat(str(created)), uuid.UUID(str(last))
        except ValueError:
            raise ValidationFailed({"cursor": ["invalid cursor"]}) from None
        query = query.where(or_(MigrationReviewItem.created_at < at,
                                and_(MigrationReviewItem.created_at == at, MigrationReviewItem.id < last_id)))  # fmt: skip
    limit = max(1, min(limit, 200))
    rows = list(db.scalars(query.order_by(MigrationReviewItem.created_at.desc(), MigrationReviewItem.id.desc())
                           .limit(limit + 1)))  # fmt: skip
    next_cursor = None
    if len(rows) > limit:
        rows = rows[:limit]
        next_cursor = encode_cursor([rows[-1].created_at.isoformat(), str(rows[-1].id)])
    return Page(items=[review_view(r) for r in rows], next_cursor=next_cursor)


def counts(db: Session, user: User, *, everyone: bool = False) -> dict[str, Any]:
    """Open and deferred items the person sees, per kind (the overview and the queue's filters)."""
    query = (select(MigrationReviewItem.kind, MigrationReviewItem.state, func.count())
             .select_from(MigrationReviewItem).join(User, User.id == MigrationReviewItem.owner_id)
             .outerjoin(MigrationJob, MigrationJob.id == MigrationReviewItem.job_id)
             .where(_visible(user, everyone=everyone and _manage(user)), MigrationReviewItem.state.in_(REVIEW_OPEN))
             .group_by(MigrationReviewItem.kind, MigrationReviewItem.state))  # fmt: skip
    by_kind: dict[str, int] = {}
    totals = {"open": 0, "deferred": 0}
    for kind, state, n in db.execute(query).tuples():
        by_kind[kind] = by_kind.get(kind, 0) + int(n)
        totals[state] = totals.get(state, 0) + int(n)
    return {**totals, "kinds": by_kind}


# --- resolution -----------------------------------------------------------------------------------------------------


def _allowed(item: MigrationReviewItem, action: str) -> bool:
    return action == "defer" or action in (item.actions or [])


def _entity_for(kind: str, category: str | None, payload: dict[str, Any]) -> str | None:
    entity = payload.get("entity_type")
    if isinstance(entity, str) and entity in MAPPING_ENTITY_TYPES:
        return entity
    return _KIND_ENTITY.get(kind) or _CATEGORY_ENTITY.get(category or "")


def _entity(item: MigrationReviewItem) -> str | None:
    return _entity_for(item.kind, item.category, item.payload or {})


def _scope_of(payload: dict[str, Any]) -> str:
    return str(payload.get("source_user_id") or "")[:255]


def _decision_mapping(db: Session, *, source_id: uuid.UUID, kind: str, category: str | None, source_key: str,
                      payload: dict[str, Any], mapping_id: uuid.UUID | None) -> MigrationSourceMapping | None:  # fmt: skip
    """The mapping an item's decision is (or would be) written to, if it exists: the writer's, else the one keyed by
    the item's source identity, preferring the source user's own (where a person mapped from a server source keeps
    the decisions they may make only for themselves)."""
    if kind in _UNMAPPED_KINDS:
        return None
    entity = _entity_for(kind, category, payload)
    if kind in _ITEM_KEYED_KINDS:
        return mappings.get(db, source_id, entity, source_key) if entity else None
    scope = _scope_of(payload)
    found = db.get(MigrationSourceMapping, mapping_id) if mapping_id is not None else None
    if found is None and entity is not None:
        found = mappings.get(db, source_id, entity, source_key, source_user_id=scope)
        if found is None and scope:
            found = mappings.get(db, source_id, entity, source_key)
    if found is not None and scope and found.source_user_id == "":
        own = mappings.get(db, source_id, found.entity_type, found.source_entity_id, source_user_id=scope)
        if own is not None:
            return own
    return found


def _can_correct(db: Session, user: User, item: MigrationReviewItem) -> bool:
    """Whether the person may change the source's shared matches (MI's rule: the owner of a personal source, or
    ``migration.manage``)."""
    from sonara.services.migrate import identity

    source = db.get(MigrationSource, item.source_id)
    return source is not None and identity.can_correct(user, source)


def _mapping(db: Session, item: MigrationReviewItem, user: User | None = None) -> MigrationSourceMapping:
    """The mapping the item's decision goes to: its own, or one keyed by the item's source identity (created when
    missing, so the decision sticks: MX54). A person who may not change the source's shared matches decides on their
    own scoped mapping (``payload.source_user_id``), which identity resolution reads first for their data."""
    if item.kind in _UNMAPPED_KINDS:
        raise ValidationFailed({"action": ["this item can't be decided that way: dismiss or defer it"]})
    payload = item.payload or {}
    entity = _entity(item)
    scope = _scope_of(payload)
    mapping = None
    if item.kind not in _ITEM_KEYED_KINDS:
        mapping = _decision_mapping(db, source_id=item.source_id, kind=item.kind, category=item.category,
                                    source_key=item.source_key, payload=payload, mapping_id=item.mapping_id)  # fmt: skip
    elif entity is not None:
        mapping = mappings.get(db, item.source_id, entity, item.source_key)
        scope = ""
    if mapping is None:
        if entity is None:
            raise ValidationFailed({"action": ["this item can't be decided that way: dismiss or defer it"]})
        mapping = mappings.upsert(db, item.source_id, entity, item.source_key, source_user_id=scope, state="review",
                                  job_id=item.job_id)  # fmt: skip
    if user is not None and scope and mapping.source_user_id == "" and not _can_correct(db, user, item):
        mapping = mappings.upsert(db, item.source_id, mapping.entity_type, mapping.source_entity_id,
                                  source_user_id=scope, dest_type=mapping.dest_type, dest_id=mapping.dest_id,
                                  external_recording_id=mapping.external_recording_id, state=mapping.state,
                                  method=mapping.method, job_id=item.job_id)  # fmt: skip
    if item.kind not in _ITEM_KEYED_KINDS:
        item.mapping_id = mapping.id
    return mapping


def _uuid(value: Any, name: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        raise ValidationFailed({f"data.{name}": ["an id"]}) from None


def _candidate(payload: dict[str, Any]) -> tuple[str, uuid.UUID] | None:
    """The single suggestion a writer put in the payload (``candidate``, or one entry in ``candidates``)."""
    raw = payload.get("candidate")
    if raw is None:
        listed = payload.get("candidates")
        raw = listed[0] if isinstance(listed, list) and len(listed) == 1 else None
    if not isinstance(raw, dict):
        return None
    dest_type = raw.get("dest_type") or ("track" if raw.get("track_id") else None)
    dest_id = raw.get("dest_id") or raw.get("track_id")
    if not isinstance(dest_type, str) or dest_id is None:
        return None
    try:
        return dest_type, uuid.UUID(str(dest_id))
    except ValueError:
        return None


def _requested(data: dict[str, Any]) -> tuple[str, uuid.UUID] | None:
    if data.get("track_id") is not None:
        return "track", _uuid(data["track_id"], "track_id")
    if data.get("dest_id") is not None or data.get("dest_type") is not None:
        dest_type = data.get("dest_type")
        if not isinstance(dest_type, str) or not dest_type:
            raise ValidationFailed({"data.dest_type": ["required"]})
        return dest_type, _uuid(data.get("dest_id"), "dest_id")
    return None


def _check_dest(db: Session, item: MigrationReviewItem, mapping: MigrationSourceMapping, dest_type: str,
                dest_id: uuid.UUID) -> None:  # fmt: skip
    """The destination fits the mapping and exists (a recording one the item's owner may see, a followed artist one
    of theirs)."""
    allowed = _ENTITY_DESTS.get(mapping.entity_type, ())
    if dest_type not in allowed:
        raise ValidationFailed({"data.dest_type": [f"one of {', '.join(allowed)}" if allowed else
                                                   "this item doesn't point at anything: use another action"]})  # fmt: skip
    model = _DEST_MODELS[dest_type]
    if model is Track:
        owner = db.get(User, item.owner_id)
        from sonara.services import restrictions

        found: Any = None
        if owner is not None:
            with restrictions.scoped(db, owner):
                found = db.scalar(select(Track.id).where(Track.id == dest_id))
        if found is None:
            raise ValidationFailed({"data.track_id": ["no such recording in the library"]})
        return
    row = db.get(model, dest_id)
    if (row is None or (model is User and row.kind != "person")
            or (model is FollowedArtist and row.user_id != item.owner_id)):  # fmt: skip
        raise ValidationFailed({"data.dest_id": ["not found"]})


def _point(db: Session, user: User, item: MigrationReviewItem, mapping: MigrationSourceMapping, dest_type: str,
           dest_id: uuid.UUID) -> bool:  # fmt: skip
    """Confirm a mapping at a destination. Recordings, albums and artists go through MI's correction (audited; a
    recording's correction also re-points what the source's jobs created) when the person may correct the source;
    otherwise (and for other entities) the decision is kept on the mapping and applies from the next run. Returns
    whether rows were re-pointed."""
    if mapping.entity_type in _CORRECTED and _can_correct(db, user, item):
        from sonara.services.migrate import identity

        identity.correct(db, mapping, dest_type=dest_type, dest_id=dest_id, by=user)
        return mapping.entity_type == "track" and dest_type == "track"
    if dest_type == "external_recording":
        mappings.decide(db, mapping, "confirmed", by=user, external_recording_id=dest_id)
        mapping.dest_type, mapping.dest_id = None, None
    else:
        mappings.decide(db, mapping, "confirmed", by=user, dest_type=dest_type, dest_id=dest_id)
    return False


def _confirm(db: Session, user: User, item: MigrationReviewItem, data: dict[str, Any], *,
             explicit: bool) -> dict[str, Any]:  # fmt: skip
    mapping = _mapping(db, item, user)
    dest = _requested(data)
    if dest is None and explicit:
        what = {"album": "an album", "artist": "an artist", "follow": "an artist", "favorite": "an artist or album",
                "user": "an account"}.get(mapping.entity_type, "a recording")  # fmt: skip
        raise ValidationFailed({"data.dest_id" if mapping.entity_type != "track" else "data.track_id":
                                [f"choose {what}"]})  # fmt: skip
    if dest is None and mapping.dest_type and mapping.dest_id:
        dest = (mapping.dest_type, mapping.dest_id)
    if dest is None:
        dest = _candidate(item.payload or {})
    if dest is None:
        raise ValidationFailed({"action": ["there is no suggestion to confirm: choose one instead"]})
    _check_dest(db, item, mapping, *dest)
    repointed = _point(db, user, item, mapping, *dest)
    return {"dest_type": dest[0], "dest_id": str(dest[1]), "repointed": repointed}


def _correct_user(db: Session, user: User, item: MigrationReviewItem, data: dict[str, Any]) -> dict[str, Any]:
    """A user mapping conflict: change the plan's user mapping (administrators) and keep the decision."""
    from sonara.services.migrate import plans

    if not _manage(user):
        raise NotFound("Review item not found.")
    job = db.get(MigrationJob, item.job_id) if item.job_id else None
    plan = db.get(MigrationPlan, job.plan_id) if job is not None and job.plan_id else None
    if plan is None:
        raise Conflict("The plan this item came from was removed.", details={"reason": "no_plan"})
    action = data.get("action")
    user_id = _uuid(data["user_id"], "user_id") if data.get("user_id") else None
    payload = item.payload or {}
    row = plans.set_user_mapping(db, user, plan, source_user_id=item.source_key, action=str(action or ""),
                                 user_id=user_id, source_user_name=str(payload.get("name") or "") or None)  # fmt: skip
    mapping = _mapping(db, item)
    if row.action == "exclude":
        mappings.decide(db, mapping, "skip", by=user, note="excluded in the plan")
    elif row.user_id is not None:
        mappings.decide(db, mapping, "confirmed", by=user, dest_type="user", dest_id=row.user_id)
    return {"action": row.action, "user_id": str(row.user_id) if row.user_id else None,
            "applies": "next run" if row.user_id is None else "now"}  # fmt: skip


def _metadata(db: Session, user: User, item: MigrationReviewItem, action: str, data: dict[str, Any]
              ) -> dict[str, Any]:  # fmt: skip
    """A metadata conflict: each field becomes the source's value or stays Sonara's, as a person's edit through MI's
    ``metadata.resolve_conflict`` (locked, so later runs leave it alone). The recording's mapping isn't touched."""
    from sonara.services.migrate import metadata

    if not (_manage(user) or user.has_permission("metadata.edit")):
        raise Forbidden("Choosing metadata values needs permission to edit metadata.")
    payload = item.payload or {}
    raw_fields = payload.get("fields")
    fields: dict[str, Any] = raw_fields if isinstance(raw_fields, dict) else {}
    if not fields:
        raise ValidationFailed({"action": ["this item lists no fields: dismiss it"]})
    if action == "confirm":
        choices = dict.fromkeys(fields, "source")
    elif action == "skip":
        choices = dict.fromkeys(fields, "current")
    else:
        wanted = data.get("fields")
        if not isinstance(wanted, dict) and isinstance(data.get("field"), str):
            wanted = {data["field"]: data.get("use", "source")}
        if not isinstance(wanted, dict) or not wanted:
            raise ValidationFailed({"data.fields": ["choose source or current for each field"]})
        unknown = [str(k) for k in wanted if k not in fields]
        if unknown:
            raise ValidationFailed({"data.fields": [f"not in this item: {', '.join(unknown[:5])}"]})
        bad = [str(k) for k, v in wanted.items() if v not in METADATA_USE]
        if bad:
            raise ValidationFailed({"data.fields": [f"source or current for {', '.join(bad[:5])}"]})
        missing = [k for k in fields if k not in wanted]
        if missing:
            raise ValidationFailed(
                {"data.fields": [f"choose for every field (also {', '.join(missing[:5])})"]}
            )
        choices = {k: str(v) for k, v in wanted.items()}
    track_id = _uuid(payload.get("track_id"), "track_id")
    values = {name: fields[name].get("source") for name, use in choices.items()
              if use == "source" and isinstance(fields[name], dict)}  # fmt: skip
    keep = [name for name, use in choices.items() if use == "current"]
    try:
        metadata.resolve_conflicts(db, user, track_id, values, keep=keep)
    except NotFound:
        raise Conflict("The recording isn't in the library any more.", details={"reason": "gone"}) from None
    return {"fields": choices}


def _smart(
    db: Session, user: User, item: MigrationReviewItem, action: str, data: dict[str, Any]
) -> dict[str, Any]:
    """An unsupported smart playlist rule: ``confirm`` creates it with the rules that translate, ``keep_separate`` as
    a snapshot of its tracks, ``choose`` with replacement rules (validated now; ML's writer reads them from
    ``resolution_data.rules`` on the next run)."""
    payload = item.payload or {}
    mapping = _mapping(db, item, user)
    if action == "confirm":
        if payload.get("can_create_without") is False:
            raise ValidationFailed(
                {"action": ["none of its rules translate: choose rules or keep it as a snapshot"]}
            )
        mappings.decide(db, mapping, "confirmed", by=user, note="without the rules that don't translate")
        _smart_choice(mapping, "without")
        return {"create": "without_untranslated", "applies": "next run"}
    if action == "keep_separate":
        if payload.get("can_snapshot") is False:
            raise ValidationFailed(
                {"action": ["the source doesn't list its tracks, so there's no snapshot to keep"]}
            )
        mappings.decide(db, mapping, "separate", by=user, note="kept as a snapshot")
        _smart_choice(mapping, "snapshot")
        return {"create": "snapshot", "applies": "next run"}
    config = _smart_config(db, data)
    mappings.decide(db, mapping, "confirmed", by=user, note="replacement rules")
    _smart_choice(mapping, "rules")
    return {"rules": config, "applies": "next run"}


def _smart_choice(mapping: MigrationSourceMapping, choice: str) -> None:
    """Which rule choice a person made (``smart.rule_decision`` reads it: a later "keep separate" on a same-named
    playlist, which shares the mapping, doesn't undo it)."""
    mapping.details = {**(mapping.details or {}), "review_choice": choice}


def _smart_config(db: Session, data: dict[str, Any]) -> dict[str, Any]:
    """Replacement rules from ``data`` (``{rules, sort?, …}``, or the same object under ``rules``), validated by the
    rule validator the smart playlist editor uses."""
    from sonara.services.discovery import smart as smart_service

    raw = data.get("rules")
    if isinstance(raw, dict) and isinstance(raw.get("rules"), dict):
        options, tree = raw, raw["rules"]
    else:
        options, tree = data, raw
    if not isinstance(tree, dict):
        raise ValidationFailed({"data.rules": ["a rule group: { match, rules }"]})

    def limit(name: str) -> int | None:
        value = options.get(name)
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValidationFailed({f"data.{name}": ["a whole number"]})
        return value

    config = smart_service.validate_config(db, rules=tree, sort=str(options.get("sort") or "added"),
                                           sort_direction=str(options.get("sort_direction") or "desc"),
                                           limit_tracks=limit("limit_tracks"), limit_minutes=limit("limit_minutes"))  # fmt: skip
    return {"rules": config.rules, "sort": config.sort, "sort_direction": config.sort_direction,
            "limit_tracks": config.limit_tracks, "limit_minutes": config.limit_minutes}  # fmt: skip


def _playlist(db: Session, user: User, item: MigrationReviewItem, data: dict[str, Any]) -> dict[str, Any]:
    """A playlist conflict decided by choosing one of the owner's own playlists to bring the source's entries into
    (``merge``, ``append``, or ``replace``: destructive, so only an administrator, confirming it). ML's writer applies
    it on the next run and keeps that playlist up to date afterwards."""
    from sonara.services import playlists as playlist_service

    payload = item.payload or {}
    if payload.get("smart"):
        raise ValidationFailed({"action": ["smart playlists are never merged into another playlist"]})
    raw = data.get("playlist_id")
    if raw is None and data.get("dest_type") in (None, "playlist"):
        raw = data.get("dest_id")
    if raw is None:
        raise ValidationFailed({"data.playlist_id": ["choose one of the playlists"]})
    playlist_id = _uuid(raw, "playlist_id")
    mode = str(data.get("mode") or "merge")
    if mode not in PLAYLIST_MODES:
        raise ValidationFailed({"data.mode": [f"one of {', '.join(PLAYLIST_MODES)}"]})
    playlist = db.get(Playlist, playlist_id)
    if (
        playlist is None
        or playlist.owner_id != item.owner_id
        or playlist.kind not in playlist_service.MANUAL_KINDS
    ):
        raise ValidationFailed({"data.playlist_id": ["one of the playlists of the person this is for"]})
    if mode == "replace":
        if not _manage(user):
            raise Forbidden("Only an administrator can replace a playlist's entries.")
        if data.get("confirm_destructive") is not True:
            raise ValidationFailed({"data.confirm_destructive": ["confirm replacing the playlist's entries"]})
    mapping = _mapping(db, item, user)
    mappings.decide(db, mapping, "confirmed", by=user, dest_type="playlist", dest_id=playlist.id, note=mode)
    mapping.details = {**(mapping.details or {}), "review_mode": mode}
    db.flush()
    return {"playlist_id": str(playlist.id), "mode": mode, "applies": "next run"}


def _merge_listen(db: Session, user: User, item: MigrationReviewItem, data: dict[str, Any]) -> dict[str, Any]:
    """An ambiguous play decided as the same play as one of the listed candidates: MH's ``history.merge_events``
    moves its provenance over and removes the duplicate (statistics follow)."""
    from sonara.services.migrate import history

    payload = item.payload or {}
    into = _uuid(
        data.get("event_id") if data.get("event_id") is not None else data.get("dest_id"), "event_id"
    )
    listed = {str(c.get("event_id")) for c in payload.get("candidates") or [] if isinstance(c, dict)}
    if str(into) not in listed:
        raise ValidationFailed({"data.event_id": ["one of the plays listed"]})
    event_id = _uuid(payload.get("event_id"), "event_id")
    event = db.get(ListeningEvent, event_id)
    if event is None or event.user_id != item.owner_id:
        raise Conflict("The imported play isn't there any more.", details={"reason": "gone"})
    try:
        history.merge_events(db, event_id, into)
    except ValueError:
        raise Conflict("Those plays can't be merged.", details={"reason": "not_mergeable"}) from None
    mapping = _mapping(db, item, user)
    mappings.decide(
        db, mapping, "confirmed", by=user, dest_type="listening_event", dest_id=into, note="merged"
    )
    return {"merged_into": str(into)}


def _acknowledge(db: Session, user: User, item: MigrationReviewItem) -> dict[str, Any]:
    """An unsupported quality rule acknowledged: the profile keeps Sonara's safe defaults, the rule stays visible on
    the item, and later runs don't ask about it again."""
    mappings.decide(db, _mapping(db, item, user), "confirmed", by=user, note="acknowledged")
    return {"acknowledged": True}


def _wishlist(db: Session, item: MigrationReviewItem) -> dict[str, Any]:
    from sonara.services.external_discovery import wishlist

    payload = item.payload or {}
    title = str(payload.get("title") or "").strip()
    raw = payload.get("artists") or payload.get("artist") or []
    artists = [str(a) for a in (raw if isinstance(raw, list) else [raw]) if str(a).strip()]
    if not title or not artists:
        raise ValidationFailed({"action": ["the source didn't name a title and an artist for this item"]})
    owner = db.get(User, item.owner_id)
    if owner is None:
        raise NotFound("Review item not found.")
    duration = payload.get("duration_ms")
    entry = wishlist.add(db, owner, title=title, artists=artists, album=str(payload.get("album") or "") or None,
                         origin="migration", isrc=str(payload.get("isrc") or "")[:15] or None,
                         duration_ms=int(duration) if isinstance(duration, int | float) else None)  # fmt: skip
    return {"wishlist_item_id": str(entry.id)}


def _search(db: Session, item: MigrationReviewItem, data: dict[str, Any]) -> dict[str, Any]:
    from sonara.services import restrictions
    from sonara.services.library.browse import search

    payload = item.payload or {}
    query = plain_text(str(data.get("query") or ""), 200)
    if not query:
        artist = payload.get("artist") or (payload.get("artists") or [None])[0]
        query = plain_text(" ".join(str(p) for p in (payload.get("title"), artist) if p), 200)
    if not query:
        raise ValidationFailed({"data.query": ["what to search for"]})
    owner = db.get(User, item.owner_id)
    if owner is None:
        raise NotFound("Review item not found.")
    with restrictions.scoped(db, owner):
        found = search(db, query, limit=MAX_CANDIDATES).tracks
    candidates = [{"dest_type": "track", "dest_id": str(t.id), "title": t.title,
                   "artists": [a.name for a in t.display_artists][:5],
                   "album": t.album.title if t.album is not None else None, "duration_ms": t.duration_ms}
                  for t in found]  # fmt: skip
    item.payload = jsonable({**payload, "candidates": candidates, "searched_for": query})
    return {"query": query, "found": len(candidates)}


def _retry(db: Session, user: User, job_ids: set[uuid.UUID]) -> dict[str, str]:
    """Run the failed categories of each job again (once per job); what can't be retried now runs on the next run."""
    from sonara.services.migrate import engine

    outcome: dict[str, str] = {}
    for job_id in job_ids:
        job = db.get(MigrationJob, job_id)
        if job is None or not engine.can_see(user, job):
            outcome[str(job_id)] = "next_run"
            continue
        try:
            with db.begin_nested():
                engine.retry(db, job, user)
            outcome[str(job_id)] = "queued"
        except SonaraError:
            outcome[str(job_id)] = "next_run"
    return outcome


def _apply(
    db: Session, user: User, item: MigrationReviewItem, action: str, data: dict[str, Any]
) -> dict[str, Any]:
    """Apply one action to one item (no commit). Returns what the decision did (``resolution_data``). Kinds whose
    decision belongs to another service go there first; the rest are mapping decisions."""
    kind = item.kind
    if action in ("defer", "dismiss", "retry"):
        return {}
    if kind == "metadata_conflict" and action in ("confirm", "choose", "skip"):
        return _metadata(db, user, item, action, data)
    if kind == "rollback_conflict" and action == "skip":
        return {"kept": True}
    if kind == "unsupported_smart_rule" and action in ("confirm", "choose", "keep_separate"):
        return _smart(db, user, item, action, data)
    if kind == "unsupported_quality_rule" and action == "confirm":
        return _acknowledge(db, user, item)
    if kind == "playlist_conflict" and action == "choose":
        return _playlist(db, user, item, data)
    if kind == "ambiguous_listen" and action == "choose":
        return _merge_listen(db, user, item, data)
    if action in ("confirm", "choose"):
        return _confirm(db, user, item, data, explicit=action == "choose")
    if action == "correct_mapping":
        if kind == "user_mapping_conflict":
            return _correct_user(db, user, item, data)
        if _requested(data) is None:
            raise ValidationFailed({"data.dest_id": ["choose what it should point to"]})
        return _confirm(db, user, item, data, explicit=True)
    if action in ("reject", "keep_separate", "skip"):
        mappings.decide(db, _mapping(db, item, user), _DECISIONS[action], by=user,
                        note=plain_text(str(data.get("note") or ""), 300) or None)  # fmt: skip
        return {}
    if action == "create_wishlist":
        done = _wishlist(db, item)
        mappings.decide(db, _mapping(db, item, user), "separate", by=user, note="added to the wishlist")
        return done
    if action == "search":
        return _search(db, item, data)
    raise ValidationFailed({"action": ["unknown action"]})


def _settle(item: MigrationReviewItem, user: User, action: str, done: dict[str, Any]) -> None:
    if action == "search":
        return  # the item stays open with its candidates
    now = utcnow()
    item.resolution = action
    item.resolution_data = jsonable(done) if done else None
    if action == "defer":
        item.state, item.resolved_at, item.resolved_by_id = "deferred", None, None
        return
    item.state = "dismissed" if action == "dismiss" else "resolved"
    item.resolved_at, item.resolved_by_id = now, user.id


def _changed(db: Session, items: list[MigrationReviewItem]) -> None:
    from sonara.services.migrate import events

    seen: set[tuple[uuid.UUID, uuid.UUID | None]] = set()
    for item in items:
        key = (item.owner_id, item.job_id)
        if key in seen:
            continue
        seen.add(key)
        count = count_open(db, job_id=item.job_id) if item.job_id else count_open(db, owner_id=item.owner_id)
        events.review_changed(db, item.owner_id, job_id=item.job_id, count=count)


def resolve(db: Session, user: User, item_id: uuid.UUID, action: str, data: dict[str, Any] | None = None
            ) -> ReviewItemView:  # fmt: skip
    """Apply one action to an item (writes the decision to its mapping: sticky across runs)."""
    if action not in REVIEW_ACTIONS:
        raise ValidationFailed({"action": ["unknown action"]})
    item = get_for(db, user, item_id)
    if item.state not in REVIEW_OPEN:
        raise Conflict("This item was already decided.", details={"state": item.state, "reason": "decided"})
    if not _allowed(item, action):
        raise ValidationFailed({"action": ["not available for this item"]})
    data = dict(data or {})
    done = _apply(db, user, item, action, data)
    if action == "retry" and item.job_id is not None:
        done = {"retry": _retry(db, user, {item.job_id}).get(str(item.job_id), "next_run")}
    _settle(item, user, action, done)
    db.flush()
    _changed(db, [item])
    return review_view(item)


def bulk_resolve(db: Session, user: User, item_ids: list[uuid.UUID], action: str,
                 data: dict[str, Any] | None = None) -> dict[str, Any]:  # fmt: skip
    """Apply one action to compatible items: ``{resolved, skipped: [{id, reason}]}``. Only actions without a choice
    per item (``BULK_ACTIONS``), and nothing chosen for one item applies to all (only ``data.note`` is kept); each item
    is decided on its own, so one that can't be never undoes the others. What changes values a person would want to
    see first (a metadata conflict's source values, a smart playlist without some of its rules) is decided one at a
    time."""
    if action not in BULK_ACTIONS:
        raise ValidationFailed(
            {"action": ["this action needs a choice for each item: decide them one at a time"]}
        )
    data = {"note": data["note"]} if data and data.get("note") else {}
    resolved: list[MigrationReviewItem] = []
    skipped: list[dict[str, Any]] = []
    retry_jobs: set[uuid.UUID] = set()
    for item_id in dict.fromkeys(item_ids):
        item = db.get(MigrationReviewItem, item_id)
        if item is None or not can_see(db, user, item):
            skipped.append({"id": item_id, "reason": "Not found."})
            continue
        if item.state not in REVIEW_OPEN:
            skipped.append({"id": item_id, "reason": "Already decided."})
            continue
        if not _allowed(item, action):
            skipped.append({"id": item_id, "reason": "This action isn't available for this item."})
            continue
        if (item.kind, action) in BULK_ONE_AT_A_TIME:
            skipped.append({"id": item_id, "reason": "Decide this one on its own."})
            continue
        try:
            with db.begin_nested():
                done = _apply(db, user, item, action, data)
                _settle(item, user, action, done)
                db.flush()
        except SonaraError as exc:
            db.refresh(item)
            skipped.append({"id": item_id, "reason": exc.message})
            continue
        if action == "retry" and item.job_id is not None:
            retry_jobs.add(item.job_id)
        resolved.append(item)
    if retry_jobs:
        outcome = _retry(db, user, retry_jobs)
        for item in resolved:
            if item.job_id in retry_jobs:
                item.resolution_data = {"retry": outcome.get(str(item.job_id), "next_run")}
        db.flush()
    _changed(db, resolved)
    return {"resolved": len(resolved), "skipped": skipped}


__all__ = ["BULK_ACTIONS", "BULK_ONE_AT_A_TIME", "KIND_ACTIONS", "LIST_STATES", "MAX_PAYLOAD", "METADATA_USE", "PLAYLIST_MODES", "add", "bulk_resolve", "can_see", "count_open", "counts",
           "get_for", "list_items", "resolve"]  # fmt: skip
