"""The flavor table: what each kind of storage provider is, its defaults, declared capabilities, storage classes, the
form fields the web app shows for it (``GET /storage/flavors``), and notes.

Declared capabilities are what Sonara assumes before testing; a connection test detects the real ones and stores
them (``storage_capabilities``, source ``detected``). S3-compatible doesn't mean identical: anything a flavor
doesn't declare is detected or not used. Module adapters add flavors at run time (``register_flavor``).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from sonara.services.storage.base import BASIC_CAPABILITIES, Capability

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

C = Capability
FieldType = Literal["string", "secret", "number", "boolean", "select"]
# Where a form field's value goes: a provider column, provider.options, or the credential.
FieldTarget = Literal["provider", "options", "credential"]


@dataclass(frozen=True)
class FormField:
    key: str
    label: str
    type: FieldType = "string"
    required: bool = False
    placeholder: str | None = None
    help: str | None = None
    options: tuple[tuple[str, str], ...] | None = None
    target: FieldTarget = "provider"

    def to_dict(self) -> dict[str, Any]:
        return {"key": self.key, "label": self.label, "type": self.type, "required": self.required,
                "placeholder": self.placeholder, "help": self.help,
                "options": [{"value": v, "label": label} for v, label in self.options] if self.options else None,
                "target": self.target}  # fmt: skip


@dataclass(frozen=True)
class StorageClassInfo:
    name: str
    label: str
    needs_restore: bool = False
    minimum_days: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "label": self.label, "needs_restore": self.needs_restore,
                "minimum_days": self.minimum_days}  # fmt: skip


@dataclass(frozen=True)
class Flavor:
    kind: str
    flavor: str
    label: str
    description: str
    fields: tuple[FormField, ...] = ()
    endpoint_url: str | None = None  # default endpoint; may contain {region} or {account_id}
    region: str | None = None
    addressing_style: str = "auto"
    capabilities: frozenset[Capability] = frozenset()
    storage_classes: tuple[StorageClassInfo, ...] = ()
    notes: tuple[str, ...] = ()
    options: dict[str, Any] = field(default_factory=dict)  # quirk defaults (checksum_mode, list_version…)
    requires_endpoint: bool = False
    requires_region: bool = False
    pricing_defaults: dict[str, Any] = field(default_factory=dict)
    module: dict[str, Any] | None = None  # {id, name} for module flavors

    def endpoint_for(self, *, region: str | None, options: dict[str, Any]) -> str | None:
        """The endpoint this flavor derives from its region or account id (None: boto3's AWS default)."""
        if not self.endpoint_url:
            return None
        values = {"region": region or self.region or "", "account_id": str(options.get("account_id") or "")}
        if any(f"{{{k}}}" in self.endpoint_url and not v for k, v in values.items()):
            return None
        return self.endpoint_url.format(**values)

    def needs_restore(self, storage_class: str | None) -> bool:
        if not storage_class:
            return False
        return any(c.name == storage_class.upper() and c.needs_restore for c in self.storage_classes)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "flavor": self.flavor,
            "label": self.label,
            "description": self.description,
            "fields": [f.to_dict() for f in self.fields],
            "defaults": {
                "endpoint_url": self.endpoint_url
                if self.endpoint_url and "{" not in self.endpoint_url
                else None,
                "region": self.region,
                "addressing_style": self.addressing_style,
            },
            "capabilities": sorted(c.value for c in self.capabilities),
            "storage_classes": [c.to_dict() for c in self.storage_classes],
            "notes": list(self.notes),
            "module": self.module,
        }


# --- form fields --------------------------------------------------------------------------------------------------

_ENDPOINT = FormField("endpoint_url", "Endpoint", required=True, placeholder="https://s3.example.com",
                      help="The S3 API address of the service, with https://.")  # fmt: skip
_REGION = FormField("region", "Region", placeholder="us-east-1")
_ACCESS_KEY = FormField("access_key_id", "Access key ID", required=True, target="credential")
_SECRET = FormField("secret_access_key", "Secret access key", "secret", required=True, target="credential",
                    help="Stored encrypted. Sonara never shows it again.")  # fmt: skip
