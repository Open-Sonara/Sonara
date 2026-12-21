"""Stand-ins for lighting devices, on this machine only (Phase 44, lights).

Each is a small server on 127.0.0.1 that behaves like the real one where Sonara touches it, written from the maker's
documentation or source code; no real device was ever asked. They note every request, and refuse what a real one would.

* ``lights_net``: the fixture that keeps every test off the network. Devices are entered with a private address (``lights_net.add(device)``
  returns it); ``services/visualizer/lights/network.redirect`` then leads to the stand-in. An address nobody added fails the test.
* ``Wled``, ``HomeAssistant``, ``HueBridge`` (with its own certificate authority), ``OpenRgb``.
* ``Clock``: time that moves only when the test says so, for adapters and stand-ins, so a pace is the same on a slow machine.
* ``wait_for`` and ``seen`` wait for something to happen (30 s at most): a test waits for what it needs, never for a number of seconds.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import ipaddress
import json
import socket
import ssl
import struct
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Protocol

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from sonara.services.visualizer.lights import network


class Device(Protocol):
    def ports(self) -> dict[int, int]:
        """The port people enter -> the one on this machine."""
        ...

    def stop(self) -> None: ...


class Net:
    """The only network there is in a test."""

    def __init__(self) -> None:
        self.routes: dict[tuple[str, int], int] = {}
        self.devices: list[Device] = []
        self.surprises: list[str] = []
        self._next = 10

    def add(self, device: Device, ip: str | None = None) -> str:
        if ip is None:
            ip, self._next = f"192.168.7.{self._next}", self._next + 1
        self.devices.append(device)
        for asked, real in device.ports().items():
            self.routes[(ip, asked)] = real
        return ip

    def __call__(self, ip: str, port: int) -> tuple[str, int]:
        found = self.routes.get((ip, port))
        if found is None and ip == "127.0.0.1":  # another port of a device that is already led here
            found = next((p for (_, asked), p in self.routes.items() if asked == port), None)
        if found is None:
            self.surprises.append(f"{ip}:{port}")
            raise AssertionError(f"a test would have contacted {ip}:{port}")
        return "127.0.0.1", found

    def stop(self) -> None:
        for device in self.devices:
            device.stop()


@pytest.fixture
def lights_net(monkeypatch: pytest.MonkeyPatch) -> Iterator[Net]:
    fake = Net()
    monkeypatch.setattr(network, "redirect", fake)
    try:
        yield fake
    finally:
        fake.stop()
        assert fake.surprises == []


# --- HTTP -----------------------------------------------------------------------------------------------------------------


@dataclass
class Request:
    method: str
    path: str
    headers: dict[str, str]
    body: Any
    at: float


class HttpDevice:
    """Answers with what ``answer`` returns: (status, JSON). ``fail`` gives another answer to everything, ``hang`` none."""

    PORT = 80

    def __init__(self, context: ssl.SSLContext | None = None) -> None:
        self.requests: list[Request] = []
        self.problems: list[str] = []  # what a real one would have refused
        self.fail: tuple[int, Any] | None = None
        self.raw: bytes | None = None  # instead of JSON
        self.location = ""
        self.hang = False
        self.gone = False  # closes every connection without a word
        self.clock: Callable[[], float] = time.monotonic  # what ``Request.at`` is measured by
        self._over = threading.Event()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            wbufsize = -1

            def _go(self) -> None:
                if outer.gone:
                    self.close_connection = True
                    return
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                body = json.loads(raw) if raw else None
                headers = {k.lower(): v for k, v in self.headers.items()}
                request = Request(self.command, self.path, headers, body, outer.clock())
                outer.requests.append(request)
                if outer.hang:
                    outer._over.wait(30)
                    self.close_connection = True
                    return
                try:
                    status, answer = outer.fail if outer.fail is not None else outer.answer(request)
                except AssertionError as exc:
                    outer.problems.append(f"{request.method} {request.path}: {exc}")
                    status, answer = 500, None
                data = outer.raw if outer.raw is not None else json.dumps(answer).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                if outer.location:
                    self.send_header("Location", outer.location)
                self.end_headers()
                self.wfile.write(data)
                self.wfile.flush()

            do_GET = do_POST = do_PUT = do_DELETE = _go  # noqa: N815 - the names it looks for

            def log_message(self, format: str, *args: Any) -> None:
                del format, args

        class Server(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request: Any, client_address: Any) -> None:
                del request, client_address  # a client that hung up: part of what is tested

        self.server = Server(("127.0.0.1", 0), Handler)
        if context is not None:
            self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        ).start()

    def answer(self, request: Request) -> tuple[int, Any]:
        raise NotImplementedError

    def ports(self) -> dict[int, int]:
        return {self.PORT: self.server.server_address[1]}

    def stop(self) -> None:
        self._over.set()
        self.server.shutdown()
        self.server.server_close()
        assert self.problems == []

    def said(self, method: str, path: str) -> list[Any]:
        """The bodies of these requests."""
        return [r.body for r in self.requests if (r.method, r.path) == (method, path)]


# --- WLED -----------------------------------------------------------------------------------------------------------------


class Wled(HttpDevice):
    """WLED 0.15: ``/json/info``, ``/json/state``, live colors as DNRGB (21324) and DDP (4048)."""

    def __init__(self, segments: tuple[int, ...] = (60,), **info: Any) -> None:
        self.count = sum(segments)
        at, seg = 0, []
        for number, length in enumerate(segments):
            seg.append({"id": number, "start": at, "stop": at + length, "len": length, "grp": 1, "spc": 0, "of": 0, "on": True,
                        "frz": False, "bri": 255, "cct": 127, "set": 0, "n": f"Part {number}" if number else "",
                        "col": [[255, 160, 0], [0, 0, 0], [0, 0, 0]], "fx": 9, "sx": 128, "ix": 128, "pal": 6, "sel": number == 0,
                        "rev": False, "mi": False, "o1": False, "o2": False, "o3": False, "si": 0, "m12": 0})  # fmt: skip
            at += length
        self.state: dict[str, Any] = {"on": True, "bri": 180, "transition": 7, "ps": -1, "pl": -1, "lor": 0, "mainseg": 0,
                                      "udpn": {"send": False, "recv": True}, "seg": seg}  # fmt: skip
        self.info: dict[str, Any] = {"ver": "0.15.0", "name": "Shelf", "mac": "aabbccddeeff", "udpport": 21324, "liveseg": -1,
                                     "leds": {"count": self.count}, **info}  # fmt: skip
        self.receives_live = True  # "Receive UDP realtime"
        self.leds = bytearray(self.count * 3)
        self.shown: list[tuple[float, bytes]] = []  # what the strip showed and since when
        self.datagrams: list[bytes] = []
        self.live_until = 0.0
        self.sender = ""
        self._sockets: list[socket.socket] = []
        super().__init__()
        for take in (self._dnrgb, self._ddp):
            udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            udp.bind(("127.0.0.1", 0))
            udp.settimeout(0.05)
            self._sockets.append(udp)
            threading.Thread(target=self._listen, args=(udp, take), daemon=True).start()

    def ports(self) -> dict[int, int]:
        return {**super().ports(), int(self.info["udpport"]): self._sockets[0].getsockname()[1],
                4048: self._sockets[1].getsockname()[1]}  # fmt: skip

    def stop(self) -> None:
        for udp in self._sockets:
            udp.close()
        super().stop()

    @property
    def live(self) -> bool:
        return self.clock() < self.live_until

    def _listen(self, udp: socket.socket, take: Callable[[bytes], None]) -> None:
        while not self._over.is_set():
            try:
                data, address = udp.recvfrom(65535)
            except TimeoutError:
                continue
            except OSError:
                return
            self.datagrams.append(data)
            if self.receives_live:
                self.sender = address[0]
                try:
                    take(data)
                except AssertionError as exc:
                    self.problems.append(str(exc))

    def _dnrgb(self, data: bytes) -> None:
        # wled00/udp.cpp: 4 = DNRGB, then seconds (255: for good, 0: over), first LED, colors
        assert data[0] == 4, "only DNRGB is sent here"
        assert data[1] != 255, "this would leave the strip as it is for good"
        if data[1] == 0:
            self.live_until = 0.0
            return
        assert (len(data) - 4) % 3 == 0, "whole colors"
        assert len(data) <= 4 + 489 * 3, "at most 489 LEDs"
        self._show((data[2] << 8 | data[3]) * 3, data[4:], data[1])

    def _ddp(self, data: bytes) -> None:
        # http://www.3waylabs.com/ddp: flags, sequence, type, destination, offset, length
        assert data[0] & 0xC0 == 0x40, "version 1"
        assert data[3] == 1, "the default device"
        offset, length = int.from_bytes(data[4:8], "big"), int.from_bytes(data[8:10], "big")
        assert length == len(data) - 10, "the length it says"
        assert length <= 1440, "fits in one packet"
        assert offset % 3 == 0, "whole colors"
        self._show(offset, data[10:], 2.5, push=bool(data[0] & 1))

    def _show(self, offset: int, colors: bytes, seconds: float, *, push: bool = True) -> None:
        self.leds[offset : offset + len(colors)] = colors
        assert len(self.leds) == self.count * 3, "colors beyond the end of the strip"
        self.live_until = self.clock() + seconds
        if push:
            self.shown.append((self.clock(), bytes(self.leds)))

    def answer(self, request: Request) -> tuple[int, Any]:
        if (request.method, request.path) == ("GET", "/json/info"):
            return 200, {"live": self.live, "lip": self.sender if self.live else "", **self.info}
        if (request.method, request.path) == ("GET", "/json/state"):
            return 200, self.state
        if (request.method, request.path) == ("POST", "/json/state"):
            self._take_state(request.body)
            return 200, {"success": True}
        return 404, {"error": 4}

    def _take_state(self, body: dict[str, Any]) -> None:
        assert "psave" not in body, "never write to its memory"
        for key in ("on", "bri", "mainseg"):
            if key in body:
                self.state[key] = body[key]
        for name in ("ps", "pd"):
            if name in body:
                self.state["ps"] = body[name]
        for change in body.get("seg", []):
            own = next((s for s in self.state["seg"] if s["id"] == change["id"]), None)
            if own is not None:
                colors = change.get("col")
                own.update({k: v for k, v in change.items() if k != "col"})
                if colors is not None:
                    own["col"] = [*colors, *own["col"][len(colors) :]]


# --- Home Assistant -------------------------------------------------------------------------------------------------------


class HomeAssistant(HttpDevice):
    PORT = 8123
    TOKEN = "eyJhbGciOiJIUzI1NiJ9.a-long-lived-token.x"

    def __init__(self, context: ssl.SSLContext | None = None) -> None:
        self.slow = 0.0  # seconds until light.turn_on answers
        self.at_once = self.most_at_once = 0
        self.scenes: dict[str, dict[str, Any]] = {}
        self.knows_scenes = True
        color = {"supported_color_modes": ["color_temp", "xy"], "friendly_name": "Sofa lamp"}
        self.states: dict[str, dict[str, Any]] = {
            "light.sofa": {"state": "on", "attributes": {**color, "color_mode": "color_temp", "brightness": 200,
                                                         "color_temp_kelvin": 2700}},
            "light.shelf": {"state": "off", "attributes": {**color, "friendly_name": "Shelf", "brightness": None}},
            "light.desk": {"state": "on", "attributes": {"supported_color_modes": ["brightness"], "color_mode": "brightness",
                                                         "brightness": 90, "friendly_name": "Desk"}},
            "light.closet": {"state": "off", "attributes": {"supported_color_modes": ["onoff"], "friendly_name": "Closet"}},
            "light.cellar": {"state": "unavailable", "attributes": {**color, "friendly_name": "Cellar"}},
            "switch.heater": {"state": "on", "attributes": {"friendly_name": "Heater"}},
        }  # fmt: skip
        super().__init__(context)

    def answer(self, request: Request) -> tuple[int, Any]:
        if request.headers.get("authorization") != f"Bearer {self.TOKEN}":
            return 401, "401: Unauthorized"
        parts = request.path.split("/")
        if request.method == "GET" and request.path == "/api/":
            return 200, {"message": "API running."}
        if request.method == "GET" and request.path == "/api/states":
            return 200, [{"entity_id": k, **v} for k, v in self.states.items()]
        if request.method == "GET" and request.path.startswith("/api/states/"):
            found = self.states.get(parts[3])
            return (
                (200, {"entity_id": parts[3], **found}) if found else (404, {"message": "Entity not found."})
            )
        if request.method == "POST" and request.path.startswith("/api/services/"):
            return self._service(parts[3], parts[4], request.body)
        return 404, None

    def _service(self, domain: str, service: str, body: dict[str, Any]) -> tuple[int, Any]:
        entities = body.get("entity_id") or []
        entities = entities if isinstance(entities, list) else [entities]
        if (domain, service) == ("light", "turn_on"):
            assert "flash" not in body, "never flash"
            self.at_once += 1
            self.most_at_once = max(self.most_at_once, self.at_once)
            time.sleep(self.slow)
            self.at_once -= 1
            for entity in entities:
                attributes = self.states[entity]["attributes"]
                self.states[entity]["state"] = "on"
                if "brightness" in body:
                    attributes["brightness"] = body["brightness"]
                for name, mode in (
                    ("rgb_color", "rgb"),
                    ("xy_color", "xy"),
                    ("color_temp_kelvin", "color_temp"),
                ):
                    if name in body:
                        assert mode == "rgb" or mode in attributes["supported_color_modes"], (
                            f"{entity} has no {mode}"
                        )
                        attributes[name], attributes["color_mode"] = body[name], mode
        elif (domain, service) == ("light", "turn_off"):
            for entity in entities:
                self.states[entity]["state"] = "off"
        elif not self.knows_scenes:
            return 400, {"message": "Service not found."}
        elif (domain, service) == ("scene", "create"):
            self.scenes[f"scene.{body['scene_id']}"] = {
                e: json.loads(json.dumps(self.states[e])) for e in body["snapshot_entities"]
            }
            self.states[f"scene.{body['scene_id']}"] = {"state": "unknown", "attributes": {}}
        elif (domain, service) == ("scene", "turn_on"):
            for entity, state in self.scenes[entities[0]].items():
                self.states[entity] = json.loads(json.dumps(state))
        elif (domain, service) == ("scene", "delete"):
            self.scenes.pop(entities[0])
            self.states.pop(entities[0])
        else:
            return 400, {"message": "Service not found."}
        return 200, []


# --- certificates and Hue -------------------------------------------------------------------------------------------------


@dataclass
class Authority:
    key: ec.EllipticCurvePrivateKey
    certificate: x509.Certificate

    @property
    def pem(self) -> str:
        return self.certificate.public_bytes(serialization.Encoding.PEM).decode()


def _build(
    name: str, key: ec.EllipticCurvePrivateKey, issuer: Authority | None, *, ca: bool, ip: str | None, days: int
) -> x509.Certificate:  # fmt: skip
    now = datetime.datetime.now(datetime.UTC)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer.certificate.subject if issuer else subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=800))
        .not_valid_after(now + datetime.timedelta(days=days))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
    )
    if ip is not None:
        builder = builder.add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(ip))]), critical=False
        )
    return builder.sign(issuer.key if issuer else key, hashes.SHA256())


def authority(name: str = "Root of a maker") -> Authority:
    key = ec.generate_private_key(ec.SECP256R1())
    return Authority(key, _build(name, key, None, ca=True, ip=None, days=3000))


def server_context(
    name: str, *, by: Authority | None = None, ip: str | None = None, days: int = 300
) -> tuple[ssl.SSLContext, bytes]:  # fmt: skip
    """(the TLS side of a server with a certificate for ``name``, that certificate as DER); ``by`` None: signed by itself."""
    key = ec.generate_private_key(ec.SECP256R1())
    certificate = _build(name, key, by, ca=False, ip=ip, days=days)
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder) / "server.pem"
        file.write_bytes(certificate.public_bytes(serialization.Encoding.PEM)
                         + key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                             serialization.NoEncryption()))  # fmt: skip
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(file)
    return context, certificate.public_bytes(serialization.Encoding.DER)


def _uuid(name: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, name))


class HueBridge(HttpDevice):
    """A Hue bridge: pairing with its button, CLIP v2 for lamps, rooms and zones. Answers 429 to more than it can take."""

    PORT = 443
    KEY = "an-application-key-of-40-characters-long"

    def __init__(
        self,
        bridge_id: str = "ecb5fafffe123456",
        *,
        by: Authority | None = None,
        speaks_as: str | None = None,
    ) -> None:
        context, self.certificate = server_context(bridge_id, by=by)
        self.bridge_id = speaks_as or bridge_id
        self.pressed = False
        self.keys = {self.KEY}
        self.puts: list[tuple[float, str, dict[str, Any]]] = []
        self.busy = 0
        gamut = {
            "red": {"x": 0.6915, "y": 0.3083},
            "green": {"x": 0.17, "y": 0.7},
            "blue": {"x": 0.1532, "y": 0.0475},
        }
        self.lights: dict[str, dict[str, Any]] = {}
        for name, on, more in (
            ("Ceiling", True, {"color": {"xy": {"x": 0.4573, "y": 0.41}, "gamut": gamut, "gamut_type": "C"},
                               "color_temperature": {"mirek": 366, "mirek_valid": True}}),
            ("Corner", False, {"color": {"xy": {"x": 0.2, "y": 0.1}, "gamut": gamut, "gamut_type": "C"},
                               "color_temperature": {"mirek": None, "mirek_valid": False}}),
            ("Bedside", True, {"color_temperature": {"mirek": 400, "mirek_valid": True}}),
        ):  # fmt: skip
            ident = _uuid(f"light {name}")
            self.lights[ident] = {"id": ident, "type": "light", "owner": {"rid": _uuid(f"device {name}"), "rtype": "device"},
                                  "metadata": {"name": name, "archetype": "sultan_bulb"}, "on": {"on": on},
                                  "dimming": {"brightness": 70.0, "min_dim_level": 0.2}, "dynamics": {"status": "none"},
                                  **more}  # fmt: skip
        plug = _uuid("light Plug")
        self.lights[plug] = {"id": plug, "type": "light", "owner": {"rid": _uuid("device Plug"), "rtype": "device"},
                             "metadata": {"name": "Plug"}, "on": {"on": True}}  # fmt: skip
        self.group = _uuid("grouped Living room")
        self.rooms = [{"id": _uuid("room Living room"), "type": "room", "metadata": {"name": "Living room"},
                       "children": [{"rid": _uuid(f"device {n}"), "rtype": "device"} for n in ("Ceiling", "Corner", "Plug")],
                       "services": [{"rid": self.group, "rtype": "grouped_light"}]}]  # fmt: skip
        self.zones: list[dict[str, Any]] = []
        super().__init__(context)

    def light(self, name: str) -> dict[str, Any]:
        return self.lights[_uuid(f"light {name}")]

    def target(self, name: str) -> str:
        return f"light:{_uuid(f'light {name}')}"

    @property
    def room(self) -> str:
        return f"room:{self.rooms[0]['id']}"

    def answer(self, request: Request) -> tuple[int, Any]:
        if request.path == "/api/config":
            return 200, {
                "name": "Hue Bridge",
                "bridgeid": self.bridge_id.upper(),
                "modelid": "BSB002",
                "apiversion": "1.65.0",
            }
        if (request.method, request.path) == ("POST", "/api"):
            assert set(request.body) == {"devicetype"}, "only what is needed"
            if not self.pressed:
                return 200, [
                    {"error": {"type": 101, "address": "", "description": "link button not pressed"}}
                ]
            return 200, [{"success": {"username": self.KEY}}]
        if request.headers.get("hue-application-key") not in self.keys:
            return 403, None
        parts = request.path.split("/")
        assert parts[:4] == ["", "clip", "v2", "resource"], "the second version of its API"
        if request.method == "GET":
            found = {"light": list(self.lights.values()), "room": self.rooms, "zone": self.zones}[parts[4]]
            return 200, {"errors": [], "data": found}
        return self._put(parts[4], parts[5], request)

    def _put(self, kind: str, ident: str, request: Request) -> tuple[int, Any]:
        assert request.method == "PUT", "lamps are changed with PUT"
        now = request.at
        recent = [p for t, p, _ in self.puts if now - t < 1.0 and p.startswith(kind)]
        if len(recent) >= (1 if kind == "grouped_light" else 10):
            self.busy += 1
            return 429, {"errors": [{"description": "too many requests"}], "data": []}
        self.puts.append((now, f"{kind}/{ident}", request.body))
        if kind == "grouped_light":
            assert ident == self.group, "the group of the room"
            lamps = [v for v in self.lights.values() if v["metadata"]["name"] in ("Ceiling", "Corner")]
        else:
            lamps = [self.lights[ident]]
        for lamp in lamps:
            for key, value in request.body.items():
                if key == "color" and "color" in lamp:
                    lamp["color"]["xy"] = value["xy"]
                    lamp["color_temperature"]["mirek_valid"] = False
                elif key == "color_temperature":
                    lamp[key] = {"mirek": value["mirek"], "mirek_valid": True}
                elif key in ("on", "dimming"):
                    lamp[key] = {**lamp.get(key, {}), **value}
        return 200, {"errors": [], "data": [{"rid": ident, "rtype": kind}]}


# --- OpenRGB --------------------------------------------------------------------------------------------------------------


def _text(value: str) -> bytes:
    raw = value.encode() + b"\0"
    return struct.pack("<H", len(raw)) + raw


@dataclass
class RgbDevice:
    """``modes``: (name, flags, color mode). ``zones``: (name, LEDs)."""

    name: str
    zones: tuple[tuple[str, int], ...]
    modes: tuple[tuple[str, int, int], ...] = (("Direct", 1 << 5, 1), ("Rainbow", 1, 0))
    active: int = 1
    serial: str = "SN-1"
    colors: list[tuple[int, int, int]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.colors = self.colors or [(9, 8, 7)] * sum(n for _, n in self.zones)

    def mode(self, index: int, version: int) -> bytes:
        name, flags, color_mode = self.modes[index]
        out = _text(name) + struct.pack("<iIII", 7 + index, flags, 0, 100)
        if version >= 3:
            out += struct.pack("<II", 0, 100)
        out += struct.pack("<III", 0, 2, 50)
        if version >= 3:
            out += struct.pack("<I", 80)
        return out + struct.pack("<II", 1, color_mode) + struct.pack("<H", 1) + bytes((1, 2, 3, 0))

    def describe(self, version: int) -> bytes:
        out = struct.pack("<i", 3) + _text(self.name)
        if version >= 1:
            out += _text("Maker")
        out += _text("A device") + _text("1.0") + _text(self.serial) + _text("HID: /dev/hidraw3")
        out += struct.pack("<Hi", len(self.modes), self.active)
        for index in range(len(self.modes)):
            out += self.mode(index, version)
        out += struct.pack("<H", len(self.zones))
        for name, leds in self.zones:
            out += _text(name) + struct.pack("<iIIIH", 1, leds, leds, leds, 0)
            if version >= 4:
                out += struct.pack("<H", 1) + _text("First half") + struct.pack("<iII", 1, 0, leds // 2)
            if version >= 5:
                out += struct.pack("<I", 0)
        total = sum(n for _, n in self.zones)
        out += struct.pack("<H", total)
        for index in range(total):
            out += _text(f"LED {index}") + struct.pack("<I", index)
        out += struct.pack("<H", len(self.colors))
        for color in self.colors:
            out += bytes((*color, 0))
        if version >= 5:
            out += struct.pack("<H", 1) + _text("Other name") + struct.pack("<I", 1)
        return struct.pack("<I", len(out) + 4) + out


class OpenRgb:
    """OpenRGB's SDK server. ``version`` None: one that doesn't know the question for its version (0.3)."""

    def __init__(self, *devices: RgbDevice, version: int | None = 4) -> None:
        self.devices = list(devices) or [RgbDevice("Keyboard", (("Keys", 104), ("Logo", 2)))]
        self.version = version
        self.packets: list[tuple[float, int, int, bytes]] = []  # (when, packet id, device, body)
        self.names: list[str] = []
        self.problems: list[str] = []
        self.taking = True  # false: reads nothing more, as a program that hangs
        self._socket = socket.create_server(("127.0.0.1", 0))
        self._clients: list[socket.socket] = []
        threading.Thread(target=self._accept, daemon=True).start()

    def ports(self) -> dict[int, int]:
        return {6742: self._socket.getsockname()[1]}

    def stop(self) -> None:
        self._socket.close()
        self.drop()
        assert self.problems == []

    def drop(self) -> None:
        for client in self._clients:
            with contextlib.suppress(OSError):
                client.shutdown(socket.SHUT_RDWR)
            client.close()
        self._clients.clear()

    def _accept(self) -> None:
        while True:
            try:
                client, _ = self._socket.accept()
            except OSError:
                return
            self._clients.append(client)
            threading.Thread(target=self._serve, args=(client,), daemon=True).start()

    @staticmethod
    def _read(client: socket.socket, size: int) -> bytes:
        data = b""
        while len(data) < size:
            part = client.recv(size - len(data))
            if not part:
                raise ConnectionError
            data += part
        return data

    def _serve(self, client: socket.socket) -> None:
        version = 0
        try:
            while True:
                while not self.taking:
                    time.sleep(0.01)
                magic, device, ident, size = struct.unpack("<4sIII", self._read(client, 16))
                body = self._read(client, size) if size else b""
                assert magic == b"ORGB", "a packet begins with ORGB"
                self.packets.append((time.monotonic(), ident, device, body))
                version = self._take(client, ident, device, body, version)
        except (OSError, ConnectionError):
            return
        except AssertionError as exc:
            self.problems.append(str(exc))
            client.close()

    def _take(self, client: socket.socket, ident: int, device: int, body: bytes, version: int) -> int:
        def reply(data: bytes) -> None:
            client.sendall(struct.pack("<4sIII", b"ORGB", device, ident, len(data)) + data)

        assert ident != 1102, "never SAVEMODE"
        if ident == 40:
            if self.version is None:
                return 0  # doesn't know it, says nothing
            reply(struct.pack("<I", self.version))
            return min(self.version, int(struct.unpack("<I", body)[0]))
        if ident == 50:
            self.names.append(body.rstrip(b"\0").decode())
        elif ident == 0:
            reply(struct.pack("<I", len(self.devices)))
        elif ident == 1:
            assert len(body) == (4 if version else 0), "asks for the version that was agreed on"
            reply(self.devices[device].describe(version))
        elif ident == 1100:
            self.devices[device].active = 0
        elif ident == 1101:
            size, index = struct.unpack("<Ii", body[:8])
            assert size == len(body), "a block begins with its size"
            assert body[8:] == self.devices[device].mode(index, version), "a mode goes back as it came"
            self.devices[device].active = index
        elif ident == 1051:
            size, zone, count = struct.unpack("<IIH", body[:10])
            assert size == len(body) == 10 + 4 * count, "a block begins with its size"
            before = sum(n for _, n in self.devices[device].zones[:zone])
            assert count == self.devices[device].zones[zone][1], "a color for every LED of the zone"
            self._color(device, before, body[10:])
        elif ident == 1050:
            size, count = struct.unpack("<IH", body[:6])
            assert size == len(body) == 6 + 4 * count, "a block begins with its size"
            self._color(device, 0, body[6:])
        else:
            raise AssertionError(f"packet {ident} is never sent")
        return version

    def _color(self, device: int, at: int, data: bytes) -> None:
        for index in range(len(data) // 4):
            self.devices[device].colors[at + index] = (
                data[4 * index],
                data[4 * index + 1],
                data[4 * index + 2],
            )

    def changed(self, *devices: RgbDevice) -> None:
        """Another device was plugged in: every client is told."""
        self.devices = list(devices)
        for client in self._clients:
            client.sendall(struct.pack("<4sIII", b"ORGB", 0, 100, 0))

    def sent(self, ident: int) -> list[tuple[int, bytes]]:
        return [(device, body) for _, i, device, body in self.packets if i == ident]


class Clock:
    """Time that moves only when a test says so: give it to an adapter (``lamp.clock``) and to a stand-in (``device.clock``), and
    what is measured about the pace no longer depends on how fast the machine is."""

    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> float:
        """To the microsecond, so that ten steps of 0.1 seconds are a second and not a hair less."""
        self.now = round(self.now + seconds, 6)
        return self.now


def wait_for(check: Callable[[], Any], seconds: float = 30.0) -> Any:
    """Waits until ``check()`` is true and returns what it returned."""
    until = time.monotonic() + seconds
    while True:
        found = check()
        if found:
            return found
        assert time.monotonic() < until, "it didn't happen in time"
        time.sleep(0.01)


async def seen(check: Callable[[], Any], seconds: float = 30.0) -> Any:
    """The same in an event loop, which goes on meanwhile."""
    until = time.monotonic() + seconds
    while True:
        found = check()
        if found:
            return found
        assert time.monotonic() < until, "it didn't happen in time"
        await asyncio.sleep(0.01)


class Babbler:
    """Something else on the port: says its line to everybody."""

    def __init__(self, line: bytes, port: int = 6742) -> None:
        self.port = port
        self._socket = socket.create_server(("127.0.0.1", 0))
        self._clients: list[socket.socket] = []
        threading.Thread(target=self._accept, args=(line,), daemon=True).start()

    def _accept(self, line: bytes) -> None:
        with contextlib.suppress(OSError):
            while True:
                client, _ = self._socket.accept()
                self._clients.append(client)
                client.sendall(line)

    def ports(self) -> dict[int, int]:
        return {self.port: self._socket.getsockname()[1]}

    def stop(self) -> None:
        for client in (self._socket, *self._clients):
            client.close()
