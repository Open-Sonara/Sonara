"""In-instance shares (decisions §13). The foundation made the subject registry; BP (personal) builds sharing on it.

**Subjects.** ``register_subject(kind, fn)``: ``fn(db, user, subject_id, redactions) -> dict`` returns the person's
own subject as a snapshot, redacted (NotFound for another person's). Kinds are ``registry.SHARE_SUBJECT_KINDS`` (BM
``mix_snapshot``/``on_this_day``, BR ``artist_journey``, BE ``era``/``comparison``, BV ``rewind``, BP ``memory``).
A snapshot names its subject in ``title`` and refers to library tracks with ``track_id`` (a dict with ``track_id`` and
its ``title``/``artist``/``album``, or an ``items.Item.out()`` dict whose ``track`` has an ``id``), albums with
``album_id`` and artists with ``artist_id`` (or a nested ``album``/``artist`` object with an ``id``, as Rewind's cards
do), so recipients see them through their own restrictions.

**Redactions** (true = removed; all true unless the person turns one off): ``exact_timestamps`` (dates and times
read as months), ``notes`` (personal notes), ``chapter_names`` (life chapter names read "A life chapter"),
``source_names`` (imported source names), ``device_labels``, ``durations`` (listening times and track lengths).
Builders apply them; :func:`enforce` then applies them once more over the whole snapshot by key (see its docstring),
so every subject honours the switches the same way.

**Sharing.** :func:`preview` builds exactly the snapshot :func:`create` stores (frozen; nothing live is read later).
Recipients are people (``kind`` person, active, with ``library.stream``) or a role of this instance; demo guests
neither share (``public_sharing``) nor receive. :func:`revoke` ends access at once and drops the stored snapshot.
Recipients read shares through :func:`shared_with_me` and :func:`view`, which applies *their* restrictions: a track,
album or artist hidden from them is shown as "a recording you can't access", without its name, and so is a song
(``composition_id``, like Rewind's composition cards) none of whose recordings they can see. An era Time Machine
titled after its top artist ("<artist> era") carries that name into the titles: the era's, a period's label, a Rewind's
or a soundtrack's name, the share's title. Those titles are stored with the share (``named_artists``,
:func:`named_artists`), and a recipient who can't see the artist reads "an artist's era" in their place and never gets
the list. A title the person typed (the era's, a memory's, the share's) is their own text and stays. Shares are never
reachable through public routes, widgets or API keys. While ``timemachine.allow_sharing`` is off nobody can share or
open a share (owners still list and revoke theirs).
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Any, NamedTuple

from fastapi.encoders import jsonable_encoder
from sqlalchemy import func, or_, select, tuple_, update
from sqlalchemy.orm import Session

from sonara.core.errors import Forbidden, NotFound, ValidationFailed
from sonara.core.sql import in_values
from sonara.core.timeutil import utc_iso, utcnow
from sonara.models import (
    Album,
    Artist,
    RecordingRelationship,
    Role,
    TimeMachineEra,
    TimeMachineShare,
    Track,
    User,
)
from sonara.services import audit, restrictions
from sonara.services.timemachine import registry

REDACTIONS = ("exact_timestamps", "notes", "chapter_names", "source_names", "device_labels", "durations")

SubjectBuilder = Callable[[Session, User, "uuid.UUID | None", dict[str, bool]], dict[str, Any]]
_subjects: dict[str, SubjectBuilder] = {}

CHAPTER_LABEL = "A life chapter"
HIDDEN_LABELS = {"track": "A recording you can't access", "album": "An album you can't access",
                 "artist": "An artist you can't access", "composition": "A song you can't access"}  # fmt: skip
UNNAMED_ERA = "an artist's era"
MAX_NAMED_ARTISTS = 50
DEFAULT_TITLES = {
    "mix_snapshot": "A historical soundtrack",
    "era": "A listening era",
    "memory": "A memory",
    "artist_journey": "An artist journey",
    "comparison": "A taste comparison",
    "rewind": "A historical Rewind",
    "on_this_day": "On This Day",
}
MAX_SNAPSHOT_BYTES = 1_000_000
MAX_ACTIVE_SHARES = 200
MAX_RECIPIENTS = 20
SHARING_OFF = "Sharing from Time Machine is turned off on this server."

__all__ = [
    "CHAPTER_LABEL",
    "REDACTIONS",
    "SubjectBuilder",
    "create",
    "enforce",
    "get_mine",
    "list_mine",
    "normalize",
    "owner_out",
    "preview",
    "recipient_out",
    "redact_day",
    "redact_time",
    "register_subject",
    "registered",
    "revoke",
    "revoke_subject",
    "shared_with_me",
    "sharing_on",
    "subject",
    "view",
]


def register_subject(kind: str, fn: SubjectBuilder) -> None:
    """Register the snapshot builder of a share subject kind (one per kind)."""
    if kind not in registry.SHARE_SUBJECT_KINDS:
        raise ValueError(f"unknown Time Machine share subject {kind!r}")
    _subjects[kind] = fn


def subject(kind: str) -> SubjectBuilder | None:
    """The builder registered for ``kind`` (None when its owner isn't there)."""
    from sonara.services.timemachine import jobs

    jobs.load_modules()
    return _subjects.get(kind)


def registered() -> list[str]:
    """The subject kinds that can be shared right now."""
    from sonara.services.timemachine import jobs

    jobs.load_modules()
    return [k for k in registry.SHARE_SUBJECT_KINDS if k in _subjects]


# --- redactions -----------------------------------------------------------------------------------------------------

_DAY = re.compile(r"^(\d{4}-\d{2})-\d{2}$")
_INSTANT = re.compile(r"^(\d{4}-\d{2})-\d{2}[T ]\d{2}:\d{2}")
_DAY_TEXT = re.compile(
    r"\b\d{1,2} (January|February|March|April|May|June|July|August|September|October|November|December) (\d{4})\b"
)
_SPEC_DAY = re.compile(r"(\d{4}-\d{2})-\d{2}")
_DURATION_KEYS = frozenset({"duration_ms", "listened_ms", "played_ms", "listening_ms", "listening_time_ms",
                            "listened_minutes", "minutes_listened"})  # fmt: skip
_DEVICE_KEYS = frozenset({"device", "devices", "device_label", "device_labels", "device_name"})
_SOURCE_KEYS = frozenset({"source", "sources", "source_name", "source_names", "source_key", "source_keys",
                          "provenance"})  # fmt: skip
_NOTE_KEYS = frozenset({"note", "notes"})
_CHAPTER_KEYS = frozenset({"chapter_title", "chapter_name", "chapter_label"})
_NEVER = frozenset({"stream_url", "media_key", "rel_path", "path"})  # file access is never shared


def normalize(redactions: dict[str, Any] | None) -> dict[str, bool]:
    """Every switch, true unless turned off. ValidationFailed for unknown switches."""
    given = dict(redactions or {})
    unknown = sorted(set(given) - set(REDACTIONS))
    if unknown:
        raise ValidationFailed(
            {"redactions": [f"unknown: {', '.join(unknown)}; known: {', '.join(REDACTIONS)}"]}
        )
    return {name: bool(given.get(name, True)) for name in REDACTIONS}


def redact_day(value: Any, redactions: dict[str, bool]) -> str | None:
    """A day (``YYYY-MM-DD`` or a date) as shared: its month (``YYYY-MM``) when exact timestamps are removed."""
    if value is None:
        return None
    text = value.isoformat() if hasattr(value, "isoformat") else str(value)
    if redactions.get("exact_timestamps"):
        match = _DAY.match(text[:10]) if len(text) >= 10 else None
        return match.group(1) if match else text[:7]
    return text


def redact_time(value: datetime | str | None, redactions: dict[str, bool]) -> str | None:
    """An instant as shared: ISO-8601, or its month when exact timestamps are removed."""
    if value is None:
        return None
    text = utc_iso(value) if isinstance(value, datetime) else str(value)
    return text[:7] if redactions.get("exact_timestamps") else text


def _is_chapter(node: dict[str, Any]) -> bool:
    if any(node.get(k) == "chapter" for k in ("kind", "ref_kind", "subject_kind")):
        return True
    spec = node.get("spec") or node.get("period")
    return isinstance(spec, str) and spec.startswith("chapter:")


def _walk(value: Any, redactions: dict[str, bool], key: str = "") -> Any:
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        chapter = redactions["chapter_names"] and _is_chapter(value)
        for k, v in value.items():
            name = str(k)
            if name in _NEVER or (redactions["durations"] and name in _DURATION_KEYS) \
                    or (redactions["device_labels"] and name in _DEVICE_KEYS) \
                    or (redactions["source_names"] and name in _SOURCE_KEYS) \
                    or (redactions["notes"] and name in _NOTE_KEYS):  # fmt: skip
                continue
            if redactions["chapter_names"] and (name in _CHAPTER_KEYS or (chapter and name in ("title", "label",
                                                                                                 "name"))):  # fmt: skip
                out[name] = CHAPTER_LABEL if v else v
                continue
            out[name] = _walk(v, redactions, name)
        return out
    if isinstance(value, list):
        return [_walk(v, redactions, key) for v in value]
    if isinstance(value, str) and redactions["exact_timestamps"]:
        match = _DAY.match(value) or _INSTANT.match(value)
        if match:  # a day or an instant, under any key
            return match.group(1)
        if key in ("label", "subtitle"):
            return _DAY_TEXT.sub(r"\1 \2", value)
        if key == "spec":
            return _SPEC_DAY.sub(r"\1", value)
    return value


def enforce(snapshot: dict[str, Any], redactions: dict[str, bool]) -> dict[str, Any]:
    """The switches applied once more over a whole snapshot, by key: with ``exact_timestamps``, every value that is
    an ISO day or instant becomes ``YYYY-MM``, "12 June 2017" in labels becomes "June 2017" and the days of
    ``spec`` values go; ``durations`` drops ``duration_ms``,
    ``listened_ms``, ``played_ms`` and the like; ``device_labels`` drops ``device``/``device_label``…;
    ``source_names`` drops ``source``/``sources``…; ``notes`` drops ``note``/``notes``; ``chapter_names`` renames
    the ``title``/``label``/``name`` of chapter objects (``kind: "chapter"``, a ``chapter:`` period) to "A life
    chapter". ``stream_url``, ``media_key`` and paths are always dropped."""
    encoded = jsonable_encoder(snapshot)
    if not isinstance(encoded, dict):
        raise ValueError("a share snapshot is a JSON object")
    walked = _walk(encoded, redactions)
    assert isinstance(walked, dict)
    return walked


# --- previews and shares --------------------------------------------------------------------------------------------


def _sharing_on(db: Session) -> bool:
    from sonara.services.timemachine import config

    return config.settings(db).allow_sharing


def sharing_on(db: Session) -> bool:
    """Whether this server allows Time Machine shares (the ``allow_sharing`` setting)."""
    return _sharing_on(db)


def _check_sharing(db: Session, user: User) -> None:
    from sonara.services import demo

    demo.refuse(user, "public_sharing")
    if not _sharing_on(db):
        raise Forbidden(SHARING_OFF, details={"reason": "sharing_off"})


def preview(db: Session, user: User, kind: str, subject_id: uuid.UUID | None,
            redactions: dict[str, Any] | None, *, title: str | None = None) -> dict[str, Any]:  # fmt: skip
    """Exactly what :func:`create` would store: ``{subject_kind, subject_id, title, redactions, snapshot, bytes}``.
    NotFound for another person's subject; 422 for an unknown or unavailable kind, or a snapshot over 1 MB."""
    _check_sharing(db, user)
    if kind not in registry.SHARE_SUBJECT_KINDS:
        raise ValidationFailed({"subject_kind": [f"one of {', '.join(registry.SHARE_SUBJECT_KINDS)}"]})
    builder = subject(kind)
    if builder is None:
        raise ValidationFailed(
            {"subject_kind": [f"{kind.replace('_', ' ')} can't be shared in this version"]}
        )
    switches = normalize(redactions)
    snapshot = enforce(builder(db, user, subject_id, dict(switches)), switches)
    snapshot.pop("named_artists", None)
    typed = (title or "").strip()
    name = typed or str(snapshot.get("title") or "").strip() or DEFAULT_TITLES[kind]
    named = named_artists(db, user, kind, subject_id, snapshot, name[:200], typed=bool(typed))
    if named:
        snapshot["named_artists"] = named
    size = len(json.dumps(snapshot, ensure_ascii=False).encode("utf-8"))
    if size > MAX_SNAPSHOT_BYTES:
        raise ValidationFailed(
            {"subject_id": ["too large to share (more than 1 MB): share something smaller"]}
        )
    return {"subject_kind": kind, "subject_id": str(subject_id) if subject_id else None, "title": name[:200],
            "redactions": switches, "snapshot": snapshot, "bytes": size}  # fmt: skip


def _recipient(
    db: Session, user: User, index: int, item: dict[str, Any]
) -> tuple[uuid.UUID | None, str | None]:
    from sonara.services import demo

    user_id, role = item.get("user_id"), item.get("role")
    if (user_id is None) == (role is None):
        raise ValidationFailed({f"recipients.{index}": ["a person (user_id) or a role"]})
    if user_id is not None:
        try:
            target = db.get(User, uuid.UUID(str(user_id)))
        except ValueError:
            target = None
        if target is None or target.kind != "person" or not target.is_active:
            raise ValidationFailed({f"recipients.{index}": ["no such person"]})
        if target.id == user.id:
            raise ValidationFailed({f"recipients.{index}": ["that's you"]})
        if not target.has_permission("library.stream"):
            raise ValidationFailed({f"recipients.{index}": ["this person can't use Time Machine"]})
        return target.id, None
    code = str(role)
    if code == demo.ROLE_CODE or db.scalar(select(Role.id).where(Role.code == code)) is None:
        raise ValidationFailed({f"recipients.{index}": [f"there's no role {code}"]})
    return None, code


def create(db: Session, user: User, kind: str, subject_id: uuid.UUID | None, redactions: dict[str, Any] | None,
           recipients: list[dict[str, Any]], *, title: str | None = None) -> list[TimeMachineShare]:  # fmt: skip
    """Store the snapshot :func:`preview` shows, once per recipient (a person or a role; at most 20). Sharing the
    same subject with the same recipient again replaces the earlier share. Audited (ids and counts only)."""
    if not recipients:
        raise ValidationFailed({"recipients": ["share with at least one person or role"]})
    if len(recipients) > MAX_RECIPIENTS:
        raise ValidationFailed({"recipients": [f"at most {MAX_RECIPIENTS} at once"]})
    shown = preview(db, user, kind, subject_id, redactions, title=title)
    targets = list(dict.fromkeys(_recipient(db, user, i, dict(r)) for i, r in enumerate(recipients)))
    active = db.scalar(select(func.count()).select_from(TimeMachineShare)
                       .where(TimeMachineShare.user_id == user.id, TimeMachineShare.revoked_at.is_(None))) or 0  # fmt: skip
    if active + len(targets) > MAX_ACTIVE_SHARES:
        raise ValidationFailed(
            {"recipients": [f"at most {MAX_ACTIVE_SHARES} active shares: revoke some first"]}
        )
    now = utcnow()
    rows: list[TimeMachineShare] = []
    for recipient_id, role in targets:
        earlier = select(TimeMachineShare).where(
            TimeMachineShare.user_id == user.id, TimeMachineShare.subject_kind == kind,
            TimeMachineShare.revoked_at.is_(None),
            TimeMachineShare.subject_id.is_(None) if subject_id is None else TimeMachineShare.subject_id == subject_id,
            TimeMachineShare.recipient_user_id == recipient_id if recipient_id is not None
            else TimeMachineShare.recipient_role == role)  # fmt: skip
        for old in db.scalars(earlier):
            old.revoked_at, old.snapshot = now, {}
        rows.append(TimeMachineShare(user_id=user.id, subject_kind=kind, subject_id=subject_id,
                                     recipient_user_id=recipient_id, recipient_role=role,
                                     redactions=shown["redactions"], snapshot=shown["snapshot"],
                                     title=shown["title"]))  # fmt: skip
    db.add_all(rows)
    db.flush()
    audit.record(db, "timemachine.share.create", actor=user, target_type="timemachine_share",
                 target_id=rows[0].id if rows else None,
                 details={"subject_kind": kind, "subject_id": str(subject_id) if subject_id else None,
                          "people": sum(1 for r in rows if r.recipient_user_id), "roles": sum(1 for r in rows
                                                                                              if r.recipient_role),
                          "redactions": [k for k, v in shown["redactions"].items() if v]})  # fmt: skip
    return rows


def get_mine(db: Session, user: User, share_id: uuid.UUID) -> TimeMachineShare:
    """The person's own share (NotFound for anyone else's)."""
    row = db.get(TimeMachineShare, share_id)
    if row is None or row.user_id != user.id:
        raise NotFound("Share not found.")
    return row


def list_mine(db: Session, user: User, *, subject_kind: str | None = None, subject_id: uuid.UUID | None = None,
              active: bool | None = None, limit: int = 50, after: tuple[datetime, uuid.UUID] | None = None
              ) -> list[TimeMachineShare]:  # fmt: skip
    """The person's shares, newest first."""
    stmt = select(TimeMachineShare).where(TimeMachineShare.user_id == user.id)
    if subject_kind is not None:
        stmt = stmt.where(TimeMachineShare.subject_kind == subject_kind)
    if subject_id is not None:
        stmt = stmt.where(TimeMachineShare.subject_id == subject_id)
    if active is True:
        stmt = stmt.where(TimeMachineShare.revoked_at.is_(None))
    elif active is False:
        stmt = stmt.where(TimeMachineShare.revoked_at.is_not(None))
    if after is not None:
        stmt = stmt.where(tuple_(TimeMachineShare.created_at, TimeMachineShare.id) < tuple_(*after))
    return list(db.scalars(stmt.order_by(TimeMachineShare.created_at.desc(), TimeMachineShare.id.desc())
                           .limit(limit)))  # fmt: skip


def revoke(db: Session, user: User, share_id: uuid.UUID) -> TimeMachineShare:
    """End a share now (its recipients lose it at once; the stored snapshot is dropped). Revoking twice is fine."""
    row = get_mine(db, user, share_id)
    if row.revoked_at is None:
        row.revoked_at, row.snapshot = utcnow(), {}
        db.flush()
        audit.record(db, "timemachine.share.revoke", actor=user, target_type="timemachine_share", target_id=row.id,
                     details={"subject_kind": row.subject_kind})  # fmt: skip
    return row


def revoke_subject(db: Session, user_id: uuid.UUID, kind: str, subject_id: uuid.UUID) -> int:
    """End every active share of one subject (call it when the subject is deleted). Returns how many ended."""
    result = db.execute(update(TimeMachineShare).where(
        TimeMachineShare.user_id == user_id, TimeMachineShare.subject_kind == kind,
        TimeMachineShare.subject_id == subject_id, TimeMachineShare.revoked_at.is_(None),
    ).values(revoked_at=utcnow(), snapshot={}).execution_options(synchronize_session=False))  # fmt: skip
    return int(getattr(result, "rowcount", 0) or 0)


def history_deleted(db: Session, user_id: uuid.UUID, *, since: datetime | None = None, before: datetime | None = None,
                    dry_run: bool = False) -> int:  # fmt: skip
    """The person deleted listening history (``since``: from then on): what they shared since then may tell of it, so
    those shares end and their snapshots go. Memories are their own words and stay. ``before``: only shares made by then
    (an old deletion applied again). Returns how many (``dry_run``: would end)."""
    mine = [TimeMachineShare.user_id == user_id, TimeMachineShare.revoked_at.is_(None),
            TimeMachineShare.subject_kind != "memory"]  # fmt: skip
    if since is not None:
        mine.append(TimeMachineShare.created_at >= since)
    if before is not None:
        mine.append(TimeMachineShare.created_at <= before)
    if dry_run:
        return db.scalar(select(func.count()).select_from(TimeMachineShare).where(*mine)) or 0
    ended = db.execute(update(TimeMachineShare).where(*mine).values(revoked_at=utcnow(), snapshot={})
                       .execution_options(synchronize_session=False))  # fmt: skip
    return int(getattr(ended, "rowcount", 0) or 0)


def _names(db: Session, ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    if not ids:
        return {}
    return {uid: (display or username) for uid, display, username in db.execute(
        select(User.id, User.display_name, User.username).where(in_values(User.id, list(ids))))}  # fmt: skip


def owner_out(db: Session, rows: list[TimeMachineShare], *, snapshot: bool = False) -> list[dict[str, Any]]:
    """Shares as their owner sees them."""
    people = _names(db, {r.recipient_user_id for r in rows if r.recipient_user_id})
    wanted = {r.recipient_role for r in rows if r.recipient_role}
    roles: dict[str, str] = dict(db.execute(select(Role.code, Role.name).where(Role.code.in_(wanted))).tuples().all()) \
        if wanted else {}  # fmt: skip
    out = []
    for row in rows:
        if row.recipient_user_id is not None:
            recipient = {"kind": "user", "user_id": str(row.recipient_user_id), "role": None,
                         "name": people.get(row.recipient_user_id)}  # fmt: skip
        else:
            recipient = {"kind": "role", "user_id": None, "role": row.recipient_role,
                         "name": roles.get(row.recipient_role or "", row.recipient_role)}  # fmt: skip
        item: dict[str, Any] = {
            "id": str(row.id), "subject_kind": row.subject_kind,
            "subject_id": str(row.subject_id) if row.subject_id else None, "title": row.title,
            "recipient": recipient, "redactions": row.redactions, "created_at": row.created_at,
            "revoked_at": row.revoked_at, "active": row.revoked_at is None}  # fmt: skip
        if snapshot:
            item["snapshot"] = row.snapshot if row.revoked_at is None else None
        out.append(item)
    return out


# --- recipients -----------------------------------------------------------------------------------------------------


def _received(viewer: User) -> Any:
    owner_active = (
        select(User.id).where(User.id == TimeMachineShare.user_id, User.is_active.is_(True)).exists()
    )
    return (TimeMachineShare.revoked_at.is_(None), TimeMachineShare.user_id != viewer.id, owner_active,
            or_(TimeMachineShare.recipient_user_id == viewer.id,
                TimeMachineShare.recipient_role.in_(viewer.role_codes or ["-"])))  # fmt: skip


def shared_with_me(db: Session, viewer: User, *, limit: int = 50, after: tuple[datetime, uuid.UUID] | None = None
                   ) -> list[TimeMachineShare]:  # fmt: skip
    """Active shares other people made with ``viewer`` (directly or through one of their roles), newest first.
    Nothing while sharing is off, and nothing for demo guests."""
    if viewer.kind != "person" or not _sharing_on(db):
        return []
    stmt = select(TimeMachineShare).where(*_received(viewer))
    if after is not None:
        stmt = stmt.where(tuple_(TimeMachineShare.created_at, TimeMachineShare.id) < tuple_(*after))
    return list(db.scalars(stmt.order_by(TimeMachineShare.created_at.desc(), TimeMachineShare.id.desc())
                           .limit(limit)))  # fmt: skip


def recipient_out(db: Session, rows: list[TimeMachineShare], viewer: User) -> list[dict[str, Any]]:
    """Shares as ``viewer`` (their recipient) sees them in a list: a title carrying an era's generated title after an
    artist hidden from them reads "an artist's era" there (one restriction check for the whole page)."""
    owners = _names(db, {r.user_id for r in rows})
    named = {r.id: _stored_names(r.snapshot) for r in rows}
    wanted = {n.artist_id for names in named.values() for n in names}
    hidden = _hidden_ids(db, viewer, {**_found(), "artist": wanted})["artist"] if wanted else set()
    return [{"id": str(r.id), "subject_kind": r.subject_kind,
             "title": _unname(r.title, [n.title for n in named[r.id] if n.in_title and n.artist_id in hidden]),
             "owner": {"id": str(r.user_id), "name": owners.get(r.user_id)}, "created_at": r.created_at}
            for r in rows]  # fmt: skip


_ENTITY_KINDS = ("track", "album", "artist")
_TITLE_KEYS = ("title", "name", "label")
_ENTITY_HOLDERS = frozenset({"track", "album", "artist", "artists", "tracks", "albums", "reference"})


def _found() -> dict[str, set[uuid.UUID]]:
    return {"track": set(), "album": set(), "artist": set(), "composition": set()}


def _names_entity(node: dict[str, Any]) -> bool:
    return any(v for kind in _ENTITY_KINDS for v in _named(node, kind)) or bool(node.get("composition_id"))


def _titles(node: Any, out: list[str], key: str = "") -> None:
    """The ``title``/``name``/``label`` texts of what a snapshot names that isn't a library item itself (the
    subject, its periods, eras, cards): where an artist's name can stand in a title."""
    if isinstance(node, dict):
        if key not in _ENTITY_HOLDERS and not _names_entity(node) and not node.get("hidden"):
            out.extend(v for k in _TITLE_KEYS if isinstance(v := node.get(k), str) and v)
        for k, v in node.items():
            _titles(v, out, str(k))
    elif isinstance(node, list):
        for v in node:
            _titles(v, out, key)


def _pattern(titles: list[str]) -> re.Pattern[str] | None:
    unique = sorted({t for t in titles if t}, key=lambda t: (-len(t), t))
    if not unique:
        return None
    return re.compile(r"(?<!\w)(?:" + "|".join(re.escape(t) for t in unique) + r")(?!\w)", re.IGNORECASE)


def _unname(text: str, titles: list[str]) -> str:
    """``text`` with each of ``titles`` (generated era titles, whole words, any case) read as "an artist's era"
    (capitalized at the start)."""
    pattern = _pattern(titles) if text else None
    if pattern is None:
        return text
    return pattern.sub(
        lambda m: UNNAMED_ERA[:1].upper() + UNNAMED_ERA[1:] if m.start() == 0 else UNNAMED_ERA, text
    )


def _era_refs(node: Any, ids: set[uuid.UUID], titles: set[str]) -> None:
    """The listening eras a snapshot refers to: ``era:<id>`` specs (periods) and the titles of era nodes (the era
    shared, a memory's era references)."""
    if isinstance(node, dict):
        if node.get("kind") == "era":
            titles.update(v for k in ("title", "label") if isinstance(v := node.get(k), str) and v)
        for v in node.values():
            _era_refs(v, ids, titles)
    elif isinstance(node, list):
        for v in node:
            _era_refs(v, ids, titles)
    elif isinstance(node, str) and node.startswith("era:"):
        target = _uuid_or_none(node[4:])
        if target is not None:
            ids.add(target)


def _generated_titles(
    db: Session, owner: User, ids: set[uuid.UUID], titles: set[str]
) -> dict[str, tuple[uuid.UUID, str]]:
    """The owner's eras among ``ids``/``titles`` whose title is still the one Time Machine made from their top artist
    ("<artist> era", :func:`era_analysis.title_for`), as ``{title: (artist id, artist name)}``."""
    from sonara.services.timemachine.era_analysis import TITLE_MAX

    match = [cond for cond in (in_values(TimeMachineEra.id, list(ids)) if ids else None,
                               TimeMachineEra.title.in_(sorted(titles)) if titles else None) if cond is not None]  # fmt: skip
    if not match:
        return {}
    out: dict[str, tuple[uuid.UUID, str]] = {}
    for era in db.scalars(select(TimeMachineEra).where(TimeMachineEra.user_id == owner.id, or_(*match))):
        basis = (era.signals or {}).get("title_basis") or {}
        artist_id = _uuid_or_none(basis.get("key")) if basis.get("signal") == "top_artists" else None
        label = basis.get("label")
        if (
            artist_id is not None
            and isinstance(label, str)
            and era.title == f"{label.strip()[: TITLE_MAX - 20]} era"
        ):
            out[era.title] = (artist_id, label.strip())
    return out


def named_artists(db: Session, owner: User, kind: str, subject_id: uuid.UUID | None, snapshot: dict[str, Any],
                  title: str, *, typed: bool = False) -> list[dict[str, Any]]:  # fmt: skip
    """The eras titled after their top artist whose generated title stands in the snapshot's texts or in the share's
    ``title`` (unless the owner typed it), as ``[{artist_id, name, title, in_title}]``: ``title`` is the era's title,
    ``in_title`` whether the share's title carries it. At most 50."""
    ids: set[uuid.UUID] = {subject_id} if kind == "era" and subject_id is not None else set()
    titles: set[str] = set()
    _era_refs(snapshot, ids, titles)
    generated = _generated_titles(db, owner, ids, titles)
    if not generated:
        return []
    texts: list[str] = []
    _titles(snapshot, texts)
    out: list[dict[str, Any]] = []
    for era_title, (artist_id, name) in sorted(generated.items()):
        pattern = _pattern([era_title])
        if pattern is None:
            continue
        in_title = not typed and bool(pattern.search(title))
        if in_title or any(pattern.search(t) for t in texts):
            out.append({"artist_id": str(artist_id), "name": name, "title": era_title, "in_title": in_title})
    return out[:MAX_NAMED_ARTISTS]


class _Named(NamedTuple):
    artist_id: uuid.UUID
    title: str
    in_title: bool


def _stored_names(snapshot: Any) -> list[_Named]:
    out: list[_Named] = []
    for item in (snapshot.get("named_artists") if isinstance(snapshot, dict) else None) or []:
        target = _uuid_or_none(item.get("artist_id")) if isinstance(item, dict) else None
        if target is not None and isinstance(item.get("title"), str):
            out.append(_Named(target, item["title"], bool(item.get("in_title"))))
    return out


def _scrub(node: Any, titles: list[str], key: str = "") -> Any:
    """The snapshot with ``titles`` read as "an artist's era" in the texts :func:`_titles` reads, except a memory's
    own title (the person's text)."""
    if isinstance(node, dict):
        own = key not in _ENTITY_HOLDERS and not _names_entity(node) and not node.get("hidden")
        mine = key == "" and node.get("kind") == "memory"
        return {k: _unname(v, titles) if own and k in _TITLE_KEYS and isinstance(v, str) and not (mine and k == "title")
                else _scrub(v, titles, str(k)) for k, v in node.items()}  # fmt: skip
    if isinstance(node, list):
        return [_scrub(v, titles, key) for v in node]
    return node


def _named(node: dict[str, Any], kind: str) -> list[Any]:
    """The ids a snapshot object gives for ``kind``: its ``<kind>_id`` and the ``id`` of a nested ``<kind>`` object."""
    nested = node.get(kind)
    return [node.get(f"{kind}_id"), nested.get("id") if isinstance(nested, dict) else None]


def _ids(node: Any, found: dict[str, set[uuid.UUID]]) -> None:
    if isinstance(node, dict):
        for kind in _ENTITY_KINDS:
            for value in _named(node, kind):
                target = _uuid_or_none(value) if value else None
                if target is not None:
                    found[kind].add(target)
        work = _uuid_or_none(node["composition_id"]) if node.get("composition_id") else None
        if work is not None:
            found["composition"].add(work)
        for value in node.values():
            _ids(value, found)
    elif isinstance(node, list):
        for value in node:
            _ids(value, found)


def _hidden_ids(db: Session, viewer: User, found: dict[str, set[uuid.UUID]]) -> dict[str, set[uuid.UUID]]:
    """Of the ids a snapshot names, those ``viewer`` can't see now (gone ones too: their restrictions can't be
    checked), and the songs none of whose recordings they can see. Nothing is hidden from a person without
    restrictions."""
    rules = restrictions.of(viewer)
    hidden = _found()
    if not rules.active:
        return hidden
    if found["track"]:
        stmt = select(Track.id).where(in_values(Track.id, list(found["track"])), Track.deleted_at.is_(None),
                                      restrictions.track_clause(rules, Track))  # fmt: skip
        hidden["track"] = found["track"] - set(db.scalars(stmt))
    if found.get("composition"):
        rel = RecordingRelationship
        seen = select(Track.id).where(Track.deleted_at.is_(None), restrictions.track_clause(rules, Track))
        hidden["composition"] = found["composition"] - set(db.scalars(select(rel.composition_id).where(
            in_values(rel.composition_id, list(found["composition"])), rel.kind == "recording_of",
            rel.status == "confirmed", rel.track_id.in_(seen)).distinct()))  # fmt: skip
    with restrictions.scoped(db, viewer):
        for kind, model in (("album", Album), ("artist", Artist)):
            if found[kind]:
                hidden[kind] = found[kind] - set(db.scalars(select(model.id).where(in_values(model.id,
                                                                                             list(found[kind])))))  # fmt: skip
    return hidden


def _hide(node: Any, hidden: dict[str, set[uuid.UUID]], counter: list[int]) -> Any:
    if isinstance(node, dict):
        for kind in _ENTITY_KINDS:
            if any(v and _uuid_or_none(v) in hidden[kind] for v in _named(node, kind)):
                counter[0] += 1
                kept = {k: v for k, v in node.items() if k in ("position", "kind", "type")
                        or (isinstance(v, bool | int | float) and not k.endswith("_id"))}  # fmt: skip
                return {**kept, "hidden": True, "label": HIDDEN_LABELS[kind]}
        work = node.get("composition_id")
        if work and _uuid_or_none(work) in hidden["composition"]:
            counter[0] += 1
            kept = {k: v for k, v in node.items() if k in ("position", "kind", "type")
                    or (isinstance(v, bool | int | float) and not k.endswith("_id"))}  # fmt: skip
            return {**kept, "hidden": True, "label": HIDDEN_LABELS["composition"]}
        return {k: _hide(v, hidden, counter) for k, v in node.items()}
    if isinstance(node, list):
        return [_hide(v, hidden, counter) for v in node]
    return node


def _uuid_or_none(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


def view(db: Session, viewer: User, share_id: uuid.UUID) -> dict[str, Any]:
    """A share as its recipient sees it: the frozen snapshot with the recipient's own restrictions applied (``hidden``
    counts what they can't access). NotFound unless it's active and theirs to see."""
    if viewer.kind != "person" or not _sharing_on(db):
        raise NotFound("Share not found.")
    row = db.scalar(select(TimeMachineShare).where(TimeMachineShare.id == share_id, *_received(viewer)))
    if row is None:
        raise NotFound("Share not found.")
    found = _found()
    _ids(row.snapshot, found)
    names = _stored_names(row.snapshot)
    found["artist"] |= {n.artist_id for n in names}
    hidden = _hidden_ids(db, viewer, found)
    counter = [0]
    snapshot = _hide(row.snapshot, hidden, counter)
    unnamed = [n.title for n in names if n.artist_id in hidden["artist"]]
    if unnamed:
        snapshot = _scrub(snapshot, unnamed)
    snapshot.pop("named_artists", None)
    return {**recipient_out(db, [row], viewer)[0], "redactions": row.redactions, "snapshot": snapshot,
            "hidden": counter[0]}  # fmt: skip