_SESSION = FormField("session_token", "Session token", "secret", target="credential",
                     help="Only for temporary credentials.")  # fmt: skip
_ADDRESSING = FormField("addressing_style", "Addressing", "select",
                        options=(("auto", "Automatic"), ("path", "Path style (endpoint/bucket)"),
                                 ("virtual", "Virtual-hosted (bucket.endpoint)")),
                        help="Most self-hosted servers need path style.")  # fmt: skip
_S3_CREDENTIALS = (_ACCESS_KEY, _SECRET)

_S3_BASE = BASIC_CAPABILITIES | {C.MULTIPART_UPLOAD, C.SERVER_SIDE_COPY, C.USAGE_REPORT}
_LOCAL_CAPS = BASIC_CAPABILITIES | {C.SERVER_SIDE_COPY, C.USAGE_REPORT, C.CONDITIONAL_WRITE}

_AWS_CLASSES = (
    StorageClassInfo("STANDARD", "Standard"),
    StorageClassInfo("INTELLIGENT_TIERING", "Intelligent-Tiering"),
    StorageClassInfo("STANDARD_IA", "Standard-Infrequent Access", minimum_days=30),
    StorageClassInfo("ONEZONE_IA", "One Zone-Infrequent Access", minimum_days=30),
    StorageClassInfo("GLACIER_IR", "Glacier Instant Retrieval", minimum_days=90),
    StorageClassInfo("GLACIER", "Glacier Flexible Retrieval", needs_restore=True, minimum_days=90),
    StorageClassInfo("DEEP_ARCHIVE", "Glacier Deep Archive", needs_restore=True, minimum_days=180),
)
_GCS_CLASSES = (
    StorageClassInfo("STANDARD", "Standard"),
    StorageClassInfo("NEARLINE", "Nearline", minimum_days=30),
    StorageClassInfo("COLDLINE", "Coldline", minimum_days=90),
    # Readable immediately (no restore), but retrieval is expensive.
    StorageClassInfo("ARCHIVE", "Archive", minimum_days=365),
)
_R2_CLASSES = (StorageClassInfo("STANDARD", "Standard"),
               StorageClassInfo("STANDARD_IA", "Infrequent Access", minimum_days=30))  # fmt: skip

_REGION_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
_ACCOUNT_RE = re.compile(r"^[a-f0-9]{32}$")

_FLAVORS: dict[tuple[str, str], Flavor] = {}


def register_flavor(flavor: Flavor) -> None:
    """Add or replace a flavor (module adapters register theirs: kind ``module``, flavor ``<module>:<key>``)."""
    _FLAVORS[(flavor.kind, flavor.flavor)] = flavor


def unregister_flavor(kind: str, flavor: str) -> None:
    _FLAVORS.pop((kind, flavor), None)


