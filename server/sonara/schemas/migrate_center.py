"""Request bodies of the Migration center's own routes (Phase 38, builder MX; ``api/v1/migrate_center.py``)."""

from __future__ import annotations

from pydantic import EmailStr, Field

from sonara.schemas.common import Schema


class MigrationClaimLinkIn(Schema):
    """``POST /migration/plans/{id}/user-mappings/{source_user_id}/claim-link``: a new claim link for the inactive
    account a migration made (the token is in the answer only). ``email``: an address you type (never one from the
    other app); used with that address, it counts as verified like any invitation's."""

    email: EmailStr | None = None
    expires_in_hours: int = Field(default=14 * 24, ge=1, le=720)


__all__ = ["MigrationClaimLinkIn"]
