"""Philips Hue (CLIP API v2, https://developers.meethue.com/develop/hue-api-v2/): the lamps, rooms and zones of a bridge.

**Limits.** The bridge takes about ten commands a second for lamps and one a second for rooms and zones, and asks not to be used
for fast changes (that is what its entertainment mode is for, which needs a protocol Sonara doesn't speak). So: colors that
follow the mood, faded by the bridge (``dynamics.duration``), never a flash per beat. A command that isn't due is never sent
later.

**Pairing** (:func:`pair`): the bridge gives out an application key after somebody pressed its button. The key is kept encrypted and
never shown.

**Certificate.** The bridge speaks https only, with a certificate for its *bridge id*, not for its address, so checking the address
always fails, and not checking at all would hand the key to anyone in the network who answers first. Sonara checks both things that
can be checked: the certificate is signed by one of Signify's two authorities (:data:`ROOTS`), and it is for the bridge that was
paired. Very old bridges signed theirs themselves, and so would somebody in between: such a certificate is shown to the
administrator first, and only once they accept it is the bridge asked for a key. That one certificate is remembered and nothing
else is accepted afterwards. Compare the bridge id with the one on the bottom of the bridge or in the Hue app when pairing.

**Before and after.** There is no command for "remember this", so the state of every lamp is read before the first change and
written back, lamp by lamp, at most ten a second. A lamp somebody switched off meanwhile stays off.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import Any

from cryptography import x509
from cryptography.x509.oid import NameOID

from sonara.services.visualizer.lights import color, network
from sonara.services.visualizer.lights.adapters.base import (
    MAX_TARGETS,
    Adapter,
    Found,
    Frame,
    Link,
    Snapshot,
    Target,
    clean_name,
    number,
)
from sonara.services.visualizer.lights.errors import LightError

# Signify's own authorities (public certificates): "root-bridge", valid until 2038, and "Hue Root CA 01", until 2050
ROOTS = """\
-----BEGIN CERTIFICATE-----
MIICMjCCAdigAwIBAgIUO7FSLbaxikuXAljzVaurLXWmFw4wCgYIKoZIzj0EAwIw
OTELMAkGA1UEBhMCTkwxFDASBgNVBAoMC1BoaWxpcHMgSHVlMRQwEgYDVQQDDAty
b290LWJyaWRnZTAiGA8yMDE3MDEwMTAwMDAwMFoYDzIwMzgwMTE5MDMxNDA3WjA5
MQswCQYDVQQGEwJOTDEUMBIGA1UECgwLUGhpbGlwcyBIdWUxFDASBgNVBAMMC3Jv
b3QtYnJpZGdlMFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEjNw2tx2AplOf9x86
aTdvEcL1FU65QDxziKvBpW9XXSIcibAeQiKxegpq8Exbr9v6LBnYbna2VcaK0G22
jOKkTqOBuTCBtjAPBgNVHRMBAf8EBTADAQH/MA4GA1UdDwEB/wQEAwIBhjAdBgNV
HQ4EFgQUZ2ONTFrDT6o8ItRnKfqWKnHFGmQwdAYDVR0jBG0wa4AUZ2ONTFrDT6o8
ItRnKfqWKnHFGmShPaQ7MDkxCzAJBgNVBAYTAk5MMRQwEgYDVQQKDAtQaGlsaXBz
IEh1ZTEUMBIGA1UEAwwLcm9vdC1icmlkZ2WCFDuxUi22sYpLlwJY81Wrqy11phcO
MAoGCCqGSM49BAMCA0gAMEUCIEBYYEOsa07TH7E5MJnGw557lVkORgit2Rm1h3B2
sFgDAiEA1Fj/C3AN5psFMjo0//mrQebo0eKd3aWRx+pQY08mk48=
-----END CERTIFICATE-----
-----BEGIN CERTIFICATE-----
MIIBzDCCAXOgAwIBAgICEAAwCgYIKoZIzj0EAwIwPDELMAkGA1UEBhMCTkwxFDAS
BgNVBAoMC1NpZ25pZnkgSHVlMRcwFQYDVQQDDA5IdWUgUm9vdCBDQSAwMTAgFw0y
NTAyMjUwMDAwMDBaGA8yMDUwMTIzMTIzNTk1OVowPDELMAkGA1UEBhMCTkwxFDAS
BgNVBAoMC1NpZ25pZnkgSHVlMRcwFQYDVQQDDA5IdWUgUm9vdCBDQSAwMTBZMBMG
ByqGSM49AgEGCCqGSM49AwEHA0IABFfOO0jfSAUXGQ9kjEDzyBrcMQ3ItyA5krE+
cyvb1Y3xFti7KlAad8UOnAx0FBLn7HZrlmIwm1QnX0fK3LPM13mjYzBhMB0GA1Ud
DgQWBBTF1pSpsCASX/z0VHLigxU2CAaqoTAfBgNVHSMEGDAWgBTF1pSpsCASX/z0
VHLigxU2CAaqoTAPBgNVHRMBAf8EBTADAQH/MA4GA1UdDwEB/wQEAwIBBjAKBggq
hkjOPQQDAgNHADBEAiAk7duT+IHbOGO4UUuGLAEpyYejGZK9Z7V9oSfnvuQ5BQIg
IYSgwwxHXm73/JgcU9lAM6c8Bmu3UE3kBIUwBs1qXFw=
-----END CERTIFICATE-----
"""

BRIDGE_ID = re.compile(r"^[0-9a-f]{16}$")
UUID = re.compile(r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
DEVICE_TYPE = "sonara#server"
LAMPS_PER_S, ROOMS_PER_S = 8.0, 1.0
PER_LAMP_S = 0.4  # the same lamp again
MAX_LIST = 4 * 1024 * 1024
Point = tuple[float, float]


def bridge_id_of(der: bytes) -> str:
    """The bridge a certificate is for (its common name)."""
    try:
        names = x509.load_der_x509_certificate(der).subject.get_attributes_for_oid(NameOID.COMMON_NAME)
        found = str(names[0].value).lower() if names else ""
    except ValueError:
        found = ""
    if not BRIDGE_ID.fullmatch(found):
        raise LightError("wrong_device")
    return found


def _same(pem: str, der: bytes) -> bool:
    """Whether the certificate somebody accepted (PEM) is the one presented (DER)."""
    if not pem:
        return False
    try:
        return x509.load_pem_x509_certificate(pem.encode()) == x509.load_der_x509_certificate(der)
    except ValueError:
        return False


@dataclass(frozen=True, slots=True)
class Bridge:
    """``certificate``: PEM of the one certificate that is accepted; empty when Signify's authorities signed it."""

    id: str
    certificate: str = ""


