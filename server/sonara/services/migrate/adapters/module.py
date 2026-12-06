"""Module migration adapters (decisions §4): a module declares sources in its manifest (``migration_adapters``, with
the ``migration:adapter`` permission and the ``migration_integration`` capability) and serves the signed calls
``POST /sonara/v1/migration/<key>/<operation>``:

* ``test`` ``{config}`` → ``{ok, detail, version, installation_id, account_ref}``
* ``capabilities`` ``{config}`` → ``{version, categories: {<category>: {level, reason, incremental}}, areas, notes}``
  (narrowed against the declaration: a module can't claim more at run time than its manifest says)
* ``users`` ``{config}`` → ``{users: [{id, name, display_name, is_admin}]}``
* ``records`` ``{config, category, cursor, source_user_id, limit}`` → ``{records: [{type, ...}], cursor, total}``
  (answers are at most 1 MB, so pages are small; ``cursor`` null ends the category)

``config`` holds the source's non-secret settings and the secret fields from its encrypted credential. Records are
validated and turned into the normalized dataclasses (text cleaned, unknown fields dropped); a record that doesn't
fit is an item failure, not a job failure. A compatible third-party adapter needs no change to Sonara.
"""

from __future__ import annotations

import dataclasses
import types
import typing
from collections.abc import Iterator
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.text import plain_text
from sonara.models import Module
from sonara.services.migrate import records as rec
from sonara.services.migrate.adapters.base import (
    AdapterContext,
    BaseAdapter,
    CapabilityReport,
    ConnectionResult,
    Page,
    Scope,
    Support,
)
from sonara.services.migrate.base import SourceUnreachable
from sonara.services.migrate.categories import AREAS, CATEGORIES, DECLARED_LEVELS, INFO, SUPPORT_LEVELS
from sonara.services.modules.manifest import MIGRATION_CAPABILITY, MIGRATION_PERMISSION

PREFIX = "module:"
PATH = "/migration/{key}/{operation}"
PAGE_LIMIT = 500
TIMEOUT_S = 30.0


def adapter_id(module_id: str, key: str) -> str:
    return f"{PREFIX}{module_id}:{key}"


def parse_id(adapter: str) -> tuple[str, str] | None:
    """(module id, key) of ``module:<module id>:<key>``."""
    if not adapter.startswith(PREFIX):
        return None
    module_id, _, key = adapter[len(PREFIX) :].rpartition(":")
    return (module_id, key) if module_id and key else None


