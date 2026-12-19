"""What modules add to Insights (decisions §16): the manifest's ``insights_extensions``, permission ``insights:extend``. What is
sent and what may come back is in ``extension_contracts.py``; the datasets made of the answers in ``extension_data.py``.

**Who decides.** An administrator installs a module and grants its permissions: that is enough for what is about the server
(``scope: server``, storage charges) and for labels of the library's recordings. What is about a person (``scope: personal``, and
export formats, which get an answer somebody asked for) is asked only for people who turned that one extension on
(:func:`allow`), with the totals they ticked. The choice is kept with their Insights preferences; :func:`withdraw` takes it
back and deletes what the module said about them.

**Who calls.** Jobs only (kind ``extension``, or IE's report and export jobs through :func:`fetch` and :func:`make_file`), never a
request, and never while the session has uncommitted changes (a module may take ten seconds; RuntimeError otherwise).
Every call has its own short sessions: one to read what is sent, none while the module works, one to store the answer, which
looks at the permission again.

**What is kept** is in ``insights_extension_results``, one row per extension, person (none: the server) and ``params_hash``:
``values`` (a metric's days), ``labels`` and ``labels:00`` to ``labels:ff`` (a dimension: its names, and the labels of the recordings
whose id begins that way), ``charges`` (billing), ``content:<from>:<to>`` (a widget or report for a period). Pages read only these
rows. A failure keeps the last good answer, says ``module_failed`` with it, and waits longer after each one before the
module is asked again. What is about a person belongs to the library restrictions and the choice about imported history it
was made under (the end of its ``params_hash``, :func:`_view`): under others it isn't there, and the module is asked anew.

**While it waits.** :func:`content` answers at once: what is stored (``stale`` when it is due again), or ``waiting`` with the
job that asks.
"""

from __future__ import annotations

import hashlib
import logging
import time
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from itertools import batched
from typing import Any, cast

from sqlalchemy import delete, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import Forbidden, NotFound, ValidationFailed
from sonara.core.text import plain_text
from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Artist,
    Genre,
    InsightsExtensionResult,
    InsightsJob,
    Module,
    StorageProvider,
    Track,
    TrackArtist,
    User,
    UserPreferences,
)
from sonara.services import audit, imported_history
from sonara.services.insights import config, jobs, preferences, registry, scope, tick
from sonara.services.insights import extension_contracts as contracts
from sonara.services.insights.extension_contracts import BadAnswer, Charge
from sonara.services.insights.preferences import ExtensionChoice
from sonara.services.insights.registry import Label
from sonara.services.modules import client
from sonara.services.modules import manifest as mf
from sonara.services.timemachine import history
from sonara.services.timemachine import preferences as timemachine_preferences

logger = logging.getLogger("sonara.insights.extensions")

# of the calls (``version`` in every request); goes up when one changes in a way modules must know
VERSION = 1
PATH = "/insights/{key}/{operation}"
READ, USE = "library.stream", registry.USE

KINDS: dict[str, Label] = {
    "metric": Label("Number", "A number per day, to look at like Sonara's own."),
    "dimension": Label("Labels for tracks", "Sorts the tracks of the library into up to 50 groups."),
    "widget": Label("Widget", "A part of a dashboard or report."),
    "report": Label("Report", "A longer part of a report, made of text, tables and charts."),
    "billing": Label("Storage charges", "What a storage provider charged, as the module reports it."),
    "export": Label("File format", "Another format for the files you export."),
}
# They are the person's own totals, so what others never see is in them: whoever says yes should know that.
INPUTS: dict[str, Label] = {
    "listening_days": Label(
        "Days", "How many plays and how long you listened on each day, private sessions included."
    ),
    "top_artists": Label(
        "Artists",
        "Your 100 most played artists with plays and listening time, also those you hide from others.",
    ),
    "top_tracks": Label(
        "Tracks",
        "Your 200 most played tracks with plays and listening time, also from private sessions and by artists you hide "
        "from others.",
    ),
    "top_genres": Label(
        "Genres", "Your 50 most played genres with plays and listening time, private sessions included."
    ),
    "library_totals": Label(
        "Library", "How many tracks, albums and artists the library has, and how long they are."
    ),
}
TOP = {"top_artists": 100, "top_tracks": 200, "top_genres": 50}
assert set(KINDS) == set(mf.INSIGHTS_KINDS) == set(registry.EXTENSION_KINDS)
assert set(INPUTS) == {name for group in mf.INSIGHTS_INPUTS.values() for name in group}

VALUES, LABELS, CHARGES = "values", "labels", "charges"
MAX_ANSWER_BYTES = 300_000  # files: client.MAX_BYTES
KEEP_DAYS = 3660
AGAIN_DAYS = 35  # a metric that has been asked before is asked for these last days again
BILLING_DAYS = 400
LABEL_BATCH = 200
MAX_PER_JOB = 10_000  # recordings labelled by one job, which lasts at most:
LABEL_BUDGET_S = 60.0
NEW_TRACKS_EVERY = timedelta(hours=1)  # how often a labelled library is looked through for new recordings
BACKOFF = timedelta(minutes=15)
MAX_CONTENTS = 24  # periods of one widget kept for one person
UNUSED_AFTER = timedelta(days=14)
PER_STEP = 200  # jobs a tick starts
MAX_EXPORT_ROWS = 5000
MAX_CHOICES = 100

__all__ = [
    "INPUTS",
    "KINDS",
    "PATH",
    "VERSION",
    "BadAnswer",
    "ExportedFile",
    "Extension",
    "ExtensionFailed",
    "allow",
    "billing",
    "choice",
    "content",
    "declared",
    "export_formats",
    "fetch",
    "find",
    "forget",
    "listing",
    "make_file",
    "offered",
    "refresh",
    "withdraw",
]