async def _http(
    address: network.Address, pinned: network.Pinned, bridge: Bridge, key: str = ""
) -> network.Http:
    return network.Http(
        address, pinned, headers={"hue-application-key": key} if key else None, name=bridge.id,
        context=network.trust_only(bridge.certificate or ROOTS, name=True),
    )  # fmt: skip


async def meet(address: network.Address, accepted: str = "") -> tuple[Bridge, network.Http]:
    """Which bridge is at an address, checked as well as it can be before anything secret is said. ``accepted``: the PEM of a
    certificate not signed by Signify that an administrator compared and accepted; without it such a bridge is refused with
    ``certificate_unknown`` and ``details["pem"]`` to show, before it's asked for a key."""
    pinned = await asyncio.to_thread(network.pin, address, public=False)
    der = await network.certificate_of(address, pinned)
    bridge = Bridge(bridge_id_of(der))
    http = await _http(address, pinned, bridge)
    try:
        status, config = await http.ask("GET", "/api/config")
    except LightError as exc:
        await http.close()
        if exc.code != "certificate_changed":
            raise
        # Not signed by Signify: a very old bridge, or somebody in between. Only the certificate somebody accepted goes on,
        # and from then on it is the only one.
        pem = network.to_pem(der)
        if not _same(accepted, der):
            raise LightError("certificate_unknown", {"pem": pem, "bridge_id": bridge.id}) from None
        bridge = Bridge(bridge.id, pem)
        http = await _http(address, pinned, bridge)
        status, config = await http.ask("GET", "/api/config")
    if status != 200 or not isinstance(config, dict) or str(config.get("bridgeid", "")).lower() != bridge.id:
        await http.close()
        raise LightError("wrong_device")
    return bridge, http