class ModuleAdapter(BaseAdapter):
    """One ``migration_adapters`` entry of an enabled module."""

    def __init__(self, module: Module, spec: dict[str, Any]) -> None:
        self.module_id, self.key = module.id, str(spec["key"])
        self.id = adapter_id(module.id, self.key)  # type: ignore[misc]
        self.name = plain_text(spec.get("name") or self.key, 80)  # type: ignore[misc]
        self.description = plain_text(spec.get("description"), 300)
        scope: Scope = "personal" if spec.get("scope") == "personal" else "server"
        self.scopes = (scope,)  # type: ignore[misc]
        self.supported_versions = plain_text(spec.get("supported_versions"), 200) or None  # type: ignore[misc]
        self.limitations = tuple(plain_text(x, 300) for x in spec.get("limitations") or [])  # type: ignore[misc]
        self.config_schema: dict[str, Any] = dict(spec.get("config_schema") or {})
        self.auth_methods = ("module",)  # type: ignore[misc]
        cats: dict[str, Support] = {}
        for category, item in (spec.get("categories") or {}).items():
            if category in CATEGORIES and isinstance(item, dict) and item.get("support") in DECLARED_LEVELS:
                cats[category] = Support(item["support"], plain_text(item.get("reason"), 300) or None,
                                         bool(item.get("incremental")))  # fmt: skip
        self.categories = cats  # type: ignore[misc]
        self.module_name = plain_text(module.name, 100)

    def secret_fields(self) -> list[str]:
        return [k for k, v in self.config_schema.items() if isinstance(v, dict) and v.get("secret")]

    def _module(self, db: Session) -> Module:
        module = db.get(Module, self.module_id)
        if module is None or module.status != "enabled":
            raise SourceUnreachable(
                f"The module {self.module_name} isn't enabled.", details={"reason": "module"}
            )
        return module

    def _config(self, ctx: AdapterContext) -> dict[str, Any]:
        config = dict((ctx.source.settings or {}).get("config") or {})
        if ctx.credential is not None:
            config.update(ctx.credential.extra)
        return {k: v for k, v in config.items() if k in self.config_schema}

    def _call(self, ctx: AdapterContext, operation: str, body: dict[str, Any]) -> dict[str, Any]:
        from sonara.services.modules import client

        module = self._module(ctx.db)
        try:
            return client.call(ctx.db, module, "POST", PATH.format(key=self.key, operation=operation),
                               {"config": self._config(ctx), **body}, kind="call", timeout=TIMEOUT_S,
                               user_id=ctx.user_id)  # fmt: skip
        except client.ModuleCallError as exc:
            raise SourceUnreachable(
                f"{self.module_name}: {exc.message}", details={"reason": "module", "code": exc.code}
            ) from None

    def test(self, ctx: AdapterContext) -> ConnectionResult:
        data = self._call(ctx, "test", {})
        return ConnectionResult(ok=bool(data.get("ok")), detail=plain_text(data.get("detail"), 300) or None,
                                version=plain_text(data.get("version"), 100) or None,
                                installation_id=plain_text(data.get("installation_id"), 128) or None,
                                account_ref=plain_text(data.get("account_ref"), 255) or None)  # fmt: skip

    def detect_version(self, ctx: AdapterContext) -> str | None:
        return self.test(ctx).version

    def capabilities(self, ctx: AdapterContext) -> CapabilityReport:
        report = super().capabilities(ctx)
        data = self._call(ctx, "capabilities", {})
        report.version = plain_text(data.get("version"), 100) or report.version
        for category, item in (data.get("categories") or {}).items():
            if (
                category in report.categories
                and isinstance(item, dict)
                and item.get("level") in SUPPORT_LEVELS
            ):
                report.narrow(category, Support(item["level"], plain_text(item.get("reason"), 300) or None,
                                                bool(item.get("incremental"))))  # fmt: skip
        for area, item in (data.get("areas") or {}).items():
            if area in AREAS and isinstance(item, dict) and item.get("level") in SUPPORT_LEVELS:
                report.areas[area] = Support(item["level"], plain_text(item.get("reason"), 300) or None)
        report.notes = [plain_text(n, 300) for n in (data.get("notes") or [])[:20]]
        return report

    def discover_users(self, ctx: AdapterContext) -> list[Any]:
        data = self._call(ctx, "users", {})
        users = []
        for item in (data.get("users") or [])[:10_000]:
            if isinstance(item, dict) and item.get("id"):
                users.append(rec.UserRecord(source_user_id=rec.source_key(item["id"]),
                                            name=plain_text(item.get("name") or item["id"], 255),
                                            display_name=rec.text(item.get("display_name"), 255),
                                            is_admin=bool(item.get("is_admin"))))  # fmt: skip
        return users

    def iter_records(self, ctx: AdapterContext, category: str, cursor: dict[str, Any] | None, *,
                     source_user_id: str = "") -> Iterator[Page]:  # fmt: skip
        if category not in INFO or not INFO[category].record:
            return  # unknown and bundle-only categories have no module records (the manifest refuses declaring them)
        record_type = INFO[category].record
        while True:
            data = self._call(ctx, "records", {"category": category, "cursor": cursor,
                                               "source_user_id": source_user_id, "limit": PAGE_LIMIT})  # fmt: skip
            items: list[Any] = []
            for raw in data.get("records") or []:
                items.append(_coerce(raw, record_type))
            following = data.get("cursor")
            cursor = following if isinstance(following, dict) and following else None
            total = data.get("total")
            yield Page(records=items, cursor=cursor, total=int(total) if isinstance(total, int) else None)
            if cursor is None:
                return


