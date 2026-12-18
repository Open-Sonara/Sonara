"""Helpers for the tests of Blend's guests (Phase 42, builder BQ), beside ``blend_helpers``.

* ``party(db, owner, *people, …)``: a Blend that takes guests, on a server that does.
* ``link(db, blend, hours=…, max_uses=…) -> str``: a guest link's token, made by the owner.
* ``Visitor(app)``: someone with a browser and no account: ``.invitation(token)``, ``.join(token, "Gwen", …)`` (keeps the
  guest's token), ``.get/.post/.put/.patch/.delete(path)`` under ``/public/blends`` with it, ``.member_id(db)``.
* ``artwork(db, album=None)``: a cover (a row, no file), of this album if given.
* ``ok(response, status)`` and ``error(response, status, code)``.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.security import hash_token
from sonara.models import Album, Artwork, Blend, BlendGuest, User
from sonara.services.blend import access, guests
from tests import blend_helpers as h

PUBLIC = "/api/v1/public/blends"
CHOICES = {"attribution": True, "compatibility": True, "anonymous": False}


def ok(response: Any, status: int = 200) -> Any:
    assert response.status_code == status, response.text
    return response.json() if status != 204 else None


def error(response: Any, status: int, code: str | None = None) -> dict[str, Any]:
    assert response.status_code == status, response.text
    found: dict[str, Any] = response.json()["error"]
    assert code is None or found["code"] == code, found
    return found


def party(db: Session, owner: User, *people: User, **more: Any) -> Blend:
    h.set_settings(db, guests_enabled=True)
    return h.make_blend(db, owner, *people, **{"name": "Garden party", "allow_guests": True, **more})


def link(db: Session, blend: Blend, *, hours: int | None = None, max_uses: int | None = None) -> str:
    """Made by the owner: a link works only while whoever made it may make links."""
    owner = next(m for m in access.members(db, blend.id) if m.role == "owner")
    made = guests.create_link(db, blend, made_by=owner.id, hours=hours, max_uses=max_uses)
    db.commit()
    return made.token


def artwork(db: Session, album: Album | None = None) -> Artwork:
    row = Artwork(sha256=uuid.uuid4().bytes * 2, mime_type="image/jpeg", width=10, height=10, storage_path="aa/a.jpg",
                  source="folder")  # fmt: skip
    db.add(row)
    db.flush()
    if album is not None:
        album.artwork_id = row.id
    db.commit()
    return row


class Visitor:
    """A browser without an account."""

    def __init__(self, app: Any, token: str | None = None) -> None:
        self.client = TestClient(app)
        self.token = token

    def _send(self, method: str, path: str, **kw: Any) -> Any:
        headers = {**({"X-Blend-Guest": self.token} if self.token else {}), **kw.pop("headers", {})}
        return self.client.request(method, f"{PUBLIC}{path}", headers=headers, **kw)

    def get(self, path: str, **kw: Any) -> Any:
        return self._send("GET", path, **kw)

    def post(self, path: str, **kw: Any) -> Any:
        return self._send("POST", path, **kw)

    def put(self, path: str, **kw: Any) -> Any:
        return self._send("PUT", path, **kw)

    def patch(self, path: str, **kw: Any) -> Any:
        return self._send("PATCH", path, **kw)

    def delete(self, path: str, **kw: Any) -> Any:
        return self._send("DELETE", path, **kw)

    def invitation(self, token: str) -> Any:
        return self.post("/invitation", json={"token": token})

    def join(self, token: str, name: str = "Gwen", **more: Any) -> Any:
        choices = {**CHOICES, **{k: more.pop(k) for k in list(more) if k in CHOICES}}
        response = self.post("/join", json={"token": token, "name": name, "agree": True, "choices": choices,
                                            "consent_version": 1, **more})  # fmt: skip
        if response.status_code == 201:
            self.token = response.json()["token"]
        return response

    def row(self, db: Session) -> BlendGuest:
        assert self.token is not None
        found = db.scalar(
            select(BlendGuest)
            .where(BlendGuest.token_hash == hash_token(self.token))
            .execution_options(populate_existing=True)
        )
        assert found is not None, "this guest is gone"
        return found

    def member_id(self, db: Session) -> uuid.UUID:
        return self.row(db).member_id