class ExtensionFailed(Exception):
    """The module didn't give an answer that can be used. ``code``: ``failed`` (no answer, or an error), ``bad_answer``, ``off``
    (the module, its permission or the person's own switch). ``str()``: a sentence for people."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


# --- what there is ------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Extension:
    """One entry of an installed module's ``insights_extensions``. ``problem``: why it can't be used now (``disabled``, the
    module is off; ``permission``, it isn't granted what it needs), else None."""

    module_id: str
    module_name: str
    key: str
    kind: str
    label: str
    description: str
    scope: str | None
    permission: str | None
    inputs: tuple[str, ...]
    fields: Mapping[str, Any] = field(default_factory=dict)
    refresh: timedelta = timedelta(days=1)
    timeout_ms: int = 5000
    unit: str = "count"
    combine: str = "sum"
    first_days: int = 365
    multiple: bool = False
    file: str | None = None
    problem: str | None = None

    @property
    def id(self) -> str:
        """Its name in queries, dashboards and preferences."""
        return f"module:{self.module_id}:{self.key}"

    @property
    def personal(self) -> bool:
        """Whether the module gets something about a person, so each turns it on for themselves."""
        return self.scope == "personal" or self.kind == "export"

    @property
    def reader(self) -> str:
        """The permission that lets somebody see what it says."""
        if self.scope == "server":
            return self.permission or "system.manage"
        return {"billing": "storage.manage", "export": USE}.get(self.kind, READ)

    @property
    def keeper(self) -> str:
        """The permission to ask the module again by hand."""
        return "library.manage" if self.kind == "dimension" else self.reader


def _extension(module: Module, raw: Any, granted: set[str]) -> Extension | None:
    """A stored manifest entry (checked when the module was installed; one that no longer fits is left out)."""
    try:
        spec = mf.InsightsExtensionSpec.model_validate(raw)
    except ValueError:
        logger.warning("an Insights extension no longer fits", extra={"module_id": module.id})
        return None
    problem = None
    if module.status != "enabled":
        problem = "disabled"
    elif not {mf.INSIGHTS_PERMISSION, *spec.needs()} <= granted:
        problem = "permission"
    return Extension(
        module_id=module.id, module_name=plain_text(module.name, 100), key=spec.key, kind=spec.kind,
        label=plain_text(spec.label, 60) or spec.key, description=plain_text(spec.description, 300), scope=spec.scope,
        permission=spec.permission, inputs=tuple(spec.inputs),
        fields={k: v.model_dump(mode="json", exclude_none=True) for k, v in spec.fields.items()},
        refresh=timedelta(hours=spec.refresh_hours), timeout_ms=spec.timeout_ms, unit=spec.unit or "count",
        combine=spec.combine or "sum", first_days=spec.first_days or mf.INSIGHTS_FIRST_DAYS[2],
        multiple=bool(spec.multiple), file=spec.file, problem=problem,
    )  # fmt: skip


def declared(db: Session, module_id: str | None = None) -> list[Extension]:
    """Every extension of every installed module (or of one), usable or not, by module and label."""
    from sonara.services.modules import service

    stmt = (
        select(Module).where(Module.manifest.has_key("insights_extensions")).order_by(Module.name, Module.id)
    )
    if module_id is not None:
        stmt = stmt.where(Module.id == module_id)
    out: list[Extension] = []
    for module in db.scalars(stmt):
        specs = (module.manifest or {}).get("insights_extensions") or []
        granted = service.granted(db, module.id) if specs else set()
        out += [e for spec in specs if (e := _extension(module, spec, granted)) is not None]
    return out


def offered(db: Session, *kinds: str) -> list[Extension]:
    """The extensions that can be used now (of these kinds)."""
    return [e for e in declared(db) if e.problem is None and (not kinds or e.kind in kinds)]


def find(db: Session, module_id: str, key: str) -> Extension | None:
    return next((e for e in declared(db, module_id) if e.key == key), None)


def _visible(db: Session, user: User, module_id: str, key: str) -> Extension:
    """An extension this person may know of (404 otherwise, also without the permission to see what it says)."""
    extension = find(db, module_id, key)
    if extension is None or not user.has_permission(extension.reader):
        raise NotFound("There is no such extension.")
    return extension


# --- what people choose -------------------------------------------------------------------------------------------------


def choice(db: Session, user_id: uuid.UUID, extension: Extension) -> ExtensionChoice | None:
    """What a person allowed this extension (None: nothing, it isn't asked for them)."""
    return preferences.get(db, user_id).extensions.get(extension.id)


def allow(
    db: Session, user: User, module_id: str, key: str, *, inputs: Sequence[str], settings: Mapping[str, Any]
) -> Extension:
    """Turn a personal extension on for oneself, with these totals and settings; or change them. What the module said
    before was about other totals, so it is asked again."""
    extension = _visible(db, user, module_id, key)
    if not extension.personal:
        raise ValidationFailed({"key": ["is about the server; there is nothing to allow"]})
    if extension.problem is not None:
        raise ValidationFailed({"key": [f"{extension.module_name} is turned off or lacks a permission"]})
    unknown = [i for i in inputs if i not in extension.inputs]
    if unknown:
        raise ValidationFailed({"inputs": [f"the extension doesn't ask for {', '.join(unknown)[:100]}"]})
    values, wrong = _settings(extension, settings)
    if wrong:
        raise ValidationFailed({f"settings.{name}": [message] for name, message in wrong.items()})
    chosen = preferences.get(db, user).extensions
    before = chosen.get(extension.id)
    if before is None and len(chosen) >= MAX_CHOICES:
        raise ValidationFailed({"key": [f"at most {MAX_CHOICES} extensions"]})
    wanted = [i for i in extension.inputs if i in set(inputs)]
    if before is not None and before.inputs == wanted and before.settings == values:
        return extension
    now = ExtensionChoice(inputs=wanted, settings=values, since=utcnow())
    _choose(db, user, {**chosen, extension.id: now})
    _forget(db, user.id, extension)
    if extension.kind == "metric":
        refresh(db, extension, user=user, origin="user")
    audit.record(db, "insights.extension.allow", actor=user, target_type="module", target_id=module_id,
                 details={"key": key, "inputs": wanted})  # fmt: skip
    return extension


def withdraw(db: Session, user: User, module_id: str, key: str) -> None:
    """Turn it off again: the module isn't asked for this person any more, and its answers about them are deleted. Also
    for a module that is turned off or gone."""
    name = f"module:{module_id}:{key}"
    chosen = preferences.get(db, user).extensions
    if name not in chosen:
        return
    _choose(db, user, {k: v for k, v in chosen.items() if k != name})
    db.execute(delete(InsightsExtensionResult).where(
        InsightsExtensionResult.user_id == user.id, InsightsExtensionResult.module_id == module_id,
        InsightsExtensionResult.extension_key == key))  # fmt: skip
    audit.record(db, "insights.extension.withdraw", actor=user, target_type="module", target_id=module_id,
                 details={"key": key})  # fmt: skip


def _choose(db: Session, user: User, chosen: Mapping[str, ExtensionChoice]) -> None:
    preferences.update(db, user, {"extensions": {k: v.model_dump(mode="json") for k, v in chosen.items()}})


def _settings(extension: Extension, given: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """The settings with their defaults, and what is wrong with them by field."""
    from sonara.services.modules import service

    values: dict[str, Any] = {}
    wrong = {str(k)[:64]: "The extension has no such setting." for k in given if k not in extension.fields}
    for name, spec in extension.fields.items():
        value = given.get(name, spec.get("default"))
        problem = service.check_value(dict(spec), value)
        if problem:
            wrong[name] = problem[:1].upper() + problem[1:] + "."
        elif value is not None:
            values[name] = value
    return values, wrong


def forget(db: Session, user_id: uuid.UUID) -> int:
    """Delete everything modules said about a person (their listening history was deleted): they are asked again, about
    what is left. An answer that is on its way now was about what is gone, so it isn't kept either (:func:`_still`)."""
    db.scalar(
        select(UserPreferences)
        .where(UserPreferences.user_id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    chosen, user = preferences.get(db, user_id).extensions, db.get(User, user_id)
    if chosen and user is not None:
        now = utcnow()
        _choose(db, user, {k: v.model_copy(update={"since": now}) for k, v in chosen.items()})
    result = db.execute(delete(InsightsExtensionResult).where(InsightsExtensionResult.user_id == user_id))
    return int(getattr(result, "rowcount", 0) or 0)


def _forget(db: Session, user_id: uuid.UUID | None, extension: Extension) -> None:
    db.execute(delete(InsightsExtensionResult).where(*_of(extension, user_id)))


# --- the stored answers -------------------------------------------------------------------------------------------------


def _of(extension: Extension, user_id: uuid.UUID | None) -> list[Any]:
    table = InsightsExtensionResult
    return [table.module_id == extension.module_id, table.extension_key == extension.key,
            table.user_id.is_(None) if user_id is None else table.user_id == user_id]  # fmt: skip


def _view(db: Session, user_id: uuid.UUID | None) -> str:
    """What a person's answers are made under, for the end of their ``params_hash`` (the server's have none)."""
    if user_id is None:
        return ""
    user = db.get(User, user_id)
    if user is None:
        return "|"
    imported = imported_history.get(db, user).model_dump_json()
    seen = f"{scope.restriction_signature(user)}|{imported}"
    return "|" + hashlib.sha256(seen.encode()).hexdigest()[:16]


def row(
    db: Session, extension: Extension, user_id: uuid.UUID | None, params: str
) -> InsightsExtensionResult | None:
    """A stored answer, as fresh as the database has it."""
    key = params + _view(db, user_id)
    return db.scalar(
        select(InsightsExtensionResult)
        .where(*_of(extension, user_id), InsightsExtensionResult.params_hash == key)
        .execution_options(populate_existing=True)
    )


def _store(db: Session, extension: Extension, user_id: uuid.UUID | None, params: str, **values: Any) -> None:
    given = {"kind": extension.kind, **values}
    view = _view(db, user_id)
    if view:  # what was said under other restrictions is of no use any more
        db.execute(delete(InsightsExtensionResult).where(
            *_of(extension, user_id), ~InsightsExtensionResult.params_hash.endswith(view, autoescape=True)))  # fmt: skip
    stmt = insert(InsightsExtensionResult).values(
        id=uuid.uuid4(), module_id=extension.module_id, extension_key=extension.key, user_id=user_id,
        params_hash=params + view, **given)  # fmt: skip
    db.execute(stmt.on_conflict_do_update(constraint="uq_insights_extension_results_asked", set_=given))


def _answered(
    db: Session,
    extension: Extension,
    user_id: uuid.UUID | None,
    params: str,
    data: dict[str, Any],
    now: datetime,
) -> None:
    _store(
        db,
        extension,
        user_id,
        params,
        data=data,
        error=None,
        computed_at=now,
        expires_at=now + extension.refresh,
    )


def _failed(db: Session, extension: Extension, user_id: uuid.UUID | None, params: str, exc: ExtensionFailed,
            now: datetime) -> None:  # fmt: skip
    """Keep what was known, and wait longer after each failure (a quarter of an hour at first, at most as long as it
    waits after a good answer, or a day)."""
    before = row(db, extension, user_id, params)
    failures = int(((before.error if before else None) or {}).get("failures") or 0) + 1
    pause = min(max(extension.refresh, timedelta(days=1)), BACKOFF * (1 << min(failures - 1, 10)))
    values: dict[str, Any] = {
        "error": {"code": exc.code, "failures": failures, "at": now.isoformat()}, "expires_at": now + pause}  # fmt: skip
    if before is None:
        values |= {"data": None, "computed_at": now}
    _store(db, extension, user_id, params, **values)


def _due(found: InsightsExtensionResult | None, now: datetime) -> bool:
    return found is None or found.expires_at is None or found.expires_at <= now


# --- asking -----------------------------------------------------------------------------------------------------------------


def _nothing_open(db: Session) -> None:
    if db.execute(text("SELECT pg_current_xact_id_if_assigned()::text")).scalar() is not None:
        raise RuntimeError("commit before asking a module: it may take seconds to answer")


def _ask(
    extension: Extension,
    body: Mapping[str, Any],
    read: Callable[[Mapping[str, Any]], Any],
    *,
    user_id: uuid.UUID | None = None,
    max_bytes: int = MAX_ANSWER_BYTES,
) -> Any:
    """One call in its own session (the module's log is kept whatever happens afterwards). ``user_id`` goes along as
    ``X-Sonara-User``, only of people who turned the extension on."""
    from sonara.db.session import get_sessionmaker

    path = PATH.format(key=extension.key, operation=mf.INSIGHTS_KINDS[extension.kind])
    request = {"version": VERSION, "kind": extension.kind, "scope": extension.scope, **body}
    with get_sessionmaker()() as db:
        module = db.get(Module, extension.module_id)
        if module is None:
            raise ExtensionFailed("off", f"{extension.module_name} isn't installed any more.")
        try:
            answer = client.call(db, module, "POST", path, request, kind="call", timeout=extension.timeout_ms / 1000,
                                 user_id=user_id, max_bytes=max_bytes)  # fmt: skip
        except client.ModuleCallError as exc:
            db.commit()
            logger.info(
                "Insights extension %s of %s failed: %s", extension.key, extension.module_id, exc.code
            )
            code = "off" if exc.code == "disabled" else "failed"
            raise ExtensionFailed(code, f"{extension.module_name} didn't give an answer.") from exc
        try:
            found = read(answer)
        except BadAnswer as exc:
            client.record(db, module, "call", "error", f"POST {path}: the answer doesn't fit: {exc}")
            db.commit()
            raise ExtensionFailed(
                "bad_answer", f"{extension.module_name} gave an answer Sonara can't use."
            ) from exc
        db.commit()
        return found


@dataclass(frozen=True)
class _Asker:
    """For whom a call is made, as it was when the call began."""

    extension: Extension
    user_id: uuid.UUID | None
    chosen: ExtensionChoice | None
    today: date
    view: str = ""

    def body(self) -> dict[str, Any]:
        if self.chosen is None:
            return {"config": {}}
        return {"config": _settings(self.extension, self.chosen.settings)[0]}


def _asker(db: Session, extension: Extension, user_id: uuid.UUID | None) -> _Asker:
    """Who is asked for, if the extension may be asked for them now. ExtensionFailed ``off`` otherwise."""
    current = find(db, extension.module_id, extension.key)
    off = ExtensionFailed("off", f"{extension.module_name} is turned off, or you turned this off.")
    if current is None or current.problem is not None or not config.enabled(db):
        raise off
    if not current.personal:
        return _Asker(current, None, None, utcnow().astimezone(UTC).date())
    user = db.get(User, user_id) if user_id is not None else None
    if user is None or not user.is_active or not user.has_permission(current.reader):
        raise off
    prefs = preferences.get(db, user)
    chosen = prefs.extensions.get(current.id)
    if chosen is None or not prefs.enabled:
        raise off
    today = utcnow().astimezone(timemachine_preferences.zone(db, user)).date()
    return _Asker(current, user.id, chosen, today, _view(db, user.id))


def _still(db: Session, asker: _Asker) -> bool:
    """Whether what was asked may still be kept: nobody took anything back, or may see less, while the module worked."""
    try:
        now = _asker(db, asker.extension, asker.user_id)
    except ExtensionFailed:
        return False
    return now.chosen == asker.chosen and now.view == asker.view


def _with_inputs(
    asker: _Asker, db: Session, first: date, last: date, wanted: Iterable[str] | None = None
) -> dict[str, Any]:
    """``inputs`` (the totals it gets) and ``withheld`` (those it would like and the person keeps)."""
    asked = tuple(asker.extension.inputs if wanted is None else wanted)
    if asker.user_id is None:
        return {"inputs": {name: _library_totals(db) for name in asked}, "withheld": []}
    assert asker.chosen is not None
    given = [name for name in asked if name in asker.chosen.inputs]
    inputs: dict[str, Any] = {}
    if given:
        user = db.get(User, asker.user_id)
        assert user is not None
        with scope.as_person(db, user):
            inputs = _listening(db, user, given, first, last)
    return {"inputs": inputs, "withheld": [name for name in asked if name not in given]}


def _listening(db: Session, user: User, wanted: Sequence[str], first: date, last: date) -> dict[str, Any]:
    """A person's totals of some days: what their library restrictions let them see, and nothing about single plays."""
    sc = scope.listening_scope(db, user)
    out: dict[str, Any] = {}
    if "listening_days" in wanted:
        days: dict[str, dict[str, int]] = {}
        for found in history.days(db, sc, first, last):
            total = days.setdefault(found.day.isoformat(), {"plays": 0, "listened_ms": 0})
            total["plays"] += found.plays
            total["listened_ms"] += found.listened_ms
        out["listening_days"] = [{"day": d, **t} for d, t in sorted(days.items())]
    if not set(wanted) & set(TOP):
        return out
    rows = history.recordings(db, sc, first, last)
    visible = history.visible_rows(db, sc, rows)

    def counts(item: Any) -> dict[str, int]:
        return {"plays": item.plays, "listened_ms": item.listened_ms}

    if "top_artists" in wanted:
        ranked = history.artists(db, sc, first, last, limit=TOP["top_artists"], rows=visible).items
        names = {i: (name, mbid) for i, name, mbid in db.execute(
            select(Artist.id, Artist.name, Artist.musicbrainz_id).where(Artist.id.in_([r.id for r in ranked])))}  # fmt: skip
        out["top_artists"] = [{"name": names[r.id][0], "musicbrainz_id": _text(names[r.id][1]), **counts(r)}
                              for r in ranked if r.id in names]  # fmt: skip
    if "top_genres" in wanted:
        ranked = history.genres(db, sc, first, last, limit=TOP["top_genres"], rows=visible).items
        named = db.execute(select(Genre.id, Genre.name).where(Genre.id.in_([r.id for r in ranked])))
        genres = {genre_id: name for genre_id, name in named}  # noqa: C416
        out["top_genres"] = [{"name": genres[r.id], **counts(r)} for r in ranked if r.id in genres]
    if "top_tracks" in wanted:
        seen = [r for r in rows if r.plays > 0 and (r.track_id is None or r.track_id in visible.tracks)]
        seen.sort(key=lambda r: (-r.plays, -r.listened_ms, r.key))
        seen = seen[: TOP["top_tracks"]]
        known = {t["id"]: t for t in _recordings(db, [r.track_id for r in seen if r.track_id is not None])}
        out["top_tracks"] = [
            {k: v for k, v in known[r.track_id].items() if k != "id"} | counts(r) if r.track_id in known
            else {"title": r.title, "artists": [r.artist] if r.artist else [], "album": r.album, **counts(r)}
            for r in seen if r.track_id in known or r.title
        ]  # fmt: skip
    return out


def _library_totals(db: Session) -> dict[str, int]:
    tracks, length = db.execute(
        select(func.count(), func.coalesce(func.sum(Track.duration_ms), 0)).where(Track.deleted_at.is_(None))
    ).one()
    with_tracks = select(Track.id).where(Track.deleted_at.is_(None))
    albums = (
        db.scalar(select(func.count(func.distinct(Track.album_id))).where(Track.deleted_at.is_(None))) or 0
    )
    artists = db.scalar(select(func.count(func.distinct(TrackArtist.artist_id)))
                        .where(TrackArtist.track_id.in_(with_tracks))) or 0  # fmt: skip
    return {
        "tracks": int(tracks),
        "albums": int(albums),
        "artists": int(artists),
        "duration_ms": int(length or 0),
    }


def _text(value: Any) -> str | None:
    return None if value is None else str(value)


def _recordings(db: Session, ids: Sequence[uuid.UUID]) -> list[dict[str, Any]]:
    """What a module gets about recordings of the library (``id`` is for the caller, it isn't sent)."""
    out = []
    for some in batched(ids, 500):
        names: dict[uuid.UUID, list[str]] = {}
        for track_id, name in db.execute(
            select(TrackArtist.track_id, Artist.name).join(Artist, Artist.id == TrackArtist.artist_id)
            .where(TrackArtist.track_id.in_(some), TrackArtist.role.in_(("primary", "featured")))
            .order_by(TrackArtist.track_id, TrackArtist.position)):  # fmt: skip
            names.setdefault(track_id, []).append(name)
        found = db.execute(
            select(Track.id, Track.title, Album.title.label("album"), Track.release_year, Track.duration_ms, Track.isrc,
                   Track.musicbrainz_recording_id).outerjoin(Album, Album.id == Track.album_id)
            .where(Track.id.in_(some), Track.deleted_at.is_(None)))  # fmt: skip
        out += [{"id": r.id, "title": r.title, "artists": names.get(r.id, []), "album": r.album, "year": r.release_year,
                 "duration_ms": r.duration_ms, "isrc": r.isrc,
                 "musicbrainz_recording_id": _text(r.musicbrainz_recording_id)} for r in found]  # fmt: skip
    return out


# --- one kind after another ---------------------------------------------------------------------------------------------


def _keeping(asker: _Asker, params: str, ask: Callable[[], dict[str, Any]]) -> None:
    """Ask, then store the answer or the failure, unless the person took the permission back meanwhile."""
    from sonara.db.session import session_scope

    failure: ExtensionFailed | None = None
    data: dict[str, Any] = {}
    try:
        data = ask()
    except ExtensionFailed as exc:
        failure = exc
    with session_scope() as db:
        if asker.user_id is not None:  # a withdrawal waits for this, or this sees it
            db.execute(
                select(UserPreferences.user_id)
                .where(UserPreferences.user_id == asker.user_id)
                .with_for_update()
            )
        if not _still(db, asker):
            raise ExtensionFailed("off", "It was turned off or changed meanwhile.")
        if failure is None:
            _answered(db, asker.extension, asker.user_id, params, data, utcnow())
        else:
            _failed(db, asker.extension, asker.user_id, params, failure, utcnow())
    if failure is not None:
        raise failure


def _metric(extension: Extension, user_id: uuid.UUID | None, *, whole: bool) -> None:
    from sonara.db.session import session_scope

    with session_scope() as db:
        asker = _asker(db, extension, user_id)
        found = row(db, asker.extension, user_id, VALUES)
        old = dict((found.data or {}).get("values") or {}) if found is not None else {}
        days = asker.extension.first_days if whole or not old else min(AGAIN_DAYS, asker.extension.first_days)
        first, last = asker.today - timedelta(days=days - 1), asker.today
        body = {
            **asker.body(),
            "from": first.isoformat(),
            "to": last.isoformat(),
            **_with_inputs(asker, db, first, last),
        }

    def ask() -> dict[str, Any]:
        new = _ask(asker.extension, body, user_id=user_id,
                   read=lambda a: contracts.read_values(a, first=first, last=last, unit=asker.extension.unit))  # fmt: skip
        oldest = (asker.today - timedelta(days=KEEP_DAYS)).isoformat()
        kept = {d: v for d, v in old.items() if oldest <= d < body["from"]}
        return {"values": dict(sorted({**kept, **new.values}.items())), "currency": new.currency}

    _keeping(asker, VALUES, ask)


def _content_key(first: date, last: date) -> str:
    return f"content:{first.isoformat()}:{last.isoformat()}"


def _content(extension: Extension, user_id: uuid.UUID | None, first: date, last: date) -> None:
    from sonara.db.session import session_scope

    with session_scope() as db:
        asker = _asker(db, extension, user_id)
        body = {
            **asker.body(),
            "from": first.isoformat(),
            "to": last.isoformat(),
            **_with_inputs(asker, db, first, last),
        }

    def ask() -> dict[str, Any]:
        found: dict[str, Any] = _ask(
            asker.extension, body, lambda a: contracts.read_content(a, kind=extension.kind), user_id=user_id
        )
        return {**found, "from": body["from"], "to": body["to"]}

    _keeping(asker, _content_key(first, last), ask)
    with session_scope() as db:  # the oldest periods make room
        table = InsightsExtensionResult
        kept = (select(table.id).where(*_of(extension, user_id)).order_by(table.computed_at.desc(), table.id)
                .limit(MAX_CONTENTS))  # fmt: skip
        db.execute(delete(table).where(*_of(extension, user_id), table.id.not_in(kept)))


def _billing(extension: Extension) -> None:
    from sonara.db.session import session_scope

    with session_scope() as db:
        asker = _asker(db, extension, None)
        providers = [{"ref": str(p.id), "kind": p.kind, "flavor": p.flavor} for p in db.scalars(
            select(StorageProvider).where(StorageProvider.kind != "local").order_by(StorageProvider.id))]  # fmt: skip
        first, last = asker.today - timedelta(days=BILLING_DAYS - 1), asker.today
        found = row(db, asker.extension, None, CHARGES)
        old = list((found.data or {}).get("charges") or []) if found is not None else []
        body = {**asker.body(), "from": first.isoformat(), "to": last.isoformat(), "providers": providers}

    def ask() -> dict[str, Any]:
        if not providers:
            return {"charges": []}
        refs = [p["ref"] for p in providers]
        new: list[Charge] = _ask(asker.extension, body, lambda a: contracts.read_charges(a, providers=refs))
        oldest = (asker.today - timedelta(days=KEEP_DAYS)).isoformat()
        kept = [c for c in old if c["provider"] in refs and oldest <= c["to"] < body["from"]]
        return {"charges": kept + [c.out() for c in new]}

    _keeping(asker, CHARGES, ask)


# --- labels -------------------------------------------------------------------------------------------------------------------


def bucket_key(track_id: uuid.UUID | str) -> str:
    """The row that holds a recording's labels."""
    return f"{LABELS}:{str(track_id)[:2]}"


def _ids_in(db: Session, number: int) -> list[uuid.UUID]:
    """The library's recordings whose id begins with this byte."""
    low = uuid.UUID(int=number << 120)
    stmt = select(Track.id).where(Track.id >= low, Track.deleted_at.is_(None)).order_by(Track.id)
    if number < 255:
        stmt = stmt.where(Track.id < uuid.UUID(int=(number + 1) << 120))
    return list(db.scalars(stmt))


def _round(db: Session, extension: Extension, now: datetime) -> dict[str, Any]:
    """The names, and the round that is being asked: ``{round, values: {id: name}, current: ids of this round, until}``.
    ``until`` (None while recordings are missing) is when everything is asked again.

    A row of labels is ``{track id: [round, label id, …]}``: a recording that was asked in an earlier round keeps its labels
    until its turn comes."""
    found = row(db, extension, None, LABELS)
    data = dict(found.data or {}) if found is not None else {}
    if not data:
        return {"round": 1, "values": {}, "current": [], "until": None}
    if data.get("until") and datetime.fromisoformat(data["until"]) <= now:
        return {**data, "round": int(data["round"]) + 1, "current": [], "until": None}
    return data


def _keep_names(db: Session, extension: Extension, state: dict[str, Any], now: datetime) -> None:
    """Store the names. It is due again at once while recordings are missing, else in an hour (there may be new ones)."""
    _store(db, extension, None, LABELS, data=state, error=None, computed_at=now,
           expires_at=now if state["until"] is None else now + NEW_TRACKS_EVERY)  # fmt: skip


def _unlabelled(db: Session, extension: Extension, current: int, limit: int) -> list[uuid.UUID]:
    """The recordings that have no answer of this round yet. Labels of recordings that are gone are dropped."""
    out: list[uuid.UUID] = []
    for number in range(256):
        ids = _ids_in(db, number)
        found = row(db, extension, None, f"{LABELS}:{number:02x}")
        items = dict((found.data or {}).get("items") or {}) if found is not None else {}
        known = {str(i) for i in ids}
        gone = set(items) - known
        if gone and found is not None:
            found.data = {"items": {k: v for k, v in items.items() if k in known}}
            db.flush()
        out += [i for i in ids if (items.get(str(i)) or [0])[0] != current]
        if len(out) >= limit:
            return out[:limit]
    return out


def _labels(extension: Extension, ctx: jobs.JobContext) -> int:
    """Ask about the recordings without labels, some at a time and not for long: the next tick goes on."""
    from sonara.db.session import session_scope

    started = time.monotonic()
    with session_scope() as db:
        asker = _asker(db, extension, None)
        now = utcnow()
        state = _round(db, asker.extension, now)
        todo = _unlabelled(db, asker.extension, int(state["round"]), MAX_PER_JOB)
    done = 0
    for some in batched(todo, LABEL_BATCH):
        if time.monotonic() - started > LABEL_BUDGET_S:
            break
        state = _label(asker, state, some)
        done += len(some)
        ctx.checkpoint(asked=done, percent=round(100 * done / len(todo)))
    with session_scope() as db:
        now = utcnow()
        if not _still(db, asker):
            raise ExtensionFailed("off", "It was turned off meanwhile.")
        if done == len(todo) and len(todo) < MAX_PER_JOB and state["until"] is None:
            names = {i: state["values"][i] for i in state["current"]}
            state = {**state, "values": names, "until": (now + asker.extension.refresh).isoformat()}
        _keep_names(db, asker.extension, state, now)
    return done


def _label(asker: _Asker, state: dict[str, Any], ids: Sequence[uuid.UUID]) -> dict[str, Any]:
    """Ask about some recordings and store what came back. Returns the names as they are now."""
    from sonara.db.session import session_scope

    extension = asker.extension
    with session_scope() as db:
        found = _recordings(db, ids)
    refs = {f"r{n}": t.pop("id") for n, t in enumerate(found, 1)}
    body = {**asker.body(), "recordings": [{"ref": ref, **t} for ref, t in zip(refs, found, strict=True)]}
    known = {i: state["values"][i] for i in state["current"]}
    try:
        answer: contracts.Labels = _ask(extension, body, lambda a: contracts.read_labels(
            a, refs=list(refs), known=known, multiple=extension.multiple)) if refs else contracts.Labels(known, {})  # fmt: skip
    except ExtensionFailed as exc:
        with session_scope() as db:
            if _still(db, asker):
                _failed(db, extension, None, LABELS, exc, utcnow())
        raise
    buckets: dict[str, dict[str, list[Any]]] = {}
    for ref, track_id in refs.items():
        labels = [state["round"], *answer.labels[ref]]
        buckets.setdefault(bucket_key(track_id), {})[str(track_id)] = labels
    state = {**state, "values": {**state["values"], **answer.values}, "current": sorted(answer.values)}
    with session_scope() as db:
        if not _still(db, asker):
            raise ExtensionFailed("off", "It was turned off meanwhile.")
        now = utcnow()
        for params, items in sorted(buckets.items()):
            before = row(db, extension, None, params)
            merged = {**(((before.data or {}).get("items") or {}) if before is not None else {}), **items}
            _store(
                db,
                extension,
                None,
                params,
                data={"items": merged},
                error=None,
                computed_at=now,
                expires_at=None,
            )
        _keep_names(db, extension, state, now)
    return state


# --- jobs -----------------------------------------------------------------------------------------------------------------


@jobs.handler("extension")
def _run(ctx: jobs.JobContext) -> dict[str, Any]:
    """Ask one extension for one person or for the server. A module that fails is a failed job with a sentence for
    whoever started it; it isn't tried again by the job but by the next tick that finds it due."""
    given = ctx.params
    extension = find(ctx.db, str(given["module_id"]), str(given["key"]))
    if extension is None or extension.problem is not None:
        ctx.fail("The module is turned off, or not installed any more.", code="module_off")
    user_id = ctx.job.user_id
    asked: int | None = None
    ctx.checkpoint()
    try:
        if extension.kind == "metric":
            _metric(extension, user_id, whole=bool(given.get("whole")))
        elif extension.kind == "dimension":
            asked = _labels(extension, ctx)
        elif extension.kind == "billing":
            _billing(extension)
        elif extension.kind in ("widget", "report"):
            _content(extension, user_id, date.fromisoformat(given["from"]), date.fromisoformat(given["to"]))
    except ExtensionFailed as exc:
        ctx.checkpoint()  # a job that was told to begin again does that instead
        ctx.fail(str(exc), code=f"module_{exc.code}")
    return {
        "module_id": extension.module_id,
        "key": extension.key,
        **({"asked": asked} if asked is not None else {}),
    }


def refresh(
    db: Session,
    extension: Extension,
    *,
    user: User | None = None,
    first: date | None = None,
    last: date | None = None,
    whole: bool = True,
    origin: str = "system",
) -> InsightsJob:
    """Have a module asked (again). ``user``: for whom, or who asks for something about the server. ``first`` and
    ``last``: the days of a widget or report. ``whole``: a metric's whole past, not only its last weeks."""
    personal = extension.personal
    params: dict[str, Any] = {"module_id": extension.module_id, "key": extension.key}
    name = f"extension:{user.id if personal and user is not None else 'server'}:{extension.module_id}:{extension.key}"
    if extension.kind in ("widget", "report"):
        if first is None or last is None:
            raise ValueError(f"a {extension.kind} is asked for days")
        params |= {"from": first.isoformat(), "to": last.isoformat()}
        name += f":{first.isoformat()}:{last.isoformat()}"
    elif whole:
        params["whole"] = True
    return jobs.create(
        db, "extension", user_id=user.id if personal and user is not None else None,
        permission=None if personal else extension.keeper, job_key=name, params=params, origin=origin,
        actor_id=user.id if user is not None else None, priority=0 if origin == "user" else -10,
    )  # fmt: skip


@tick.step("extensions.due", order=300)
def _ask_again(db: Session, now: datetime) -> int:
    """Start what is due: numbers, charges and labels. Widgets and reports are asked when somebody opens them."""
    started = 0
    found = offered(db, "metric", "billing", "dimension")
    for extension in found:
        if extension.personal:
            continue
        stored = row(db, extension, None, {"metric": VALUES, "billing": CHARGES}.get(extension.kind, LABELS))
        if _due(stored, now):
            refresh(db, extension, whole=False)
            started += 1
    personal = {e.id: e for e in found if e.personal}
    for user_id, name in _allowed(db, list(personal)):
        if started >= PER_STEP:
            break
        extension = personal[name]
        if _due(row(db, extension, user_id, VALUES), now) and (user := db.get(User, user_id)) is not None:
            refresh(db, extension, user=user, whole=False)
            started += 1
    return started


def _allowed(db: Session, names: Sequence[str]) -> Iterator[tuple[uuid.UUID, str]]:
    """Who turned one of these extensions on, whoever was asked least lately first."""
    if not names:
        return
    stored = UserPreferences.preferences[preferences.KEY]["extensions"]
    asked = (
        select(func.max(InsightsExtensionResult.computed_at))
        .where(InsightsExtensionResult.user_id == UserPreferences.user_id)
        .scalar_subquery()
    )
    stmt = (
        select(UserPreferences.user_id, stored)
        .join(User, User.id == UserPreferences.user_id)
        .where(User.is_active.is_(True), or_(*(stored.has_key(n) for n in names)))
        .order_by(asked.asc().nulls_first(), UserPreferences.user_id)
    )
    for user_id, chosen in db.execute(stmt).all():
        if preferences.get(db, user_id).enabled:
            for name in names:
                if name in (chosen or {}):
                    yield user_id, name


@tick.step("extensions.tidy", every=timedelta(days=1), order=800, always=True)
def _tidy(db: Session, now: datetime) -> int:
    """Forget periods of widgets nobody opened for two weeks, and answers of extensions that modules no longer have or
    that people turned off (a module that came back asks again)."""
    table = InsightsExtensionResult
    result = db.execute(
        delete(table).where(table.kind.in_(("widget", "report")), table.computed_at < now - UNUSED_AFTER)
    )
    removed = int(getattr(result, "rowcount", 0) or 0)
    known = {(e.module_id, e.key): e for e in declared(db)}
    for module_id, key, user_id in db.execute(
        select(table.module_id, table.extension_key, table.user_id).distinct()
    ).all():
        extension = known.get((module_id, key))
        wanted = extension is not None and extension.personal == (user_id is not None)
        if wanted and (user_id is None or choice(db, user_id, cast(Extension, extension)) is not None):
            continue
        same = table.user_id.is_(None) if user_id is None else table.user_id == user_id
        result = db.execute(
            delete(table).where(table.module_id == module_id, table.extension_key == key, same)
        )
        removed += int(getattr(result, "rowcount", 0) or 0)
    return removed


# --- reading ------------------------------------------------------------------------------------------------------------------


def _warning(extension: Extension, found: InsightsExtensionResult | None) -> dict[str, Any] | None:
    if found is None or found.error is None:
        return None
    return registry.warning("module_failed", module=extension.module_name, reason=found.error.get("code"))


def content(
    db: Session, user: User, module_id: str, key: str, first: date, last: date, *, ask: bool = True
) -> dict[str, Any]:
    """A widget or report of a module for some days, as it is stored; ``ask``: have the module asked when it is due.

    ``status``: ``ready`` (``stale``: an older answer, a new one is on its way), ``waiting`` (nothing yet, ``job_id``), ``failed``
    (nothing, and the module failed: ``warning``), ``not_allowed`` (the person hasn't turned it on, or may not see it), ``off``
    (the module is turned off or lacks a permission), ``gone`` (no such extension any more)."""
    out: dict[str, Any] = {
        "module_id": module_id, "module_name": None, "key": key, "kind": None, "label": None, "status": "gone",
        "title": None, "blocks": [], "from": first.isoformat(), "to": last.isoformat(), "computed_at": None,
        "stale": False, "warning": None, "job_id": None,
    }  # fmt: skip
    extension = find(db, module_id, key)
    if extension is None or extension.kind not in ("widget", "report"):
        return out
    out |= {"module_name": extension.module_name, "kind": extension.kind, "label": extension.label}
    if extension.problem is not None:
        return {**out, "status": "off"}
    if not user.has_permission(extension.reader) or (
        extension.personal and choice(db, user.id, extension) is None
    ):
        return {**out, "status": "not_allowed"}
    now = utcnow()
    found = row(db, extension, user.id if extension.personal else None, _content_key(first, last))
    due = _due(found, now)
    if due and ask:
        out["job_id"] = refresh(db, extension, user=user, first=first, last=last, origin="user").id
    out["warning"] = _warning(extension, found)
    if found is None or found.data is None:
        return {**out, "status": "failed" if found is not None and not due else "waiting"}
    blocks = contracts.shown_blocks(found.data, computed_at=found.computed_at, external=extension.module_name)
    return {**out, "status": "ready", "title": found.data.get("title"), "blocks": list(blocks),
            "computed_at": found.computed_at, "stale": due}  # fmt: skip


def fetch(db: Session, user: User, module_id: str, key: str, first: date, last: date) -> dict[str, Any]:
    """:func:`content` for a job that needs the answer now (a report that is being made): the module is asked here when
    its answer is missing or due. Call it with everything committed. Never raises for a module that fails."""
    _nothing_open(db)
    shown = content(db, user, module_id, key, first, last, ask=False)
    if shown["status"] not in ("ready", "waiting") or (shown["status"] == "ready" and not shown["stale"]):
        return shown
    extension = find(db, module_id, key)
    assert extension is not None
    try:
        _content(extension, user.id if extension.personal else None, first, last)
    except ExtensionFailed:
        logger.debug("an Insights extension failed while a report was made", exc_info=True)
    shown = content(db, user, module_id, key, first, last, ask=False)
    return {**shown, "status": "failed"} if shown["status"] == "waiting" else shown


def billing(db: Session) -> list[dict[str, Any]]:
    """What modules say storage providers charged: ``[{module_id, module_name, key, label, provider, from, to, amount,
    currency, final, computed_at}]``, newest first. Reported, never checked by Sonara and never added to its estimates."""
    out = []
    for extension in offered(db, "billing"):
        found = row(db, extension, None, CHARGES)
        for charge in ((found.data or {}).get("charges") or []) if found is not None else []:
            out.append({"module_id": extension.module_id, "module_name": extension.module_name, "key": extension.key,
                        "label": extension.label, **charge, "computed_at": found.computed_at if found else None})  # fmt: skip
    return sorted(out, key=lambda c: (c["to"], c["from"], c["provider"]), reverse=True)


def listing(db: Session, user: User) -> list[dict[str, Any]]:
    """The extensions this person may know of, with their own choice and how the module is doing."""
    chosen = preferences.get(db, user).extensions
    out = []
    for extension in declared(db):
        if not user.has_permission(extension.reader):
            continue
        mine = chosen.get(extension.id) if extension.personal else None
        stored = row(db, extension, user.id if extension.personal else None, {
            "metric": VALUES, "billing": CHARGES, "dimension": LABELS}.get(extension.kind, ""))  # fmt: skip
        out.append({
            "id": extension.id, "module_id": extension.module_id, "module_name": extension.module_name, "key": extension.key,
            "kind": extension.kind, "kind_label": KINDS[extension.kind].label, "label": extension.label,
            "description": extension.description, "personal": extension.personal,
            "inputs": [INPUTS[i].out(i) for i in extension.inputs], "fields": dict(extension.fields),
            "allowed": mine is not None if extension.personal else True,
            "chosen_inputs": mine.inputs if mine is not None else [], "settings": mine.settings if mine is not None else {},
            "available": extension.problem is None, "problem": extension.problem, "unit": extension.unit if
            extension.kind == "metric" else None, "file": extension.file, "can_refresh": extension.problem is None
            and user.has_permission(extension.keeper) and extension.kind != "export",
            "computed_at": stored.computed_at if stored is not None and stored.data is not None else None,
            "warning": _warning(extension, stored),
        })  # fmt: skip
    return out


# --- files --------------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ExportedFile:
    content: bytes
    extension: str  # csv, xlsx, …
    media_type: str


def export_formats(db: Session, user: User) -> list[dict[str, Any]]:
    """The formats modules offer this person: ``[{module_id, module_name, key, label, description, file, media_type,
    allowed}]``. ``allowed`` false: they have to turn it on first (:func:`allow`)."""
    chosen = preferences.get(db, user).extensions
    if not user.has_permission(USE):
        return []
    return [{"module_id": e.module_id, "module_name": e.module_name, "key": e.key, "label": e.label,
             "description": e.description, "file": e.file, "media_type": mf.INSIGHTS_FILES[str(e.file)],
             "allowed": e.id in chosen} for e in offered(db, "export")]  # fmt: skip


def make_file(
    db: Session, user: User, module_id: str, key: str, result: Mapping[str, Any], *, title: str
) -> ExportedFile:
    """Have a module write an answer of the query engine (``InsightsResult``) as a file. From jobs only, with everything
    committed. Raises Forbidden (the person hasn't turned the format on, or the answer is about other people) and
    ExtensionFailed."""
    from sonara.services.insights import export_files
    from sonara.services.insights.query import datasets

    _nothing_open(db)
    extension = find(db, module_id, key)
    if extension is None or extension.kind != "export" or extension.file is None:
        raise NotFound("There is no such format.")
    asked = result["query"]
    dataset = datasets.get(
        asked["dataset"]
    )  # one that isn't there any more can't say whom its numbers are about
    if dataset is None or export_files.about_people(dataset, asked["dimensions"], asked.get("filters")):
        raise Forbidden(export_files.NOT_FOR_MODULES)
    try:
        asker = _asker(db, extension, user.id)
    except ExtensionFailed:
        raise Forbidden(f"Turn on “{extension.label}” of {extension.module_name} first.") from None
    body = {**asker.body(), "title": plain_text(title, 200), **_table(result)}
    data: bytes = _ask(
        asker.extension, body, contracts.read_file, user_id=user.id, max_bytes=client.MAX_BYTES
    )
    return ExportedFile(data, extension.file, mf.INSIGHTS_FILES[extension.file])


def _table(result: Mapping[str, Any]) -> dict[str, Any]:
    """An answer as a plain table: what the person sees, without ids."""
    columns = list(result.get("columns") or ())

    def cell(column: Mapping[str, Any], found: Mapping[str, Any]) -> Any:
        if column["kind"] == "dimension":
            return (found["keys"].get(column["key"]) or {}).get("label")
        return (found["values"].get(column["key"]) or {}).get("value")

    period = result.get("period") or {}
    totals = result.get("totals") or {}
    return {
        "period": {"from": period.get("from"), "to": period.get("to"), "label": period.get("label")},
        "columns": [{"key": c["key"], "label": c["label"], "kind": c["kind"], "unit": c.get("unit"),
                     "basis": c.get("basis")} for c in columns],
        "rows": [[cell(c, r) for c in columns] for r in list(result.get("rows") or ())[:MAX_EXPORT_ROWS]],
        "totals": {k: (v or {}).get("value") for k, v in totals.items()}, "currency": result.get("currency"),
    }  # fmt: skip