class InvalidRecord(ValueError):
    """A module record that doesn't fit its type (kept as an item failure)."""


def _coerce(raw: Any, expected: str | None) -> Any:
    """A normalized record from a module's JSON (text cleaned; unknown fields dropped); an :class:`InvalidRecord`
    instance (not raised) when it doesn't fit, so the engine records an item failure."""
    if not isinstance(raw, dict):
        return InvalidRecord("a record must be an object")
    kind = raw.get("type") or expected
    cls = rec.RECORD_TYPES.get(str(kind))
    if cls is None or (expected is not None and kind != expected):
        return InvalidRecord(f"unexpected record type {str(kind)[:40]!r}")
    try:
        return from_json(cls, raw)
    except (TypeError, ValueError, KeyError) as exc:
        return InvalidRecord(str(exc)[:200])


def from_json(cls: type[Any], raw: dict[str, Any]) -> Any:
    """Build a record dataclass from JSON: strings become plain text, nested records are built too."""
    hints = typing.get_type_hints(cls)
    values: dict[str, Any] = {}
    for f in dataclasses.fields(cls):
        if f.name not in raw:
            continue
        values[f.name] = _value(hints[f.name], raw[f.name], f.name)
    return cls(**values)


def _value(hint: Any, value: Any, name: str) -> Any:
    if value is None:
        return None
    origin = typing.get_origin(hint)
    args = typing.get_args(hint)
    if origin in (typing.Union, types.UnionType):
        inner = [a for a in args if a is not type(None)]
        return _value(inner[0], value, name) if len(inner) == 1 else value
    if hint is str:
        limit = (
            rec.PATH_MAX
            if name in ("path",)
            else rec.DESCRIPTION_MAX
            if name == "description"
            else rec.TITLE_MAX
        )
        return plain_text(value, limit)
    if hint is int:
        return int(value)
    if hint is float:
        return float(value)
    if hint is bool:
        return bool(value)
    if hint is datetime:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError(f"{name}: a time with a zone")
        return parsed
    if origin is list:
        (item,) = args
        return [_value(item, v, name) for v in list(value)[:20_000]]
    if origin is dict:
        if not isinstance(value, dict):
            raise ValueError(f"{name}: an object")
        if args and args[1] is str:
            return {plain_text(k, 64): plain_text(v, rec.TITLE_MAX) for k, v in list(value.items())[:50]}
        return {plain_text(k, 64): v for k, v in list(value.items())[:50]}
    if origin is typing.Literal:
        if value not in args:
            raise ValueError(f"{name}: one of {', '.join(map(str, args))}")
        return value
    if dataclasses.is_dataclass(hint) and isinstance(hint, type):
        if not isinstance(value, dict):
            raise ValueError(f"{name}: an object")
        return from_json(hint, value)
    return value


def adapters(db: Session) -> list[ModuleAdapter]:
    """Every migration adapter of enabled modules granted ``migration:adapter`` (and declaring the capability)."""
    from sonara.services.modules import service

    out: list[ModuleAdapter] = []
    for module in db.scalars(select(Module).where(Module.status == "enabled").order_by(Module.name)):
        manifest = module.manifest or {}
        specs = manifest.get("migration_adapters") or []
        if not specs or MIGRATION_CAPABILITY not in (module.capabilities or []):
            continue
        if MIGRATION_PERMISSION not in service.granted(db, module.id):
            continue
        for spec in specs:
            if isinstance(spec, dict) and spec.get("key"):
                out.append(ModuleAdapter(module, spec))
    return out


def find(db: Session, adapter: str) -> ModuleAdapter | None:
    parsed = parse_id(adapter)
    if parsed is None:
        return None
    return next((a for a in adapters(db) if a.module_id == parsed[0] and a.key == parsed[1]), None)


__all__ = ["PATH", "PREFIX", "InvalidRecord", "ModuleAdapter", "adapter_id", "adapters", "find", "from_json",
           "parse_id"]  # fmt: skip
