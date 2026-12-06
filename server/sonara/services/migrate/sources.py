"""Migration sources (decisions §3): a connected server, account, folder, bucket or set of uploaded exports, with its
encrypted credential, its capability report and its path mappings.

Who may connect what (decisions §2): ``personal`` sources (uploads, a ListenBrainz or Last.fm name, a Spotify or TIDAL
connection) with ``migration.use``; ``server`` sources (a URL with credentials, folders, storage locations, beets
exports) with ``migration.manage``. A person sees and uses only their own sources; ``migration.manage`` sees every
source and uses every server source, but a personal source (its credential, uploads and data) is used only by its
owner, administrators included: they may see, disconnect and roll back, never plan, test or read it. The credential goes straight into ``migration_source_credentials`` (encrypted) and never comes back: answers
carry only its kind, a hint and dates (:func:`out`).

:func:`test` checks the connection (version, installation id, account), :func:`capabilities` returns the live report
(cached for 24 hours on the source; a preview re-probes an older one), :func:`disconnect` deletes the credential and
marks the source disconnected without ever contacting it to change anything (MX48). Rows are kept: mappings stay
scoped to them, so a later reconnection matches the same items again.

:func:`context` builds the :class:`~sonara.services.migrate.adapters.base.AdapterContext` every adapter operation gets.

How each source type connects is its adapter's ``auth_methods`` (:data:`AUTH_METHODS`; the Migration center picks its
connection form from them, docs/API.md "Connecting a source"):

* ``upload``: made of the person's uploads (``upload_ids``); no credential.
* ``username``: ``account_ref`` names the account at a public service (Last.fm, ListenBrainz); no credential.
* ``api_key``, ``token``, ``password``: a credential of that kind (a password's user name in ``credential.extra``
  ``username``).
* ``oauth``: the person's own streaming connection (``provider_account_id``, else theirs); no credential.
* ``plex_pin``: Plex's sign-in once the source exists (``…/plex/pin``) stores a ``token`` credential.
* ``path``: a folder, ``settings.path`` inside the library bases, or an existing library (``library_root_id``).
* ``storage_location``: a Sonara Storage location (``storage_location_id``).
* ``module``: a module's ``config_schema``: plain fields in ``settings.config``, secret ones in ``credential.extra``.

A credential whose kind the adapter doesn't sign in with is refused (422 ``credential.kind``), and so is any
credential for a source type that takes none (:func:`credential_kinds`).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import uuid
from dataclasses import asdict, dataclass, is_dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.errors import Conflict, Forbidden, NotFound, PathNotAllowed, ValidationFailed
from sonara.core.paths import safe_join
from sonara.core.text import plain_text
from sonara.core.timeutil import utcnow
from sonara.models import (
    LibraryRoot,
    MigrationJob,
    MigrationPathMapping,
    MigrationSource,
    ProviderAccount,
    StorageLocation,
    User,
)
from sonara.models.migrate import JOB_ACTIVE, PATH_STYLES, UNICODE_FORMS
from sonara.services import audit
from sonara.services.migrate import credentials, http, uploads
from sonara.services.migrate.adapters import registry
from sonara.services.migrate.adapters.base import Adapter, AdapterContext, CapabilityReport, ConnectionResult
from sonara.services.migrate.base import NotSupported, SourceUnreachable, safe_message, settings

CAPABILITY_MAX_AGE = timedelta(hours=24)
MAX_PATH_MAPPINGS = 50
AUTH_METHODS = ("upload", "username", "api_key", "token", "password", "oauth", "plex_pin", "path",
                "storage_location", "module")  # fmt: skip
CREDENTIAL_METHODS = ("api_key", "token", "password")
MAX_SETTINGS = 64 * 1024  # serialized, as plans and templates (the request schema caps the body the same way)
_SECRET_SETTING = (
    "password",
    "token",
    "secret",
    "api_key",
    "apikey",
    "key",
    "salt",
    "credential",
    "authorization",
)


@dataclass(slots=True)
class CredentialInput:
    """A credential as the connection form sends it (stored encrypted at once, never returned)."""

    kind: str
    secret: str | None = None
    extra: dict[str, str] | None = None
    ca_pem: str | None = None
    remove_after: str | None = None  # never | completion | timestamp (None: the default for the kind)
    expires_at: datetime | None = None


def can_see(user: User, source: MigrationSource) -> bool:
    """The owner sees a source; ``migration.manage`` sees every source."""
    return source.owner_id == user.id or user.has_permission("migration.manage")


def can_use(user: User, source: MigrationSource) -> bool:
    """Whether the person may plan, preview and run migrations from it, or read its data: a personal source only by
    its owner (administrators included: another person's data reaches Sonara only through a server source and an
    explicit user mapping, decisions §2/§17); a server source by ``migration.manage``."""
    if source.scope == "personal":
        return source.owner_id == user.id and user.has_permission("migration.use")
    return user.has_permission("migration.manage")


def require_use(user: User, source: MigrationSource) -> MigrationSource:
    """:func:`can_use` or 403 (the person can see the source, so it isn't hidden)."""
    if not can_use(user, source):
        if source.scope == "personal":
            raise Forbidden("Only the person who connected a personal source can use it.")
        raise Forbidden("Only an administrator can migrate from this source.")
    return source


def get_for(db: Session, user: User, source_id: uuid.UUID) -> MigrationSource:
    source = db.get(MigrationSource, source_id)
    if source is None or not can_see(user, source):
        raise NotFound("Migration source not found.")
    return source


def list_sources(db: Session, user: User, *, everyone: bool = False, include_disconnected: bool = True,
                 limit: int = 200) -> list[MigrationSource]:  # fmt: skip
    query = select(MigrationSource)
    if not (everyone and user.has_permission("migration.manage")):
        query = query.where(MigrationSource.owner_id == user.id)
    if not include_disconnected:
        query = query.where(MigrationSource.state != "disconnected")
    return list(db.scalars(query.order_by(MigrationSource.created_at.desc()).limit(max(1, min(limit, 500)))))


def adapter_of(db: Session, source: MigrationSource) -> Adapter:
    """The source's adapter (``NotSupported`` when its module adapter went away or it isn't available)."""
    return registry.get(source.adapter, db)


def credential_kinds(adapter: Adapter) -> tuple[str, ...]:
    """The credential kinds a source type signs in with (empty: it takes no credential). Plex's sign-in stores a
    ``token``; a module's secret settings ride in a credential of any kind."""
    methods = tuple(adapter.auth_methods)
    if "module" in methods:
        return CREDENTIAL_METHODS
    kinds = [m for m in CREDENTIAL_METHODS if m in methods]
    if "plex_pin" in methods and "token" not in kinds:
        kinds.append("token")
    return tuple(kinds)


SIGNS_IN = frozenset({"api_key", "token", "password", "plex_pin"})
NO_CREDENTIAL = ("This source has no credential any more (it was deleted when its migration finished). Give it a new "
                 "one on the source's page first.")  # fmt: skip


def credential_missing(db: Session, source: MigrationSource) -> bool:
    """Whether a server source that can only be read with a credential has none (or only a CA certificate): deleted
    when the migration that used it finished, or Plex's sign-in never completed. Nothing can be read from it until a
    new one is given (``update``)."""
    try:
        methods = set(adapter_of(db, source).auth_methods)
    except (NotSupported, NotFound):
        return False
    if not methods or not methods <= SIGNS_IN:
        return False
    row = credentials.get(db, source.id)
    return row is None or row.secret_encrypted is None


def require_credential(db: Session, source: MigrationSource) -> None:
    """409 ``no_credential`` when :func:`credential_missing`."""
    if credential_missing(db, source):
        raise Conflict(NO_CREDENTIAL, details={"reason": "no_credential", "source_id": str(source.id)})


def _check_credential(adapter: Adapter, credential: CredentialInput) -> None:
    kinds = credential_kinds(adapter)
    if not kinds:
        raise ValidationFailed({"credential": [f"{adapter.name} sources take no credential"]})
    if credential.kind not in kinds:
        raise ValidationFailed({"credential.kind": [f"{adapter.name} signs in with {' or '.join(kinds)}"]})


def _storage_location(db: Session, user: User, location_id: uuid.UUID) -> uuid.UUID:
    if not user.has_permission("migration.manage") or db.get(StorageLocation, location_id) is None:
        raise ValidationFailed({"storage_location_id": ["a storage location (administrators only)"]})
    return location_id


def _library_root(db: Session, user: User, root_id: uuid.UUID) -> uuid.UUID:
    if not user.has_permission("migration.manage") or db.get(LibraryRoot, root_id) is None:
        raise ValidationFailed({"library_root_id": ["a library folder (administrators only)"]})
    return root_id


def _imported(db: Session, source: MigrationSource) -> bool:
    """Whether a migration from the source was ever approved (it may have written data scoped to its account)."""
    found = db.scalar(select(MigrationJob.id).where(MigrationJob.source_id == source.id,
                                                    MigrationJob.approved_at.is_not(None)).limit(1))  # fmt: skip
    return found is not None


def _clean_settings(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Non-secret settings only (``config`` for module adapters, ``tls_verify``, library choices…)."""
    out: dict[str, Any] = {}
    for key, value in (raw or {}).items():
        lowered = str(key).lower()
        if any(lowered == bad or lowered.endswith(f"_{bad}") for bad in _SECRET_SETTING):
            raise ValidationFailed(
                {f"settings.{key}": ["put secrets in the credential fields, not the settings"]}
            )
        if key == "config" and isinstance(value, dict):
            for inner in value:
                low = str(inner).lower()
                if any(low == bad or low.endswith(f"_{bad}") for bad in _SECRET_SETTING):
                    raise ValidationFailed(
                        {f"settings.config.{inner}": ["put secrets in the credential fields"]}
                    )
        out[str(key)[:64]] = value
    if "tls_verify" in out and not isinstance(out["tls_verify"], bool):
        raise ValidationFailed({"settings.tls_verify": ["true or false"]})
    if len(json.dumps(out, separators=(",", ":"), default=str).encode("utf-8")) > MAX_SETTINGS:
        raise ValidationFailed({"settings": [f"at most {MAX_SETTINGS // 1024} KB"]})
    return out


def _base_url(db: Session, source: MigrationSource, raw: str) -> str:
    """A base URL checked against the network policy; a refused one is a validation error of the field (422), not an
    unreachable source."""
    try:
        return http.validate_base_url(raw, http.policy_for(db, source))
    except SourceUnreachable as exc:
        raise ValidationFailed({"base_url": [exc.message]}) from exc


def installation_key(base_url: str) -> str:
    """The installation id of a source without its own server id: a sha256 of its normalized base URL."""
    return hashlib.sha256(base_url.strip().rstrip("/").lower().encode("utf-8")).hexdigest()


def create(
    db: Session,
    user: User,
    *,
    adapter: str,
    name: str | None = None,
    scope: str | None = None,
    base_url: str | None = None,
    account_ref: str | None = None,
    settings_: dict[str, Any] | None = None,
    upload_ids: list[uuid.UUID] | None = None,
    provider_account_id: uuid.UUID | None = None,
    storage_location_id: uuid.UUID | None = None,
    library_root_id: uuid.UUID | None = None,
    credential: CredentialInput | None = None,
) -> MigrationSource:
    """Connect a source. Checks who may connect it, the address against the network policy, the uploads and linked
    rows' ownership; stores the credential encrypted. Doesn't contact the source (``test`` does)."""
    found = registry.get(adapter, db)
    if not found.built:
        raise NotSupported(f"The {found.name} source isn't available on this server.",
                           details={"feature": f"adapter:{found.id}"})  # fmt: skip
    if not registry.allowed(user, found):
        raise Forbidden("Only an administrator can connect this kind of source.")
    if scope is None:
        scope = "personal" if "personal" in found.scopes and not (base_url and user.has_permission("migration.manage")) \
            else found.scopes[0]  # fmt: skip
    if scope not in found.scopes:
        raise ValidationFailed({"scope": [f"this source can be {' or '.join(found.scopes)}"]})
    if scope == "server" and not user.has_permission("migration.manage"):
        raise Forbidden("Only an administrator can connect a server source.")
    source = MigrationSource(adapter=found.id, owner_id=user.id, scope=scope,
                             name=plain_text(name or found.name, 200) or found.name)  # fmt: skip
    if base_url:
        if scope != "server":
            raise ValidationFailed({"base_url": ["personal sources reach their service's own address only"]})
        source.base_url = _base_url(db, source, base_url)
        source.installation_id = installation_key(source.base_url)
    source.account_ref = plain_text(account_ref, 255) or None
    source.settings = _clean_settings(settings_)
    if upload_ids:
        rows = uploads.require_ready(db, user, list(upload_ids))
        source.upload_ids = [u.id for u in rows]
        if rows and rows[0].sha256:
            source.installation_id = rows[0].sha256
    if provider_account_id is not None:
        account = db.get(ProviderAccount, provider_account_id)
        if account is None or account.user_id != user.id:
            raise ValidationFailed({"provider_account_id": ["one of your own connections"]})
        source.provider_account_id = account.id
    if storage_location_id is not None:
        source.storage_location_id = _storage_location(db, user, storage_location_id)
    if library_root_id is not None:
        source.library_root_id = _library_root(db, user, library_root_id)
    if credential is not None:
        _check_credential(found, credential)
    db.add(source)
    db.flush()
    if credential is not None:
        _store_credential(db, source, credential)
    audit.record(db, "migration.source_created", actor=user, target_type="migration_source", target_id=source.id,
                 details={"adapter": source.adapter, "scope": source.scope})  # fmt: skip
    return source


def _store_credential(db: Session, source: MigrationSource, cred: CredentialInput) -> None:
    remove_after = cred.remove_after
    if remove_after is None:
        keep = settings(db).keep_credentials_default
        remove_after = "completion" if cred.kind == "password" and not keep else "never"
    credentials.store(db, source, kind=cred.kind, secret=cred.secret, extra=cred.extra, ca_pem=cred.ca_pem,  # type: ignore[arg-type]
                      remove_after=remove_after, expires_at=cred.expires_at)  # type: ignore[arg-type]  # fmt: skip


def update(db: Session, user: User, source: MigrationSource, *, name: str | None = None,
           settings_: dict[str, Any] | None = None, base_url: str | None = None, account_ref: str | None = None,
           upload_ids: list[uuid.UUID] | None = None, storage_location_id: uuid.UUID | None = None,
           library_root_id: uuid.UUID | None = None, credential: CredentialInput | None = None) -> MigrationSource:  # fmt: skip
    """Change a source's name, settings, address, account, uploads, folder, storage location or credential (a personal
    source: its owner only; a server source: its owner or a manager). The account (``account_ref``) can be corrected
    only until a migration from the source was approved: what it imported is scoped to that account, so another
    account is another source."""
    if source.scope == "personal" and source.owner_id != user.id:
        raise Forbidden("Only the person who connected a personal source can change it.")
    if source.owner_id != user.id and not user.has_permission("migration.manage"):
        raise Forbidden("Only the source's owner or an administrator can change it.")
    if credential is not None:
        _check_credential(adapter_of(db, source), credential)
    if name is not None:
        source.name = plain_text(name, 200) or source.name
    if settings_ is not None:
        source.settings = _clean_settings(settings_)
    if base_url is not None:
        if source.scope != "server":
            raise ValidationFailed({"base_url": ["personal sources reach their service's own address only"]})
        source.base_url = _base_url(db, source, base_url)
        source.installation_id = installation_key(source.base_url)
        source.capabilities, source.capabilities_checked_at = {}, None
    if account_ref is not None and (plain_text(account_ref, 255) or None) != source.account_ref:
        if _imported(db, source):
            raise Conflict("A migration from this source already imported data for its account. Connect a new "
                           "source for another account.", details={"reason": "account_in_use"})  # fmt: skip
        source.account_ref = plain_text(account_ref, 255) or None
        source.capabilities, source.capabilities_checked_at = {}, None
    if upload_ids is not None:
        rows = uploads.require_ready(db, user, list(upload_ids))
        source.upload_ids = [u.id for u in rows]
        source.capabilities, source.capabilities_checked_at = {}, None
    if storage_location_id is not None:
        source.storage_location_id = _storage_location(db, user, storage_location_id)
        source.capabilities, source.capabilities_checked_at = {}, None
    if library_root_id is not None:
        source.library_root_id = _library_root(db, user, library_root_id)
        source.capabilities, source.capabilities_checked_at = {}, None
    if credential is not None:
        _store_credential(db, source, credential)
        source.capabilities, source.capabilities_checked_at = {}, None
    if source.state == "disconnected" and (credential is not None or upload_ids):
        source.state, source.disconnected_at = "active", None
    audit.record(db, "migration.source_updated", actor=user, target_type="migration_source", target_id=source.id,
                 details={"credential_replaced": credential is not None})  # fmt: skip
    db.flush()
    return source


def context(db: Session, source: MigrationSource, *, user_id: uuid.UUID | None = None) -> AdapterContext:
    """What an adapter operation gets: the decrypted credential, an HTTP client under the source's network policy
    (secrets redacted from its errors), the paths and kinds of the source's ready uploads, the settings."""
    credential = credentials.resolve(db, source)
    client = http.for_source(db, source, secrets=credential.values() if credential else (),
                             ca_pem=credential.ca_pem if credential else None)  # fmt: skip
    paths, kinds = [], []
    from sonara.models import MigrationUpload

    for upload_id in source.upload_ids or []:
        upload = db.get(MigrationUpload, upload_id)
        if upload is None or upload.state != "ready" or not upload.stored_path:
            continue
        paths.append(safe_join(get_settings().data_dir, upload.stored_path))
        kinds.append(upload.detected_kind)
    return AdapterContext(db=db, source=source, settings=settings(db), credential=credential, http=client,
                          uploads=paths, upload_kinds=kinds, user_id=user_id or source.owner_id)  # fmt: skip


def test(db: Session, user: User, source: MigrationSource) -> ConnectionResult:
    """Check the connection (read-only): version, installation id, account. Records the outcome on the source.
    Personal sources: their owner only (:func:`require_use`)."""
    require_use(user, source)
    adapter = adapter_of(db, source)
    ctx = context(db, source, user_id=user.id)
    try:
        result = adapter.test(ctx)
    except SourceUnreachable as exc:
        result = ConnectionResult(ok=False, detail=safe_message(exc.message))
    source.last_tested_at = utcnow()
    if result.ok:
        source.state, source.last_error = "active", None
        source.detected_version = plain_text(result.version, 100) or source.detected_version
        if result.installation_id:
            source.installation_id = plain_text(result.installation_id, 128)
        if result.account_ref:
            source.account_ref = plain_text(result.account_ref, 255)
    else:
        source.state = "error"
        source.last_error = safe_message(result.detail or "The connection test failed.")
    db.flush()
    return result


def libraries(db: Session, user: User, source: MigrationSource) -> list[dict[str, Any]]:
    """The source's libraries (music sections, folders, buckets) as the adapter reports them, for the wizard's library
    step and path mapping: ``[{source_id, name, kind, paths, item_count}]`` (``LibraryRecord``; ``paths`` are the
    source's own, as it reports them). Read-only; personal sources: their owner only."""
    require_use(user, source)
    adapter = adapter_of(db, source)
    found = adapter.discover_libraries(context(db, source, user_id=user.id))
    return [
        asdict(item) if is_dataclass(item) and not isinstance(item, type) else dict(item) for item in found
    ]


def capabilities(
    db: Session, user: User | None, source: MigrationSource, *, refresh: bool = False
) -> CapabilityReport:
    """The source's capability report: the stored one when fresh (under 24 hours) unless ``refresh``, else a live
    probe (the adapter's declaration narrowed by what the source answers), stored on the source. Only someone who
    may use the source (:func:`can_use`; ``user`` None: the engine) probes it; others see the stored report."""
    stored = CapabilityReport.from_json(source.capabilities)
    fresh = (
        source.capabilities_checked_at is not None
        and utcnow() - source.capabilities_checked_at < CAPABILITY_MAX_AGE
    )
    if stored is not None and fresh and not refresh:
        return stored
    if user is not None and not can_use(user, source):
        if stored is not None:
            return stored
        require_use(user, source)
    adapter = adapter_of(db, source)
    report = adapter.capabilities(context(db, source, user_id=user.id if user else None))
    source.capabilities, source.capabilities_checked_at = report.to_json(), report.checked_at
    if report.version:
        source.detected_version = plain_text(report.version, 100)
    db.flush()
    return report


def disconnect(db: Session, user: User, source: MigrationSource) -> MigrationSource:
    """Forget the credential and stop using the source; never contacts it to change anything. Refused while one of its
    jobs is active. The row, its mappings and history stay."""
    if source.owner_id != user.id and not user.has_permission("migration.manage"):
        raise Forbidden("Only the source's owner or an administrator can disconnect it.")
    active = db.scalar(select(MigrationJob.id).where(MigrationJob.source_id == source.id,
                                                     MigrationJob.state.in_(JOB_ACTIVE)).limit(1))  # fmt: skip
    if active is not None:
        raise Conflict(
            "A migration from this source is still active. Stop it first.", details={"job_id": str(active)}
        )
    # an adapter that can't be loaded any more (a module turned off) is no reason to keep a credential
    with contextlib.suppress(Exception):
        adapter_of(db, source).disconnect(
            AdapterContext(db=db, source=source, settings=settings(db), user_id=user.id)
        )
    credentials.delete_for(db, source.id)
    source.state, source.disconnected_at = "disconnected", utcnow()
    audit.record(db, "migration.source_disconnected", actor=user, target_type="migration_source",
                 target_id=source.id, details={"adapter": source.adapter})  # fmt: skip
    db.flush()
    return source


# --- path mappings (decisions §6; the mapping logic is MA's paths.py) -------------------------------------------


def path_mappings(db: Session, source: MigrationSource) -> list[MigrationPathMapping]:
    return list(db.scalars(select(MigrationPathMapping).where(MigrationPathMapping.source_id == source.id)
                           .order_by(MigrationPathMapping.position, MigrationPathMapping.id)))  # fmt: skip


def set_path_mappings(db: Session, user: User, source: MigrationSource, rows: list[dict[str, Any]]
                      ) -> list[MigrationPathMapping]:  # fmt: skip
    """Replace a source's path mappings (administrators). Each maps a source prefix (as the source writes paths) to a
    folder inside an existing library root; ``dest_prefix`` is checked through ``core.paths`` (no ``..``, no
    absolute paths, no escape through links)."""
    if not user.has_permission("migration.manage"):
        raise Forbidden("Only an administrator can map source paths to library folders.")
    if len(rows) > MAX_PATH_MAPPINGS:
        raise ValidationFailed({"mappings": [f"at most {MAX_PATH_MAPPINGS}"]})
    clean: list[MigrationPathMapping] = []
    for index, row in enumerate(rows):
        prefix = str(row.get("source_prefix") or "").strip()
        if not prefix or len(prefix) > 4096 or "\x00" in prefix:
            raise ValidationFailed(
                {f"mappings.{index}.source_prefix": ["a path prefix as the source writes it"]}
            )
        style = row.get("style") or "posix"
        if style not in PATH_STYLES:
            raise ValidationFailed({f"mappings.{index}.style": [f"one of {', '.join(PATH_STYLES)}"]})
        form = row.get("unicode_form") or "none"
        if form not in UNICODE_FORMS:
            raise ValidationFailed({f"mappings.{index}.unicode_form": [f"one of {', '.join(UNICODE_FORMS)}"]})
        try:
            root_id = uuid.UUID(str(row.get("library_root_id")))
        except ValueError:
            raise ValidationFailed({f"mappings.{index}.library_root_id": ["a library folder"]}) from None
        root = db.get(LibraryRoot, root_id)
        if root is None:
            raise ValidationFailed({f"mappings.{index}.library_root_id": ["a library folder"]})
        dest = str(row.get("dest_prefix") or "").strip().strip("/")
        if dest:
            try:
                safe_join(Path(root.path), dest)
            except PathNotAllowed as exc:
                raise ValidationFailed({f"mappings.{index}.dest_prefix": [exc.message]}) from None
        clean.append(MigrationPathMapping(source_id=source.id, position=index, source_prefix=prefix, style=style,
                                          case_insensitive=bool(row.get("case_insensitive")), unicode_form=form,
                                          library_root_id=root.id, dest_prefix=dest))  # fmt: skip
    for existing in path_mappings(db, source):
        db.delete(existing)
    db.flush()
    for item in clean:
        db.add(item)
    audit.record(db, "migration.path_mappings", actor=user, target_type="migration_source", target_id=source.id,
                 details={"count": len(clean)})  # fmt: skip
    db.flush()
    return clean


def out(db: Session, source: MigrationSource, user: User | None = None) -> dict[str, Any]:
    """The API shape: never the credential's value (kind, hint and dates only)."""
    return {"id": source.id, "adapter": source.adapter, "name": source.name, "owner_id": source.owner_id,
            "scope": source.scope, "base_url": source.base_url, "account_ref": source.account_ref,
            "installation_id": source.installation_id, "detected_version": source.detected_version,
            "provider_account_id": source.provider_account_id, "storage_location_id": source.storage_location_id,
            "library_root_id": source.library_root_id, "upload_ids": list(source.upload_ids or []),
            "settings": source.settings, "capabilities": source.capabilities or None,
            "capabilities_checked_at": source.capabilities_checked_at, "state": source.state,
            "last_error": source.last_error, "last_tested_at": source.last_tested_at,
            "created_at": source.created_at, "updated_at": source.updated_at,
            "disconnected_at": source.disconnected_at,
            "credential": credentials.out(credentials.get(db, source.id)),
            "credential_missing": credential_missing(db, source)}  # fmt: skip


__all__ = ["AUTH_METHODS", "CAPABILITY_MAX_AGE", "CREDENTIAL_METHODS", "CredentialInput", "adapter_of", "can_see",
           "can_use", "capabilities", "context", "create", "credential_kinds", "credential_missing", "disconnect",
           "get_for", "installation_key", "libraries", "list_sources", "out", "path_mappings", "require_credential",
           "require_use", "set_path_mappings", "test", "update"]  # fmt: skip