async def pair(address: network.Address, accepted: str = "") -> tuple[Bridge, str | None]:
    """Ask for an application key. (bridge, key), or (bridge, None) while its button hasn't been pressed (it counts for 30
    seconds). ``accepted``: as for :func:`meet`."""
    bridge, http = await meet(address, accepted)
    try:
        status, answer = await http.ask("POST", "/api", {"devicetype": DEVICE_TYPE})
        http.good(status)
        first = answer[0] if isinstance(answer, list) and answer and isinstance(answer[0], dict) else {}
        success, error = first.get("success"), first.get("error")
        if isinstance(success, dict) and re.fullmatch(
            r"[A-Za-z0-9-]{16,128}", str(success.get("username") or "")
        ):
            return bridge, str(success["username"])
        if isinstance(error, dict) and error.get("type") == 101:
            return bridge, None
        raise LightError("rejected")
    finally:
        await http.close()


@dataclass(slots=True)
class _Call:
    """A lamp or a room of a zone, with what was sent to it last."""

    zone: str
    path: str
    room: bool
    color: bool
    gamut: tuple[Point, Point, Point] | None
    dimmest: float
    last: tuple[float, Point] | None = None
    sent_at: float = -1e9


def _gamut(light: dict[str, Any]) -> tuple[Point, Point, Point] | None:
    raw = (light.get("color") or {}).get("gamut")
    if not isinstance(raw, dict):
        return None
    points = []
    for name in ("red", "green", "blue"):
        point = raw.get(name) or {}
        x, y = number(point.get("x"), 0, 1), number(point.get("y"), 0, 1)
        if x is None or y is None:
            return None
        points.append((x, y))
    return points[0], points[1], points[2]


