"""What storage locations, providers, people, devices and workflows are called in these answers: the name an administrator
gave a location or provider, a person's user name, a workflow's name. Never a path, a bucket, an address, a region or
what somebody called their device."""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import Device, FlowWorkflow, StorageLocation, StorageProvider, SubsonicCredential, User
from sonara.services.insights.query import refs
from sonara.services.insights.query.datasets import Label

if TYPE_CHECKING:
    from sonara.services.insights.query.context import Context

__all__ = [
    "DEVICE_TYPES",
    "EXTERNAL_APP",
    "OWN",
    "Place",
    "Places",
    "device_kind",
    "labels_for",
]  # fmt: skip

DEVICE_TYPES = {
    "browser": "Web browser",
    "desktop": "Computer",
    "mobile": "Phone",
    "tablet": "Tablet",
    "tv": "TV",
    "speaker": "Speaker",
    "other": "Other device",
}
EXTERNAL_APP = (
    "external"  # a Subsonic app: its traffic is recorded under the password or key it signs in with
)
OWN = str(
    uuid.UUID(int=0)
)  # the server's own folders (covers, caches, backups…), which aren't a storage location
OWN_FOLDERS = Label("This server's own folders")
PEOPLE = (
    "storage.manage",
    "acquisition.manage",
    "users.manage",
)  # who may read whose traffic or request it was


def device_kind(device: Device) -> str:
    return DEVICE_TYPES.get(device.device_type, DEVICE_TYPES["other"])


@refs.register("storage_location", "Storage location", permission="storage.manage")
def _locations(db: Session, user: User, ids: Sequence[uuid.UUID]) -> dict[str, Label]:
    rows = db.execute(
        select(StorageLocation.id, StorageLocation.name, StorageProvider.name)
        .join(StorageProvider, StorageProvider.id == StorageLocation.provider_id)
        .where(StorageLocation.id.in_(ids))
    )
    found = {str(i): Label(name, detail=provider) for i, name, provider in rows}
    return found | ({OWN: OWN_FOLDERS} if uuid.UUID(OWN) in ids else {})


@refs.register("storage_provider", "Storage provider", permission="storage.manage")
def _providers(db: Session, user: User, ids: Sequence[uuid.UUID]) -> dict[str, Label]:
    rows = db.execute(select(StorageProvider.id, StorageProvider.name).where(StorageProvider.id.in_(ids)))
    return {str(i): Label(name) for i, name in rows}


@refs.register("account", "Person")
def _people(db: Session, user: User, ids: Sequence[uuid.UUID]) -> dict[str, Label]:
    """Everybody for those who manage storage, downloads or accounts; otherwise only oneself."""
    stmt = select(User.id, User.username).where(User.id.in_(ids))
    if not any(user.has_permission(p) for p in PEOPLE):
        stmt = stmt.where(User.id == user.id)
    return {str(i): Label(name) for i, name in db.execute(stmt)}


@refs.register("listener_device", "Device", permission="storage.manage")
def _devices(db: Session, user: User, ids: Sequence[uuid.UUID]) -> dict[str, Label]:
    """Somebody's device as its kind and whose it is: its name is theirs."""
    found = {
        str(device.id): Label(device_kind(device), detail=name)
        for device, name in db.execute(
            select(Device, User.username).join(User, User.id == Device.user_id).where(Device.id.in_(ids))
        )
    }
    apps = db.execute(
        select(SubsonicCredential.id, User.username).join(User, User.id == SubsonicCredential.user_id)
        .where(SubsonicCredential.id.in_(ids))
    )  # fmt: skip
    found.update({str(i): Label("External app", detail=name) for i, name in apps})
    return found


@refs.register("workflow", "Workflow")
def _workflows(db: Session, user: User, ids: Sequence[uuid.UUID]) -> dict[str, Label]:
    from sonara.services.flow.service import _visible

    rows = db.execute(
        select(FlowWorkflow.id, FlowWorkflow.name).where(FlowWorkflow.id.in_(ids), _visible(user))
    )
    return {str(i): Label(name) for i, name in rows}


@dataclass(frozen=True)
class Place:
    """A storage location in an answer: its id, its provider's, and what kind of storage it is."""

    location: str
    provider: str | None
    backend: str
    backend_label: str


class Places:
    """Every storage location once, for records that only have its id."""

    def __init__(self, db: Session) -> None:
        from sonara.services.storage import flavors

        def place(location: str, provider: StorageProvider | None) -> Place:
            if provider is None:
                return Place(location, None, "disk", "This server's disk")
            known = flavors.get(provider.kind, provider.flavor)
            label = known.label if known is not None else "Other storage"
            return Place(location, str(provider.id), provider.flavor, label)

        own = db.scalar(select(StorageProvider).where(StorageProvider.builtin.is_(True)))
        rows = db.execute(
            select(StorageLocation.id, StorageProvider)
            .join(StorageProvider, StorageProvider.id == StorageLocation.provider_id)
        )  # fmt: skip
        self.by_id: dict[uuid.UUID | None, Place] = {None: place(OWN, own)}
        self.by_id.update({i: place(str(i), provider) for i, provider in rows})

    def of(self, location_id: uuid.UUID | None) -> Place:
        """A location that was removed has only its id."""
        return self.by_id.get(location_id) or Place(str(location_id), None, "removed", "Removed storage")

    def keys(self, location_id: uuid.UUID | None) -> dict[str, str | None]:
        found = self.of(location_id)
        return {"location": found.location, "provider": found.provider, "backend": found.backend}

    def labels(self) -> dict[tuple[str, str], Label]:
        found = {("backend", p.backend): Label(p.backend_label) for p in self.by_id.values()}
        return found | {("backend", "removed"): Label("Removed storage")}


def labels_for(
    ctx: Context, dimension: str, kind: str, ids: Iterable[str | None], gone: str
) -> dict[tuple[str, str], Label]:
    """Names for ids that records keep after the thing itself is deleted: those are called ``gone``, so that their
    numbers stay in the answer."""
    wanted = {i for i in ids if i is not None}
    known = refs.describe(ctx, kind, sorted(wanted)) if wanted else {}
    return {(dimension, i): known.get(i) or Label(gone) for i in wanted}