for _flavor in (
    Flavor("local", "disk", "This server's disk", "A folder on the server's own disks.",
           capabilities=_LOCAL_CAPS,
           notes=("The folder must be inside a library base, the data folder or SONARA_STORAGE_LOCAL_BASES.",)),
    Flavor("local", "smb", "SMB/CIFS share", "A Windows or NAS share mounted into the container.",
           capabilities=_LOCAL_CAPS,
           notes=("Mount the share into the container (docker-compose.yml) and add its path to "
                  "SONARA_STORAGE_LOCAL_BASES.",
                  "Sonara gives up on a file operation after 10 seconds instead of waiting on a hung share.",
                  "File change notifications don't work on network shares: scans find changes.")),
    Flavor("local", "nfs", "NFS share", "An NFS export mounted into the container.", capabilities=_LOCAL_CAPS,
           notes=("Mount the export into the container (docker-compose.yml) and add its path to "
                  "SONARA_STORAGE_LOCAL_BASES.",
                  "Sonara gives up on a file operation after 10 seconds instead of waiting on a hung mount.",
                  "File change notifications don't work on network mounts: scans find changes.")),
    Flavor("s3", "aws", "Amazon S3", "Amazon Web Services' object storage.",
           fields=(FormField("region", "Region", required=True, placeholder="eu-west-1"), *_S3_CREDENTIALS, _SESSION),
           addressing_style="virtual", requires_region=True,
           capabilities=_S3_BASE | {C.CHECKSUM_SHA256, C.CONTENT_MD5, C.VERSIONING, C.STORAGE_CLASSES,
                                    C.ARCHIVE_RESTORE, C.CORS_CONFIG, C.PRESIGNED_URLS, C.CONDITIONAL_WRITE},
           storage_classes=_AWS_CLASSES,
           notes=("Glacier Flexible Retrieval and Deep Archive need a restore before files can be played; "
                  "Glacier Instant Retrieval doesn't.",
                  "Storage used is counted by listing the bucket; Sonara doesn't use CloudWatch.")),
    Flavor("s3", "r2", "Cloudflare R2", "Cloudflare's object storage, with no egress fees.",
           fields=(FormField("account_id", "Account ID", required=True, target="options",
                             help="The 32-character ID in your Cloudflare dashboard's R2 page."), *_S3_CREDENTIALS),
           endpoint_url="https://{account_id}.r2.cloudflarestorage.com", region="auto",
           capabilities=_S3_BASE | {C.CORS_CONFIG, C.PRESIGNED_URLS, C.STORAGE_CLASSES, C.CONTENT_MD5},
           storage_classes=_R2_CLASSES,
           notes=("R2 has no versioning and no archive classes; Infrequent Access needs no restore.",)),
    Flavor("s3", "b2", "Backblaze B2", "Backblaze's S3-compatible object storage.",
           fields=(FormField("region", "Region", required=True, placeholder="us-west-004",
                             help="Part of your bucket's S3 endpoint: s3.<region>.backblazeb2.com."),
                   *_S3_CREDENTIALS),
           endpoint_url="https://s3.{region}.backblazeb2.com", requires_region=True,
           capabilities=_S3_BASE | {C.VERSIONING, C.PRESIGNED_URLS, C.CORS_CONFIG},
           notes=("B2 keeps every version of a file unless the bucket's lifecycle rules remove old ones: "
                  "deleted or replaced files still count towards storage until then.",)),
    Flavor("s3", "wasabi", "Wasabi", "Wasabi's S3-compatible object storage.",
           fields=(FormField("region", "Region", required=True, placeholder="us-east-1"), *_S3_CREDENTIALS),
           endpoint_url="https://s3.{region}.wasabisys.com", requires_region=True,
           capabilities=_S3_BASE | {C.PRESIGNED_URLS, C.CONTENT_MD5},
           pricing_defaults={"minimum_storage_days": 90},
           notes=("Wasabi charges for at least 90 days of storage for every object, even one deleted sooner.",)),
    # What S4 supports: https://github.com/meganz/s4-specs (checked 2026-12-18). Its endpoints are a list that MEGA keeps
    # on a help page, so the form asks for one instead of deriving it from a region.
    Flavor("s3", "mega", "MEGA S4", "MEGA's S3-compatible object storage.",
           fields=(FormField("endpoint_url", "Endpoint", required=True, placeholder="https://s3.eu-amsterdam.megas4.com",
                             help="Shown in your MEGA account under Object storage, with s3. in front and https://."),
                   _REGION, *_S3_CREDENTIALS),
           region="us-east-1", requires_endpoint=True,
           capabilities=_S3_BASE | {C.PRESIGNED_URLS, C.CONTENT_MD5, C.CONDITIONAL_WRITE},
           options={"checksum_mode": "when_required"},
           notes=("S4 has one storage class and no versioning: a deleted or replaced file is gone.",
                  "It doesn't take S3's checksums, so uploads are checked with MD5.")),
    Flavor("s3", "minio", "MinIO", "A self-hosted MinIO server.",
           fields=(_ENDPOINT, FormField("region", "Region", placeholder="us-east-1"), *_S3_CREDENTIALS),
           region="us-east-1", addressing_style="path", requires_endpoint=True,
           capabilities=_S3_BASE | {C.CHECKSUM_SHA256, C.CONTENT_MD5, C.PRESIGNED_URLS, C.EVENT_NOTIFICATIONS,
                                    C.CONDITIONAL_WRITE},
           notes=("Versioning is detected per bucket when you test the connection.",
                  "MinIO can send bucket notifications to Sonara (a webhook target).")),
    Flavor("s3", "garage", "Garage", "A self-hosted Garage cluster.",
           fields=(_ENDPOINT, FormField("region", "Region", placeholder="garage"), *_S3_CREDENTIALS),
           region="garage", addressing_style="path", requires_endpoint=True,
           capabilities=_S3_BASE | {C.PRESIGNED_URLS},
           notes=("Checksums, CORS and versioning are detected when you test the connection.",)),
    Flavor("s3", "gcs", "Google Cloud Storage", "Google Cloud Storage through its S3-compatible XML API.",
           fields=(FormField("access_key_id", "HMAC access key", required=True, target="credential"),
                   FormField("secret_access_key", "HMAC secret", "secret", required=True, target="credential",
                             help="Create an HMAC key for a service account in Cloud Storage settings.")),
           endpoint_url="https://storage.googleapis.com", region="auto", addressing_style="path",
           capabilities=_S3_BASE | {C.STORAGE_CLASSES, C.PRESIGNED_URLS, C.CONTENT_MD5},
           storage_classes=_GCS_CLASSES,
           options={"checksum_mode": "when_required"},
           notes=("Google's Archive class is readable immediately (no restore) but expensive to read.",
                  "SHA-256 checksums aren't available through the XML API: uploads are verified by reading "
                  "them back.")),
    Flavor("s3", "generic", "Other S3-compatible", "Any service with an S3-compatible API.",
           fields=(_ENDPOINT, _REGION, _ADDRESSING, *_S3_CREDENTIALS), region="us-east-1", addressing_style="path",
           requires_endpoint=True, capabilities=BASIC_CAPABILITIES,
           notes=("Only listing, reading and writing are assumed; everything else is detected when you test "
                  "the connection.",)),
):  # fmt: skip
    register_flavor(_flavor)