class Hue(Adapter):
    def __init__(self, link: Link) -> None:
        super().__init__(link)
        self.interval_s = 1 / LAMPS_PER_S
        self._http: network.Http | None = None
        self._lights: dict[str, dict[str, Any]] = {}
        self._groups: dict[str, dict[str, Any]] = {}  # target id -> {"name", "kind", "service", "lights"}
        self._calls: list[_Call] = []
        self._turn = 0
        self._room_at = -1e9
        self._lit: set[str] = set()  # paths we switched on

    async def open(self) -> None:
        bridge = Bridge(
            str(self.link.options.get("bridge_id") or "").lower(),
            str(self.link.options.get("certificate") or ""),
        )
        if not self.link.secret or not BRIDGE_ID.fullmatch(bridge.id):
            raise LightError("unauthorized")
        self._http = await _http(self.link.address, await self.pinned(), bridge, self.link.secret)
        self._lights = {r["id"]: r for r in await self._list("light") if isinstance(r.get("dimming"), dict)}
        self._groups = {}
        for kind in ("room", "zone"):
            for raw in await self._list(kind):
                service = next((s.get("rid") for s in raw.get("services") or []
                                if isinstance(s, dict) and s.get("rtype") == "grouped_light"), None)  # fmt: skip
                children = {c.get("rid") for c in raw.get("children") or [] if isinstance(c, dict)}
                members = [i for i, light in self._lights.items()
                           if i in children or (light.get("owner") or {}).get("rid") in children]  # fmt: skip
                if isinstance(service, str) and UUID.fullmatch(service) and members:
                    name = clean_name((raw.get("metadata") or {}).get("name"), "Room")
                    self._groups[f"{kind}:{raw['id']}"] = {
                        "name": name,
                        "kind": kind,
                        "service": service,
                        "lights": members,
                    }
        if self.link.zones:
            self._plan()

    async def _list(self, kind: str) -> list[dict[str, Any]]:
        assert self._http is not None
        answer = await self._http.get(f"/clip/v2/resource/{kind}", max_bytes=MAX_LIST)
        data = answer.get("data") if isinstance(answer, dict) else None
        if not isinstance(data, list):
            raise LightError("bad_answer")
        return [r for r in data if isinstance(r, dict) and UUID.fullmatch(str(r.get("id")))]

    def _plan(self) -> None:
        known = {f"light:{i}" for i in self._lights} | set(self._groups)
        earlier = {(c.zone, c.path): c for c in self._calls}
        self._calls = []
        for zone, targets in self.zones_with(known):
            for target in targets:
                kind, _, ident = target.partition(":")
                if kind == "light":
                    lights, path = [self._lights[ident]], f"/clip/v2/resource/light/{ident}"
                else:
                    group = self._groups[target]
                    lights = [self._lights[i] for i in group["lights"]]
                    path = f"/clip/v2/resource/grouped_light/{group['service']}"
                dimmest = max(number(x["dimming"].get("min_dim_level"), 0, 100) or 1.0 for x in lights)
                call = _Call(zone.id, path, kind != "light", any(isinstance(x.get("color"), dict) for x in lights),
                             _gamut(lights[0]) if len(lights) == 1 else None, max(1.0, dimmest))  # fmt: skip
                now = [(number(x["dimming"].get("brightness"), 0, 100) or 0.0) / 100 for x in lights
                       if (x.get("on") or {}).get("on")]  # fmt: skip
                self._levels.setdefault(path, sum(now) / len(lights))
                before = earlier.get((call.zone, call.path))
                if before is not None:
                    call.sent_at = before.sent_at
                self._calls.append(call)

    async def probe(self) -> Found:
        targets = [Target(ident, g["name"], "room" if g["kind"] == "room" else "group",
                          any(isinstance(self._lights[i].get("color"), dict) for i in g["lights"]))
                   for ident, g in self._groups.items()]  # fmt: skip
        targets += [Target(f"light:{i}", clean_name((x.get("metadata") or {}).get("name"), "Lamp"), "light",
                           isinstance(x.get("color"), dict)) for i, x in self._lights.items()]  # fmt: skip
        order = {"room": 0, "group": 1, "light": 2}
        targets.sort(key=lambda t: (order[t.kind], t.name.casefold(), t.id))
        notes = ["hue_mood_only", "hue_rooms_slow"]
        if self.link.options.get("certificate"):
            notes.append("hue_old_certificate")
        if len(targets) > MAX_TARGETS:
            notes.append("too_many_targets")
        return Found("Hue Bridge", "Philips Hue", str(self.link.options.get("bridge_id") or ""), tuple(targets[:MAX_TARGETS]),
                     LAMPS_PER_S, tuple(notes))  # fmt: skip

    # --- the state before -------------------------------------------------------------------------------------------------

    def _used_lights(self) -> list[str]:
        used: dict[str, None] = {}
        for zone in self.link.zones:
            for target in zone.targets:
                kind, _, ident = target.partition(":")
                for light in [ident] if kind == "light" else self._groups.get(target, {}).get("lights", []):
                    if light in self._lights:
                        used[light] = None
        return list(used)

    async def snapshot(self) -> Snapshot | None:
        return {"lights": {i: _state(self._lights[i]) for i in self._used_lights()}}

    async def restore(self, before: Snapshot | None) -> None:
        if not before or self._http is None:
            return
        states = {
            i: s for i, s in (before.get("lights") or {}).items() if UUID.fullmatch(i) and isinstance(s, dict)
        }
        now = {r["id"]: r for r in await self._list("light")}
        worst: LightError | None = None
        for ident, state in states.items():
            if ident not in now:
                continue
            is_on = bool((now[ident].get("on") or {}).get("on"))
            if self._lit and not is_on and state.get("on"):
                continue  # somebody switched it off meanwhile
            path = f"/clip/v2/resource/light/{ident}"
            for body in _bodies(state, is_on):
                try:
                    await self._put(path, body)
                except LightError as exc:
                    if exc.code == "unauthorized":
                        raise
                    worst = exc  # the others still go back
                await asyncio.sleep(1 / LAMPS_PER_S)
        if worst is not None:
            raise worst

    async def _put(self, path: str, body: dict[str, Any]) -> None:
        assert self._http is not None
        status, _ = await self._http.ask("PUT", path, body)
        self._http.good(status)

    # --- colors -----------------------------------------------------------------------------------------------------------

    async def apply(self, frame: Frame) -> float:
        now = self.clock()
        rooms, lamps = sum(c.room for c in self._calls), sum(not c.room for c in self._calls)
        every = {True: max(1.0, rooms / ROOMS_PER_S), False: max(PER_LAMP_S, lamps / LAMPS_PER_S)}
        for _ in range(len(self._calls)):
            call = self._calls[self._turn % len(self._calls)]
            self._turn += 1
            shade = frame.zones.get(call.zone)
            if shade is None or now - call.sent_at < every[call.room] * 0.95:
                continue
            if call.room and now - self._room_at < 0.95 / ROOMS_PER_S:
                continue
            one, bright = shade.one()
            point = color.xy(one, call.gamut)
            if (
                call.last is not None
                and abs(call.last[0] - max(call.dimmest, 100 * bright)) < 1.5
                and _near(call.last[1], point)
            ):
                continue
            level = round(max(call.dimmest, 100 * self.step(call.path, bright, frame)), 1)
            body: dict[str, Any] = {"dimming": {"brightness": level},
                                    "dynamics": {"duration": max(round(every[call.room] * 1000), frame.transition_ms)}}  # fmt: skip
            if call.color:
                body["color"] = {"xy": {"x": point[0], "y": point[1]}}
            if call.path not in self._lit:
                body["on"] = {"on": True}
            call.sent_at = now
            if call.room:
                self._room_at = now
            await self._put(call.path, body)
            call.last = (level, point)
            self._lit.add(call.path)
            break
        return self.interval_s

    async def close(self) -> None:
        if self._http is not None:
            await self._http.close()
        self._http = None


