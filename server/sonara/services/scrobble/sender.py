"""Sending what waits, one account at a time, and giving a play up only when nothing helps anymore.

One worker at a time sends for an account: it holds the advisory lock ``(46, account)`` on a connection of its own, so
it ends with the process. Every request is one step: the plays are marked ``sending`` and committed, the request goes
out **without a transaction open**, and the answer is written at once. Whatever happens in between, each play is in one
of three places:

* ``waiting``: it didn't leave, or the service said "not now";
* ``sent``, ``refused``, ``expired``: settled, never sent again by itself;
* ``sending`` without a worker: the process died, or the connection ended before an answer. The next run holds the lock,
  so these can only be left over. It asks the service which of them arrived (:meth:`Client.arrived`); the others, or all
  when the service can't be asked, go out again **exactly as before** (same second, same names).

A service that is down, busy or slow makes the whole account wait: 1 minute, then twice as long each time up to 6 hours,
spread by a fifth so accounts don't all come back at the same moment. After 14 days (Last.fm: when the play is 14 days
old) a play is ``expired``. A refused sign-in stops the account until the person connects it again.

Logs and errors hold ids, counts and codes, never a track, a name or a service's own words.
"""

from __future__ import annotations

import logging
import random
import time
import uuid
import zlib
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, or_, select, text, update
from sqlalchemy.orm import Session

from sonara.core.crypto import CredentialDecryptionError
from sonara.core.timeutil import utcnow
from sonara.db.session import get_engine, session_scope
from sonara.models import ScrobbleAccount, ScrobbleItem, Track, User
from sonara.services import demo
from sonara.services.scrobble import accounts, clients, config, queue, registry
from sonara.services.scrobble.clients import base, lastfm
from sonara.services.vault import recovery_mode
from sonara.worker import dispatch

logger = logging.getLogger("sonara.scrobble")

LOCK_CLASS = 46  # advisory locks (46, account); used elsewhere: 29, 34, 38, 40-45
BUDGET_S = 120.0  # a run hands itself on after this
FIRST_WAIT = timedelta(minutes=1)
LONGEST_WAIT = timedelta(hours=6)
KEEP_SENT = timedelta(
    days=90
)  # long enough to recognize them when a migration reads them back (returning.py)
KEEP_NOT_SENT = timedelta(days=30)
OPEN = ("waiting", "sending")

clock = time.monotonic  # tests replace it


def backoff(failures: int, wanted: float | None = None) -> timedelta:
    """How long an account waits after ``failures`` in a row, or the seconds the service ``wanted``."""
    if wanted is not None:
        wait = timedelta(seconds=wanted)
    else:
        wait = min(FIRST_WAIT * 2 ** min(max(failures, 1) - 1, 16), LONGEST_WAIT)
    return wait * random.uniform(1.0, 1.2)  # noqa: S311 - spreading load, not a secret


class _Lock:
    """``(46, account)`` on a connection of its own."""

    def __init__(self, account_id: uuid.UUID) -> None:
        self.key = zlib.crc32(account_id.bytes) & 0x7FFFFFFF
        self.conn: Any = None

    def __enter__(self) -> bool:
        self.conn = get_engine().connect()
        got = bool(self.conn.execute(text("SELECT pg_try_advisory_lock(:c, :k)"),
                                     {"c": LOCK_CLASS, "k": self.key}).scalar())  # fmt: skip
        self.conn.commit()
        if not got:
            self.conn.close()
            self.conn = None
        return got

    def __exit__(self, *exc: object) -> None:
        if self.conn is None:
            return
        try:
            self.conn.execute(text("SELECT pg_advisory_unlock(:c, :k)"), {"c": LOCK_CLASS, "k": self.key})
            self.conn.commit()
        except Exception:
            logger.debug("an account's lock went with its connection")
        finally:
            self.conn.close()


def _may_send(db: Session, account: ScrobbleAccount | None) -> ScrobbleAccount | None:
    if account is None or account.paused or account.status != "connected":
        return None
    if not config.service_on(config.settings(db), account) or recovery_mode.is_active(db):
        return None
    user = db.get(User, account.user_id)
    return account if user is not None and user.is_active and not demo.is_guest(user) else None


