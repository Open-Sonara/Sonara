"""Vault destinations (owner: policies builder, decisions §3): creating and testing destinations, the role
assessment (is a copy independent of this server?), provider immutability, enabling encryption.

Stub until the policies builder implements it.
"""

from __future__ import annotations

from typing import Literal

from sqlalchemy.orm import Session

from sonara.models import VaultDestination

__all__ = ["effective_role"]


def effective_role(
    db: Session, destination: VaultDestination
) -> Literal["local_rollback", "independent", "unknown"]:
    """Whether copies on ``destination`` survive the loss of this server: ``local_rollback`` (same disk or host:
    this server's folder, a local location on the data disk), ``independent`` (another machine or a cloud
    provider) or ``unknown`` (couldn't tell; the user's declared role, ``role_declared``, settles it)."""
    raise NotImplementedError("policies builder: effective_role")
