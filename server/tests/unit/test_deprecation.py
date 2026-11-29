"""Deprecated endpoints announce it in their answers (Deprecation, Sunset and Link headers)."""

from __future__ import annotations

from datetime import date

import pytest
from fastapi import APIRouter, Depends, FastAPI
from fastapi.testclient import TestClient

from sonara.api.deprecation import deprecated, headers


def test_deprecated_route_headers() -> None:
    router = APIRouter()

    @router.get(
        "/old",
        deprecated=True,
        dependencies=[
            Depends(
                deprecated(
                    since=date(2027, 1, 15), sunset=date(2027, 7, 15), link="https://example.org/changelog"
                )
            )
        ],
    )
    def old() -> dict[str, bool]:
        return {"ok": True}

    @router.get("/soon", dependencies=[Depends(deprecated(since=date(2027, 1, 15)))])
    def soon() -> dict[str, bool]:
        return {"ok": True}

    @router.get("/current")
    def current() -> dict[str, bool]:
        return {"ok": True}

    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    answer = client.get("/old")
    assert answer.status_code == 200 and answer.json() == {"ok": True}
    assert answer.headers["deprecation"] == "@1799971200"  # 2027-01-15T00:00:00Z
    assert answer.headers["sunset"] == "Thu, 15 Jul 2027 00:00:00 GMT"
    assert answer.headers["link"] == '<https://example.org/changelog>; rel="deprecation"; type="text/html"'
    unknown_sunset = client.get("/soon").headers
    assert unknown_sunset["deprecation"] == "@1799971200" and "sunset" not in unknown_sunset
    assert "deprecation" not in client.get("/current").headers
    assert app.openapi()["paths"]["/old"]["get"]["deprecated"] is True


def test_sunset_comes_after_deprecation() -> None:
    with pytest.raises(ValueError, match="after"):
        deprecated(since=date(2027, 7, 1), sunset=date(2027, 1, 1))
    assert headers(since=date(1970, 1, 2)) == {"Deprecation": "@86400"}
