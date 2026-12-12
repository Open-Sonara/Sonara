"""Phase 40, the website's Vault center (W1): the sidebar destinations that open it."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from sonara.services import workspace
from sonara.services.permissions import SYSTEM_ROLES

if TYPE_CHECKING:
    from sonara.models import User


class _Person:
    def __init__(self, permissions: tuple[str, ...]) -> None:
        self.permissions = set(permissions)

    def has_permission(self, permission: str) -> bool:
        return permission in self.permissions


def _ids(role: str) -> set[str]:
    person = cast("User", _Person(SYSTEM_ROLES[role][2]))
    return {d.id for d in workspace.destinations(person)}


def test_vault_destinations() -> None:
    by_id = {d.id: d for d in workspace.DESTINATIONS}
    # everyone with vault.use reaches the Vault center (their recycle bin, revisions and restores)
    vault = by_id["vault"]
    assert (vault.title, vault.group, vault.permission) == ("Vault", "library", "vault.use")
    # the old Backups page now opens the Vault center, for the people who manage backups
    backups = by_id["admin-backups"]
    assert (backups.group, backups.permission) == ("administration", "vault.manage")


def test_vault_destinations_follow_the_roles() -> None:
    assert {"vault", "admin-backups"} <= _ids("admin")
    user = _ids("user")
    assert "vault" in user and "admin-backups" not in user
    assert "vault" not in _ids("restricted")
