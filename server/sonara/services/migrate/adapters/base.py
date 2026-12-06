"""The migration adapter protocol (§54.3, decisions §4): what every source type declares and the operations the engine
calls. Built-in adapters subclass :class:`BaseAdapter`; module adapters are :class:`~.module.ModuleAdapter`.

An adapter reads; it never writes to the source. It yields normalized records (``services/migrate/records.py``) in
pages with an opaque cursor the engine checkpoints, so a run resumes where it stopped. Its capability report is its
declaration narrowed by a live probe of the detected source version (``capabilities``), never a static promise.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Literal, Protocol, runtime_checkable

from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import MigrationSource
from sonara.services.migrate.base import NotSupported
from sonara.services.migrate.categories import AREAS, CATEGORIES, SUPPORT_LEVELS

if TYPE_CHECKING:
    from sonara.services.migrate.credentials import ResolvedCredential
    from sonara.services.migrate.http import MigrationHttp
    from sonara.services.settings import MigrationSettings

Scope = Literal["personal", "server"]
Media = Literal["none", "paths", "storage"]
REPORT_VERSION = 1


@dataclass(slots=True)
class Support:
    """One line of a capability report: a §5 level and a plain reason (required unless ``full``)."""

    level: str
    reason: str | None = None
    incremental: bool = False

    def __post_init__(self) -> None:
        if self.level not in SUPPORT_LEVELS:
            raise ValueError(f"unknown support level {self.level!r}")

    def runnable(self) -> bool:
        return self.level in ("full", "partial")


def full(incremental: bool = False) -> Support:
    return Support("full", None, incremental)


def partial(reason: str, incremental: bool = False) -> Support:
    return Support("partial", reason, incremental)


def unsupported(reason: str) -> Support:
    return Support("unsupported", reason)


@dataclass(slots=True)
class CapabilityReport:
    """What a source supports right now (§54.7): per category and per area, from the adapter's declaration narrowed
    by a live probe. Stored on ``migration_sources.capabilities``; re-probed before a preview when older than 24 h."""

    adapter: str
    version: str | None = None
    checked_at: datetime = field(default_factory=utcnow)
    categories: dict[str, Support] = field(default_factory=dict)
    areas: dict[str, Support] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    report_version: int = REPORT_VERSION

    def get(self, category: str) -> Support:
        return self.categories.get(category) or Support("unsupported", "This source doesn't offer it.")

    def to_json(self) -> dict[str, Any]:
        return {"adapter": self.adapter, "version": self.version, "checked_at": self.checked_at.isoformat(),
                "categories": {k: asdict(v) for k, v in self.categories.items()},
                "areas": {k: asdict(v) for k, v in self.areas.items()}, "notes": list(self.notes),
                "report_version": self.report_version}  # fmt: skip

    @classmethod
    def from_json(cls, raw: dict[str, Any] | None) -> CapabilityReport | None:
        if not raw or not raw.get("adapter"):
            return None

        def lines(value: Any, allowed: tuple[str, ...]) -> dict[str, Support]:
            out: dict[str, Support] = {}
            for key, item in (value or {}).items():
                if key in allowed and isinstance(item, dict) and item.get("level") in SUPPORT_LEVELS:
                    out[key] = Support(item["level"], item.get("reason"), bool(item.get("incremental")))
            return out

        checked = raw.get("checked_at")
        return cls(adapter=str(raw["adapter"]), version=raw.get("version"),
                   checked_at=datetime.fromisoformat(checked) if isinstance(checked, str) else utcnow(),
                   categories=lines(raw.get("categories"), CATEGORIES), areas=lines(raw.get("areas"), AREAS),
                   notes=[str(n) for n in raw.get("notes") or []][:50],
                   report_version=int(raw.get("report_version") or REPORT_VERSION))  # fmt: skip

    def narrow(self, category: str, support: Support) -> None:
        """Replace a category's line with a narrower one from a probe (never widens a declaration)."""
        order = {"full": 0, "partial": 1}
        current = self.categories.get(category)
        if current is None or order.get(support.level, 2) >= order.get(current.level, 2):
            self.categories[category] = support


@dataclass(slots=True)
class Page:
    """One page of records and the cursor of the next page (None: done). ``total`` when the source says.
    ``checkpoint`` is the incremental position to keep once the category is done (a high-water mark such as
    ``{"min_ts": ...}``, ``{"viewed_at": ...}``): the engine stores the last one it saw in ``migration_checkpoints``
    and hands it to ``changes_since`` on the next sync. A record that couldn't be read is an exception instance in
    ``records`` (not raised): the engine counts it as an item failure."""

    records: list[Any]
    cursor: dict[str, Any] | None = None
    total: int | None = None
    checkpoint: dict[str, Any] | None = None


@dataclass(slots=True)
class ConnectionResult:
    """Outcome of a connection test: ``installation_id`` scopes the source's ids (server id, or None to use a hash
    of the base URL), ``account_ref`` the account the credential belongs to."""

    ok: bool
    detail: str | None = None
    version: str | None = None
    installation_id: str | None = None
    account_ref: str | None = None


@dataclass(slots=True)
class CategoryEstimate:
    """What a category would do (preview): counts only, nothing written. ``unavailable`` names why it can't run."""

    category: str
    records: int | None = None
    matched: int | None = None
    unmatched: int | None = None
    duplicates: int | None = None
    conflicts: int | None = None
    unsupported: int | None = None
    review: int | None = None
    bytes: int | None = None
    destructive: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    unavailable: str | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class AdapterContext:
    """What an adapter operation gets: the source, its decrypted credential (None without one), an HTTP client under
    the source's network policy (None for file sources), the paths of the source's uploads (in order), the migration
    settings and the person acting. Adapters never keep it past one operation."""

    db: Session
    source: MigrationSource
    settings: MigrationSettings
    credential: ResolvedCredential | None = None
    http: MigrationHttp | None = None
    uploads: list[Path] = field(default_factory=list)
    upload_kinds: list[str] = field(default_factory=list)
    user_id: uuid.UUID | None = None