def _near(a: Point, b: Point) -> bool:
    return abs(a[0] - b[0]) < 0.006 and abs(a[1] - b[1]) < 0.006


def _state(light: dict[str, Any]) -> dict[str, Any]:
    """What a lamp shows, in the words it's told again later."""
    out: dict[str, Any] = {"on": bool((light.get("on") or {}).get("on")),
                           "brightness": number((light.get("dimming") or {}).get("brightness"), 0, 100)}  # fmt: skip
    temperature = light.get("color_temperature") or {}
    if temperature.get("mirek_valid") and number(temperature.get("mirek"), 50, 1000) is not None:
        out["mirek"] = round(float(temperature["mirek"]))
    else:
        point = (light.get("color") or {}).get("xy") or {}
        x, y = number(point.get("x"), 0, 1), number(point.get("y"), 0, 1)
        if x is not None and y is not None:
            out["xy"] = [x, y]
    points = (light.get("gradient") or {}).get("points")
    if isinstance(points, list) and len(points) >= 2:
        out["gradient"] = [p for p in points[:20] if isinstance(p, dict)]
    effect = (light.get("effects") or {}).get("status")
    if isinstance(effect, str) and effect not in ("no_effect", "") and len(effect) <= 40:
        out["effect"] = effect
    return out


def _bodies(state: dict[str, Any], is_on: bool) -> list[dict[str, Any]]:
    """The commands that bring a lamp back. One that was off gets its old color first, while it can still take it, so it
    doesn't come on in ours the next time."""
    body: dict[str, Any] = {"dynamics": {"duration": 800 if state.get("on") else 0}}
    if state.get("brightness"):
        body["dimming"] = {"brightness": state["brightness"]}
    if state.get("mirek"):
        body["color_temperature"] = {"mirek": state["mirek"]}
    elif state.get("gradient"):
        body["gradient"] = {"points": state["gradient"]}
    elif state.get("xy"):
        body["color"] = {"xy": {"x": state["xy"][0], "y": state["xy"][1]}}
    if state.get("on"):
        bodies = [{"on": {"on": True}, **body}]
        if state.get("effect"):
            bodies.append({"effects": {"effect": state["effect"]}})
        return bodies
    return [body, {"on": {"on": False}}] if is_on else []