def run(account_id: uuid.UUID) -> dict[str, int]:
    """Send what waits for one account. Returns counts of this run."""
    with _Lock(account_id) as free:
        if not free:
            return {}
        run_ = _Run(account_id)
        run_.go()
    return run_.done


class _Run:
    def __init__(self, account_id: uuid.UUID) -> None:
        self.account_id = account_id
        self.done: dict[str, int] = {"sent": 0, "refused": 0, "expired": 0}
        self.asking = False  # finding out about plays nobody knows the fate of

    def go(self) -> None:
        with session_scope() as db:
            account = _may_send(db, db.get(ScrobbleAccount, self.account_id))
            if account is None or (account.retry_at is not None and account.retry_at > utcnow()):
                return
            self.service = registry.SERVICES[account.service]
            unchecked = account.checked_at is None
            try:
                secret = accounts.secret_of(account)
                self.client = clients.for_account(account, secret, config.settings(db))
            except CredentialDecryptionError:
                self._stop(db, account, "sign_in_unreadable", disconnect=True)
                return
            except base.NotSent as exc:
                self._stop(db, account, exc.code, wait=backoff(account.failures + 1))
                return
        started = clock()
        try:
            if unchecked:
                self._check()
            self._left_over()
            while clock() - started < BUDGET_S:
                batch = self._take()
                if not batch:
                    return
                self._send(batch)
            with session_scope() as db:  # more than a run's worth: go on in a new one
                dispatch.enqueue_after_commit(
                    db, queue.SEND_TASK, queue="default", account_id=str(self.account_id)
                )
        except base.ScrobbleError as exc:
            self._failed(exc)

    # -- what ends a run --

    def _stop(self, db: Session, account: ScrobbleAccount, code: str, *, wait: timedelta | None = None,
              disconnect: bool = False) -> None:  # fmt: skip
        now = utcnow()
        account.last_error, account.last_error_at = code, now
        account.failures = min(account.failures + 1, 100)
        account.retry_at = now + wait if wait is not None else None
        if disconnect and account.status != "disconnected":
            account.status = "disconnected"
            _tell(db, account, code)
        logger.info("scrobbling waits", extra={"account_id": str(account.id), "service": account.service,
                                              "reason": code, "failures": account.failures})  # fmt: skip

    def _failed(self, exc: base.ScrobbleError) -> None:
        with session_scope() as db:
            # everything that surely didn't arrive waits again; what nobody knows stays ``sending``
            if not self.asking and not isinstance(exc, base.Unclear):
                db.execute(update(ScrobbleItem).where(ScrobbleItem.account_id == self.account_id,
                                                      ScrobbleItem.status == "sending")
                           .values(status="waiting", sending_at=None))  # fmt: skip
            account = db.get(ScrobbleAccount, self.account_id, with_for_update=True)
            if account is None:
                return
            if isinstance(exc, base.SignInRefused):
                self._stop(db, account, exc.code, disconnect=True)
                return
            wait = backoff(account.failures + 1, getattr(exc, "after", None))
            if isinstance(exc, base.ServerKeyRefused):
                wait = max(wait, timedelta(hours=1))  # an administrator has to act first
            self._stop(db, account, exc.code, wait=wait)

    # -- steps --

    def _check(self) -> None:
        """After a restore: is the sign-in still good, and still this account's?"""
        try:
            name = self.client.check()
        except base.Rejected:  # something answers there, but not this protocol
            raise base.NotSent("unreachable") from None
        with session_scope() as db:
            account = db.get(ScrobbleAccount, self.account_id, with_for_update=True)
            if account is None:
                return
            if name.lower() != account.external_user.lower():
                raise base.SignInRefused()
            account.checked_at = utcnow()

    def _left_over(self) -> None:
        """Plays a worker was sending when it stopped, or whose answer got lost. While the service can't say, they
        stay as they are."""
        self.asking = True
        while True:
            with session_scope() as db:
                rows = list(db.scalars(
                    select(ScrobbleItem)
                    .where(ScrobbleItem.account_id == self.account_id, ScrobbleItem.status == "sending")
                    .order_by(ScrobbleItem.started_at, ScrobbleItem.id).limit(self.service.batch)
                ))  # fmt: skip
                plays = [(r.id, _wire(r)) for r in rows if r.kind == "play"]
                loves = [r.id for r in rows if r.kind == "love"]  # saying it again changes nothing
            if not rows:
                self.asking = False
                return
            arrived = self.client.arrived([p for _, p in plays]) if plays else None
            with session_scope() as db:
                there = {plays[i][0] for i in arrived or ()}
                self._settle(db, dict.fromkeys(there, base.SENT))
                again = [i for i, _ in plays if i not in there] + loves
                db.execute(update(ScrobbleItem).where(ScrobbleItem.id.in_(again), ScrobbleItem.status == "sending")
                           .values(status="waiting", sending_at=None))  # fmt: skip

    def _take(self) -> list[tuple[uuid.UUID, str, dict[str, Any]]]:
        """Mark the next plays as ``sending`` (or one loved track) and give what to send."""
        now = utcnow()
        with session_scope() as db:
            account = _may_send(db, db.get(ScrobbleAccount, self.account_id))
            if account is None:
                return []
            gone = db.execute(
                update(ScrobbleItem)
                .where(ScrobbleItem.account_id == self.account_id, ScrobbleItem.status == "waiting",
                       ScrobbleItem.expires_at <= now)
                .values(status="expired", reason="expired", finished_at=now)
            )  # fmt: skip
            self.done["expired"] += int(getattr(gone, "rowcount", 0) or 0)
            waiting = (
                select(ScrobbleItem)
                .where(ScrobbleItem.account_id == self.account_id, ScrobbleItem.status == "waiting")
                .order_by(ScrobbleItem.started_at, ScrobbleItem.id)
                .with_for_update(skip_locked=True)
            )
            rows = list(
                db.scalars(waiting.where(ScrobbleItem.kind == "play").limit(self.service.batch))
            ) or list(db.scalars(waiting.where(ScrobbleItem.kind == "love").limit(1)))
            for row in rows:
                row.status, row.sending_at, row.attempts = "sending", now, min(row.attempts + 1, 30_000)
            return [(r.id, r.kind, _wire(r)) for r in rows]

    def _send(self, batch: list[tuple[uuid.UUID, str, dict[str, Any]]]) -> None:
        if batch[0][1] == "love":
            item_id, _, track = batch[0]
            outcome = self.client.love(track, bool(track.get("loved")))
            self._answered({item_id: outcome})
            return
        stack = [batch]
        while stack:
            part = stack.pop()
            try:
                outcomes = self.client.submit([p for _, _, p in part])
            except base.Rejected:
                if len(part) == 1:
                    outcomes = [base.Outcome("refused", "not_valid")]
                else:  # one of them isn't valid: each half by itself, the older plays first
                    half = len(part) // 2
                    stack += [part[half:], part[:half]]
                    continue
            self._answered(dict(zip((i for i, _, _ in part), outcomes, strict=True)))

    def _answered(self, outcomes: dict[uuid.UUID, base.Outcome]) -> None:
        later = next((o.reason for o in outcomes.values() if o.status == "waiting"), None)
        with session_scope() as db:
            self._settle(db, outcomes)
        if later is not None:
            raise base.NotSent(later, after=lastfm.DAILY_LIMIT_PAUSE_S)

    def _settle(self, db: Session, outcomes: dict[uuid.UUID, base.Outcome]) -> None:
        """Write what became of plays that were ``sending`` (a row that was deleted or used again meanwhile stays)."""
        if not outcomes:
            return
        now = utcnow()
        groups: dict[base.Outcome, list[uuid.UUID]] = {}
        for item_id, outcome in outcomes.items():
            groups.setdefault(outcome, []).append(item_id)
        sent = 0
        for outcome, ids in groups.items():
            values: dict[str, Any] = {"status": outcome.status, "reason": outcome.reason, "sending_at": None,
                                      "finished_at": None if outcome.status == "waiting" else now}  # fmt: skip
            if outcome.status == "sent":
                values["payload"] = {}  # the names aren't needed anymore
            changed = db.execute(update(ScrobbleItem).where(ScrobbleItem.id.in_(ids), ScrobbleItem.status == "sending")
                                 .values(**values))  # fmt: skip
            number = int(getattr(changed, "rowcount", 0) or 0)
            if outcome.status in self.done:
                self.done[outcome.status] += number
            sent += number if outcome.status == "sent" else 0
        account = db.get(ScrobbleAccount, self.account_id, with_for_update=True)
        if account is None:
            return
        account.failures, account.retry_at = 0, None
        account.last_error, account.last_error_at = None, None
        account.checked_at = account.checked_at or now
        if sent:
            account.last_sent_at = now
            account.sent_count += sent


