"""Helpers for ``/rest`` tests (Phase 39, Subsonic apps).

- :func:`make_account`: a person with an app password and a Subsonic API key (services, committed).
- :class:`Subsonic`: calls ``/rest/<method>`` as one account, with token (fresh salt, md5), plain, ``enc:`` hex or
  ``apiKey`` sign-in, in ``json`` or ``xml``; returns the parsed ``subsonic-response`` (a dict for JSON, the
  ElementTree root for XML).
- XML helpers that know the namespace: :func:`q`, :func:`find`, :func:`find_all`, and :func:`assert_xml_matches`,
  which checks that an XML element says exactly what a JSON object says (the serializer's rules).
- :func:`make_ctx`: a ``Ctx`` for calling mappers and visibility helpers directly, without HTTP.
- The ``subsonic_library`` fixture: two library roots ("Main", "Kids"), three albums, four files and a virtual track,
  scanned the way the website scans (``tests/integration/conftest.py`` makes it available to every integration test:
  ask for it by name, don't import it).
"""

from __future__ import annotations

import hashlib
import secrets
import uuid
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.requests import Request

from sonara.models import (
    Album,
    Artist,
    LibraryRoot,
    LibraryScan,
    SubsonicCredential,
    Track,
    TrackArtist,
    User,
    VirtualTrack,
)
from sonara.services import accounts, restrictions
from sonara.services.library import scanner
from sonara.services.subsonic import credentials
from sonara.services.subsonic.context import Ctx
from sonara.services.subsonic.envelope import TEXT_ELEMENTS, TEXT_FIELDS
from sonara.services.subsonic.params import Params
from tests.audio import make_mp3, png_bytes
from tests.helpers import ApiClient, complete_setup

NS = "http://subsonic.org/restapi"
ACCOUNT_PASSWORD = "listener-password-1"  # the Sonara account password (never works on /rest)
CLIENT = "pytest"


# --- accounts -----------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class Account:
    user_id: uuid.UUID
    username: str
    app_password: str
    api_key: str
    password_credential_id: uuid.UUID
    api_key_credential_id: uuid.UUID | None


def make_account(
    db: Session,
    username: str = "listener",
    *,
    roles: tuple[str, ...] = ("user",),
    restrictions_: dict[str, Any] | None = None,
    api_key: bool = True,
) -> Account:
    """A person (the given roles) with one app password and, unless ``api_key=False``, one Subsonic API key."""
    user = accounts.create_user(db, username=username, password=ACCOUNT_PASSWORD, display_name=None, email=None,
                                role_codes=list(roles))  # fmt: skip
    if restrictions_ is not None:
        user.restrictions = restrictions_
    password_credential, app_password = credentials.create(db, user, name="Test app", kind="password")
    key, key_id = "", None
    if api_key:
        key_credential, key = credentials.create(db, user, name="Test key", kind="api_key")
        key_id = key_credential.id
    db.commit()
    return Account(user.id, user.username, app_password, key, password_credential.id, key_id)


def token_params(username: str, password: str, salt: str | None = None) -> dict[str, str]:
    salt = salt or secrets.token_hex(6)
    token = hashlib.md5((password + salt).encode()).hexdigest()  # noqa: S324 - the Subsonic token sign-in
    return {"u": username, "t": token, "s": salt}


def auth_params(account: Account, auth: str = "token") -> dict[str, str]:
    """``token`` (fresh salt), ``plain`` (``p``), ``hex`` (``p=enc:…``) or ``apikey``."""
    if auth == "token":
        return token_params(account.username, account.app_password)
    if auth == "plain":
        return {"u": account.username, "p": account.app_password}
    if auth == "hex":
        return {"u": account.username, "p": "enc:" + account.app_password.encode().hex()}
    if auth == "apikey":
        return {"apiKey": account.api_key}
    raise ValueError(auth)


# --- calling /rest ------------------------------------------------------------------------------------------------

ParamValue = str | int | bool | list[str] | list[int] | None


def _items(params: Mapping[str, ParamValue] | None) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for key, value in (params or {}).items():
        if value is None:
            continue
        values = value if isinstance(value, list) else [value]
        for item in values:
            out.append((key, ("true" if item else "false") if isinstance(item, bool) else str(item)))
    return out


def parse_json(response: httpx.Response) -> dict[str, Any]:
    assert response.headers["content-type"].startswith("application/json"), response.headers["content-type"]
    body = response.json()
    assert set(body) == {"subsonic-response"}
    doc: dict[str, Any] = body["subsonic-response"]
    return doc


def parse_xml(response: httpx.Response) -> ET.Element:
    assert response.headers["content-type"].startswith("text/xml"), response.headers["content-type"]
    assert response.content.startswith(b'<?xml version="1.0" encoding="UTF-8"?>')
    root = ET.fromstring(response.content)  # noqa: S314 - our own response
    assert root.tag == q("subsonic-response")
    return root