@runtime_checkable
class Adapter(Protocol):
    """A source type. Attributes describe it (shown before anything runs); operations read from it. Built-in
    adapters subclass :class:`BaseAdapter` (class attributes); module adapters set them per instance."""

    @property
    def id(self) -> str: ...

    @property
    def name(self) -> str: ...

    @property
    def scopes(self) -> tuple[Scope, ...]: ...

    @property
    def auth_methods(self) -> tuple[str, ...]: ...

    @property
    def supported_versions(self) -> str | None: ...

    @property
    def categories(self) -> dict[str, Support]: ...

    @property
    def export_formats(self) -> tuple[str, ...]: ...

    @property
    def media(self) -> Media: ...

    @property
    def rate_limit(self) -> str | None: ...

    @property
    def limitations(self) -> tuple[str, ...]: ...

    @property
    def requirements(self) -> tuple[str, ...]: ...

    @property
    def built(self) -> bool: ...

    def test(self, ctx: AdapterContext) -> ConnectionResult: ...

    def detect_version(self, ctx: AdapterContext) -> str | None: ...

    def discover_libraries(self, ctx: AdapterContext) -> list[Any]: ...

    def discover_users(self, ctx: AdapterContext) -> list[Any]: ...

    def capabilities(self, ctx: AdapterContext) -> CapabilityReport: ...

    def estimate(self, ctx: AdapterContext, category: str, options: dict[str, Any]) -> CategoryEstimate: ...

    def iter_records(self, ctx: AdapterContext, category: str, cursor: dict[str, Any] | None, *,
                     source_user_id: str = "") -> Iterator[Page]: ...  # fmt: skip

    def changes_since(self, ctx: AdapterContext, category: str, checkpoint: dict[str, Any] | None, *,
                      source_user_id: str = "") -> Iterator[Page]: ...  # fmt: skip

    def validate(self, ctx: AdapterContext, record: Any) -> list[str]: ...

    def disconnect(self, ctx: AdapterContext) -> None: ...


class BaseAdapter:
    """Defaults for built-in adapters: override what the source supports. ``built = False`` marks an adapter this
    server can't use (an unfinished one): the registry lists it as unavailable and every operation raises
    :class:`NotSupported`."""

    id: ClassVar[str] = ""
    name: ClassVar[str] = ""
    scopes: ClassVar[tuple[Scope, ...]] = ("server",)
    auth_methods: ClassVar[tuple[str, ...]] = ()
    supported_versions: ClassVar[str | None] = None
    categories: ClassVar[dict[str, Support]] = {}
    export_formats: ClassVar[tuple[str, ...]] = ()
    media: ClassVar[Media] = "none"
    rate_limit: ClassVar[str | None] = None
    limitations: ClassVar[tuple[str, ...]] = ()
    requirements: ClassVar[tuple[str, ...]] = ()
    built: ClassVar[bool] = True

    def _require_built(self) -> None:
        if not self.built:
            raise NotSupported(
                f"The {self.name} source isn't available on this server.",
                details={"feature": f"adapter:{self.id}"},
            )

    def test(self, ctx: AdapterContext) -> ConnectionResult:
        self._require_built()
        return ConnectionResult(ok=True)

    def detect_version(self, ctx: AdapterContext) -> str | None:
        self._require_built()
        return None

    def discover_libraries(self, ctx: AdapterContext) -> list[Any]:
        self._require_built()
        return []

    def discover_users(self, ctx: AdapterContext) -> list[Any]:
        self._require_built()
        return []

    def capabilities(self, ctx: AdapterContext) -> CapabilityReport:
        """The declaration as a report (adapters with a live probe override and narrow it)."""
        self._require_built()
        return CapabilityReport(adapter=self.id, version=ctx.source.detected_version,
                                categories={k: Support(v.level, v.reason, v.incremental)
                                            for k, v in self.categories.items()})  # fmt: skip

    def estimate(self, ctx: AdapterContext, category: str, options: dict[str, Any]) -> CategoryEstimate:
        """Counts without writing (default: unknown counts)."""
        self._require_built()
        return CategoryEstimate(category=category)

    def iter_records(self, ctx: AdapterContext, category: str, cursor: dict[str, Any] | None, *,
                     source_user_id: str = "") -> Iterator[Page]:  # fmt: skip
        self._require_built()
        raise NotSupported(
            f"{self.name} doesn't offer {category}.", details={"feature": f"{self.id}:{category}"}
        )

    def changes_since(self, ctx: AdapterContext, category: str, checkpoint: dict[str, Any] | None, *,
                      source_user_id: str = "") -> Iterator[Page]:  # fmt: skip
        """Only what changed since ``checkpoint`` (default: no change detection; the engine then reconciles fully)."""
        self._require_built()
        raise NotSupported(f"{self.name} can't tell what changed; a full reconciliation runs instead.",
                           details={"feature": f"{self.id}:{category}:incremental"})  # fmt: skip

    def validate(self, ctx: AdapterContext, record: Any) -> list[str]:
        return []

    def disconnect(self, ctx: AdapterContext) -> None:
        """Forget anything held for the source. Never contacts the source to change anything."""
        return


__all__ = [
    "REPORT_VERSION",
    "Adapter",
    "AdapterContext",
    "BaseAdapter",
    "CapabilityReport",
    "CategoryEstimate",
    "ConnectionResult",
    "Page",
    "Support",
    "full",
    "partial",
    "unsupported",
]  # fmt: skip