def _wire(row: ScrobbleItem) -> dict[str, Any]:
    """What a client sends for a row: the names as queued, and the start in whole seconds (both services' precision)."""
    return {**row.payload, "started": int(row.started_at.timestamp())}


def _tell(db: Session, account: ScrobbleAccount, code: str) -> None:
    """One notification when an account stops for good: otherwise people notice weeks of missing plays. It names the
    service, never the account or the address of somebody's own server."""
    from sonara.services import notifications

    name = "Your scrobbling server" if account.base_url else registry.SERVICES[account.service].name
    notifications.notify(
        db, account.user_id, "scrobbling", f"{name} needs to be connected again", registry.sentence(code, name) or "",
        data={"kind": "scrobbling_disconnected", "account_id": str(account.id)}, group_key=f"scrobbling:{account.id}",
    )  # fmt: skip


# --- now playing --------------------------------------------------------------------------------------------------


def now_playing(account_id: uuid.UUID, track_id: uuid.UUID, started_at: datetime) -> bool:
    """Tell a service what plays. Best effort, and never a judgement about the account: a sign-in that is refused shows
    when the play itself is sent."""
    with session_scope() as db:
        account = _may_send(db, db.get(ScrobbleAccount, account_id))
        track = db.get(Track, track_id)
        if account is None or not account.now_playing or account.checked_at is None or track is None:
            return False
        if utcnow() - started_at > timedelta(milliseconds=track.duration_ms or 600_000):
            return False  # it's over
        names = queue.names(track, account.service)
        if not names.get("artist"):
            return False
        try:
            client = clients.for_account(account, accounts.secret_of(account), config.settings(db))
        except (CredentialDecryptionError, base.ScrobbleError):
            return False
    try:
        client.now_playing(names)
    except base.ScrobbleError as exc:
        logger.debug("now playing wasn't taken", extra={"reason": exc.code})
        return False
    return True