@dataclass
class Subsonic:
    """Calls ``/rest`` as ``account`` (``auth``: token, plain, hex or apikey)."""

    client: TestClient
    account: Account | None = None
    auth: str = "token"
    client_name: str = CLIENT
    extra: dict[str, str] = field(default_factory=dict)

    def credentials(self, auth: str | None = None) -> dict[str, str]:
        if self.account is None:
            return dict(self.extra)
        return {**auth_params(self.account, auth or self.auth), **self.extra}

    def request(
        self,
        method: str,
        params: Mapping[str, ParamValue] | None = None,
        *,
        fmt: str | None = "json",
        auth: str | None = None,
        signed: bool = True,
        http: str = "GET",
        form: bool = False,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        """One call. ``signed=False`` sends no credentials; ``form=True`` sends the parameters as a urlencoded POST
        body (``formPost``); ``fmt=None`` leaves ``f`` out (XML)."""
        base: dict[str, ParamValue] = {"v": "1.16.1", "c": self.client_name}
        if fmt is not None:
            base["f"] = fmt
        if signed:
            base.update(self.credentials(auth))
        items = _items(base) + _items(params)
        url = f"/rest/{method}"
        if form:
            body_headers = {"content-type": "application/x-www-form-urlencoded", **(headers or {})}
            return self.client.request("POST", url, content=urlencode(items), headers=body_headers)
        return self.client.request(http, url, params=items, headers=headers)

    def json(self, method: str, params: Mapping[str, ParamValue] | None = None, **kw: Any) -> dict[str, Any]:
        return parse_json(self.request(method, params, fmt="json", **kw))

    def xml(self, method: str, params: Mapping[str, ParamValue] | None = None, **kw: Any) -> ET.Element:
        return parse_xml(self.request(method, params, fmt="xml", **kw))

    def ok(self, method: str, params: Mapping[str, ParamValue] | None = None, **kw: Any) -> dict[str, Any]:
        """The JSON ``subsonic-response`` of a call that must succeed."""
        doc = self.json(method, params, **kw)
        assert doc["status"] == "ok", doc
        return doc

    def both(
        self, method: str, params: Mapping[str, ParamValue] | None = None, **kw: Any
    ) -> tuple[dict[str, Any], ET.Element]:
        """The same call in JSON and XML, both successful, checked to say the same thing."""
        doc = self.ok(method, params, **kw)
        root = self.xml(method, params, **kw)
        assert root.get("status") == "ok", ET.tostring(root)
        assert_xml_matches(doc, root, "subsonic-response")
        return doc, root

    def error(
        self, method: str, params: Mapping[str, ParamValue] | None = None, **kw: Any
    ) -> tuple[int, str]:
        """(code, message) of a call that must fail; checks the XML answer carries the same error."""
        doc = self.json(method, params, **kw)
        assert doc["status"] == "failed", doc
        root = self.xml(method, params, **kw)
        error = find(root, "error")
        assert root.get("status") == "failed" and error is not None
        assert int(error.get("code", "-1")) == doc["error"]["code"]
        return int(doc["error"]["code"]), str(doc["error"]["message"])


# --- XML ----------------------------------------------------------------------------------------------------------


def q(tag: str) -> str:
    """The namespaced tag (``{http://subsonic.org/restapi}song``)."""
    return f"{{{NS}}}{tag}"


def find(element: ET.Element, tag: str) -> ET.Element | None:
    return element.find(q(tag))


def find_all(element: ET.Element, tag: str) -> list[ET.Element]:
    return element.findall(q(tag))


def _xml_scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def assert_xml_matches(obj: Mapping[str, Any], element: ET.Element, tag: str) -> None:
    """``element`` says exactly what the JSON object ``obj`` says: scalars as attributes (``value`` as text in
    ``lyrics``, ``line``, ``cue``, ``genre``), dicts as one child, lists of dicts as repeated children in order, lists
    of scalars as repeated children with text, the text fields of ``artistInfo``/``artistInfo2``/``albumInfo``
    (``envelope.TEXT_FIELDS``) as children with text; no other attributes or children."""
    expected_attrs: dict[str, str] = {}
    expected_children: list[tuple[str, Any]] = []
    for key, value in obj.items():
        if isinstance(value, Mapping):
            expected_children.append((key, value))
        elif isinstance(value, list):
            expected_children.extend((key, item) for item in value)
        elif key == "value" and tag in TEXT_ELEMENTS:
            assert (element.text or "") == _xml_scalar(value), (tag, element.text, value)
        elif key in TEXT_FIELDS.get(tag, ()):
            expected_children.append((key, value))
        else:
            expected_attrs[key] = _xml_scalar(value)
    attrs = {k: v for k, v in element.attrib.items() if k != "xmlns"}
    assert attrs == expected_attrs, (tag, attrs, expected_attrs)
    children = list(element)
    assert [c.tag for c in children] == [q(k) for k, _ in expected_children], (
        tag, [c.tag for c in children], [k for k, _ in expected_children])  # fmt: skip
    for child, (key, value) in zip(children, expected_children, strict=True):
        if isinstance(value, Mapping):
            assert_xml_matches(value, child, key)
        else:
            assert (child.text or "") == _xml_scalar(value), (key, child.text, value)
            assert not child.attrib and not list(child)


# --- calling helpers directly -------------------------------------------------------------------------------------


def make_ctx(db: Session, user: User, params: Mapping[str, ParamValue] | None = None) -> Ctx:
    """A signed-in ``Ctx`` without HTTP: the session gets the person's restrictions, like after a real sign-in."""
    restrictions.apply(db, user)
    credential = db.scalar(select(SubsonicCredential).where(SubsonicCredential.user_id == user.id).limit(1))
    if credential is None:
        credential, _ = credentials.create(db, user, name="Ctx", kind="password")
    request = Request({"type": "http", "method": "GET", "path": "/rest/test", "headers": [], "query_string": b"",
                       "client": ("127.0.0.1", 1234), "server": ("testserver", 80), "scheme": "http"})  # fmt: skip
    return Ctx(db=db, params=Params(_items(params)), request=request, client=CLIENT, fmt="json", method="test",
               ip="127.0.0.1", user=user, credential=credential)  # fmt: skip


# --- a small library ----------------------------------------------------------------------------------------------


@dataclass
class Library:
    admin: ApiClient
    roots: dict[str, LibraryRoot]  # by name: Main, Kids
    tracks: dict[str, uuid.UUID]  # by title
    albums: dict[str, uuid.UUID]  # by title
    artists: dict[str, uuid.UUID]  # by name
    virtual: uuid.UUID  # the virtual track ("Charlie (part)", a span of "Charlie")


@pytest.fixture
def subsonic_library(client: TestClient, music_dir: Path, db: Session) -> Library:
    """Main: "Artist A" — "First" (2001): "Alpha" (track 1, Rock, ISRC, cover art, clean), "Bravo" (track 2, with
    "Guest", explicit); "Artist B" — "Second" (2010): "Charlie" (Jazz, no art, explicit unknown). Kids: "Artist C" —
    "Third" (2015): "Delta". A virtual track "Charlie (part)" (seconds 0-1 of "Charlie") on the album "Second Parts"
    by "Artist B". The admin is signed in to ``client`` (its session cookie goes along with every request)."""
    main, kids = music_dir / "Main", music_dir / "Kids"
    make_mp3(main / "Artist A" / "First" / "01 Alpha.mp3", title="Alpha", artist="Artist A", album="First",
             track="1/2", year="2001", genre="Rock", isrc="USAAA0100001", explicit=False, picture=png_bytes())  # fmt: skip
    make_mp3(main / "Artist A" / "First" / "02 Bravo.mp3", title="Bravo", artist=["Artist A", "Guest"],
             album="First", album_artist="Artist A", track="2/2", year="2001", explicit=True,
             picture=png_bytes())  # fmt: skip
    make_mp3(main / "Artist B" / "Second" / "01 Charlie.mp3", title="Charlie", artist="Artist B", album="Second",
             track="1/1", year="2010", genre="Jazz")  # fmt: skip
    make_mp3(kids / "Artist C" / "Third" / "01 Delta.mp3", title="Delta", artist="Artist C", album="Third",
             track="1/1", year="2015")  # fmt: skip
    admin = complete_setup(client)
    root_ids = {}
    for name, path in (("Main", main), ("Kids", kids)):
        r = admin.post("/api/v1/library/roots", json={"name": name, "path": str(path)})
        assert r.status_code == 201, r.text
        root_ids[name] = uuid.UUID(r.json()["id"])
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id) == "completed"
    db.expire_all()
    tracks = {t.title: t for t in db.scalars(select(Track))}
    assert set(tracks) == {"Alpha", "Bravo", "Charlie", "Delta"}, set(tracks)
    artist_b = db.scalar(select(Artist).where(Artist.name == "Artist B"))
    assert artist_b is not None
    parts = Album(title="Second Parts", title_normalized="second parts", album_artist_id=artist_b.id)
    db.add(parts)
    db.flush()
    source = tracks["Charlie"]
    part = Track(title="Charlie (part)", title_normalized="charlie (part)", search_text="charlie (part)",
                 album_id=parts.id, track_number=1, duration_ms=1000, release_year=2010,
                 available=source.available)  # fmt: skip
    db.add(part)
    db.flush()
    db.add(TrackArtist(track_id=part.id, artist_id=artist_b.id, role="primary", position=0))
    db.add(VirtualTrack(track_id=part.id, source_track_id=source.id, start_ms=0, end_ms=1000))
    db.commit()
    roots = {name: db.get(LibraryRoot, rid) for name, rid in root_ids.items()}
    albums = {a.title: a.id for a in db.scalars(select(Album))}
    artists = {a.name: a.id for a in db.scalars(select(Artist))}
    return Library(admin=admin, roots={k: v for k, v in roots.items() if v is not None},
                   tracks={**{k: v.id for k, v in tracks.items()}, part.title: part.id}, albums=albums,
                   artists=artists, virtual=part.id)  # fmt: skip