def get(kind: str, flavor: str) -> Flavor | None:
    return _FLAVORS.get((kind, flavor))


def require(kind: str, flavor: str) -> Flavor:
    spec = get(kind, flavor)
    if spec is None:
        from sonara.core.errors import ValidationFailed

        raise ValidationFailed({"flavor": [f"unknown {kind} flavor"]})
    return spec


def all_flavors() -> list[Flavor]:
    order = {"local": 0, "s3": 1, "module": 2}
    return sorted(_FLAVORS.values(), key=lambda f: (order.get(f.kind, 9), f.kind, f.label.casefold()))


def valid_region(region: str) -> bool:
    return bool(_REGION_RE.match(region))


def valid_account_id(account_id: str) -> bool:
    return bool(_ACCOUNT_RE.match(account_id))


# A function returning the flavors of usable modules, given the caller's session (None: it opens its own).
ModuleFlavorLoader = Callable[["Session | None"], list[Flavor]]
_module_loaders: list[ModuleFlavorLoader] = []


def add_module_loader(loader: ModuleFlavorLoader) -> None:
    """Module adapters (``module_adapter.py``): a function returning the flavors of enabled modules, read on every
    listing."""
    if loader not in _module_loaders:
        _module_loaders.append(loader)


def listing(db: Session | None = None) -> list[Flavor]:
    """Every flavor, including those of enabled modules (``GET /storage/flavors``)."""
    extra: list[Flavor] = []
    for loader in _module_loaders:
        extra.extend(loader(db))
    known = {(f.kind, f.flavor) for f in extra}
    return [f for f in all_flavors() if (f.kind, f.flavor) not in known] + extra