# --- the schedule -------------------------------------------------------------------------------------------------


def tick() -> dict[str, int]:
    """Every five minutes: start what is due (a message that got lost, an account whose wait is over, plays a worker
    left ``sending``) and forget what is old. Two indexed lookups when nobody scrobbles."""
    now = utcnow()
    with session_scope() as db:
        due = list(db.scalars(
            select(ScrobbleAccount.id)
            .where(
                ScrobbleAccount.status == "connected",
                ScrobbleAccount.paused.is_(False),
                or_(ScrobbleAccount.retry_at.is_(None), ScrobbleAccount.retry_at <= now),
                select(ScrobbleItem.id).where(ScrobbleItem.account_id == ScrobbleAccount.id,
                                              ScrobbleItem.status.in_(OPEN)).exists(),
            )
            .order_by(func.random()).limit(500)
        ))  # fmt: skip
        for account_id in due:
            dispatch.enqueue_after_commit(db, queue.SEND_TASK, queue="default", account_id=str(account_id))
        # a disconnected, paused or busy account never gets to its own: its old plays expire here
        expired = db.execute(update(ScrobbleItem).where(ScrobbleItem.status == "waiting", ScrobbleItem.expires_at <= now)
                             .values(status="expired", reason="expired", finished_at=now))  # fmt: skip
        removed = db.execute(delete(ScrobbleItem).where(or_(
            (ScrobbleItem.status == "sent") & (ScrobbleItem.finished_at < now - KEEP_SENT),
            ScrobbleItem.status.in_(("refused", "expired")) & (ScrobbleItem.finished_at < now - KEEP_NOT_SENT),
        )))  # fmt: skip
    return {"started": len(due), "expired": int(getattr(expired, "rowcount", 0) or 0),
            "removed": int(getattr(removed, "rowcount", 0) or 0)}  # fmt: skip
