"""Source user discovery (builder MS; decisions §17, spec §54.26): the accounts a server source has and what each
one's data the given credentials can read. The mapping actions are MX's (``accounts.py``).

Also registers the approval check that a server or streaming source still answers (``engine.approval_check``): a
migration doesn't start against a source that refuses its credentials or can't be reached.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from sonara.models import MigrationJob, MigrationSource, User
from sonara.services.migrate import engine, sources
from sonara.services.migrate.adapters.base import CapabilityReport
from sonara.services.migrate.base import SourceUnreachable, safe_message
from sonara.services.migrate.categories import PERSONAL_CATEGORIES

# the adapters whose reachability is checked at approval (builder MS's: they read a live source)
CHECKED_ADAPTERS = ("subsonic", "plex", "jellyfin", "emby", "lidarr", "spotify_api", "tidal_api")


@dataclass(slots=True)
class SourceUser:
    source_user_id: str
    name: str
    display_name: str | None = None
    is_admin: bool = False
    readable: dict[str, str] = field(default_factory=dict)  # category -> support level with these credentials


def _levels(report: CapabilityReport) -> dict[str, str]:
    return {c: report.categories[c].level for c in PERSONAL_CATEGORIES if c in report.categories}


def discover(db: Session, user: User, source: MigrationSource) -> list[SourceUser]:
    """The source's accounts (plain text names; never matched to Sonara accounts automatically), each with what the
    source's credentials can read of it (an adapter that knows says per account; otherwise the source's report).
    Reads the source, so only someone who may use it (``sources.require_use``)."""
    sources.require_use(user, source)
    adapter = sources.adapter_of(db, source)
    ctx = sources.context(db, source, user_id=user.id)
    found = list(adapter.discover_users(ctx))
    report = sources.capabilities(db, user, source)
    per_user: dict[str, dict[str, str]] = {}
    access = getattr(adapter, "user_access", None)
    if callable(access) and found:
        per_user = access(ctx, found, report)
    default = _levels(report)
    out: list[SourceUser] = []
    for item in found:
        uid = str(getattr(item, "source_user_id", "") or "")
        if not uid:
            continue
        out.append(SourceUser(source_user_id=uid, name=str(getattr(item, "name", "") or uid)[:300],
                              display_name=getattr(item, "display_name", None),
                              is_admin=bool(getattr(item, "is_admin", False)),
                              readable=dict(per_user.get(uid) or default)))  # fmt: skip
    return out


@engine.approval_check
def check_reachable(db: Session, job: MigrationJob, by: User) -> list[str]:
    """A live source must still answer with its credentials before its migration starts (read-only test)."""
    if job.source_id is None:
        return []
    source = db.get(MigrationSource, job.source_id)
    if source is None or source.adapter not in CHECKED_ADAPTERS or source.state == "disconnected":
        return []
    name = source.name or source.adapter
    try:
        result = sources.adapter_of(db, source).test(sources.context(db, source, user_id=by.id))
    except SourceUnreachable as exc:
        return [f"Sonara can't reach {name}: {safe_message(exc.message, 300)}"]
    if not result.ok:
        return [
            f"{name} refused the connection test: {safe_message(result.detail or 'no reason given', 300)}"
        ]
    return []


__all__ = ["CHECKED_ADAPTERS", "SourceUser", "check_reachable", "discover"]
