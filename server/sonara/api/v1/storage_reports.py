"""Sonara Storage: usage, estimated costs and storage reports (``/api/v1/storage/usage``, ``/storage/reports``).

Everything needs ``storage.manage``. Costs are estimates from Sonara's own counts and the prices set on each
location (``services/storage/costs.py``), never a provider's bill.
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import FileResponse

from sonara.api.deps import DB, no_demo, require
from sonara.models import User
from sonara.services.storage import costs

router = APIRouter(prefix="/storage", tags=["storage"])
Manager = Annotated[User, Depends(require("storage.manage"))]


@router.get("/usage")
def storage_usage(
    db: DB, _: Manager, days: Annotated[int, Query(ge=1, le=366)] = 30, location_id: uuid.UUID | None = None
) -> dict[str, Any]:
    """Usage per location and day, with estimated costs (``estimated`` is always true)."""
    return costs.usage_report(db, days=days, location_id=location_id)


@router.post("/reports", status_code=status.HTTP_201_CREATED, dependencies=[Depends(no_demo("outbound"))])
def create_report(db: DB, user: Manager) -> dict[str, Any]:
    """Write a storage report (JSON and CSV) under ``data_dir/exports/storage-reports``."""
    return costs.create_report(db, actor=user)


@router.get("/reports/{report_id}")
def download_report(report_id: str, _: Manager, format: Literal["json", "csv"] = "json") -> FileResponse:
    path = costs.report_path(report_id, format)
    media_type = "application/json" if format == "json" else "text/csv; charset=utf-8"
    filename = f"sonara-storage-report-{date.today().isoformat()}.{format}"
    return FileResponse(path, media_type=media_type, filename=filename, headers={"Cache-Control": "no-store"})
