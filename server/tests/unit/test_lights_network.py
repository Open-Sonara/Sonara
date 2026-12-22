"""Which addresses lights may be at, and what is checked before anything secret is said to one (Phase 44)."""

from __future__ import annotations

import asyncio
import logging
import socket
from typing import Any

import pytest

from sonara.core import outbound
from sonara.services.visualizer.lights import network
from sonara.services.visualizer.lights.adapters import Link, adapter
from sonara.services.visualizer.lights.errors import CODES, LightError, status_of
from tests import lights_fakes as fakes
from tests.lights_fakes import Net


@pytest.fixture(autouse=True)
def names(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    """Names that exist in a test, and the addresses they stand for."""
    names: dict[str, list[str]] = {}

    def resolver(host: str, port: int, **_: Any) -> list[tuple[Any, ...]]:
        if host not in names:
            raise socket.gaierror
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in names[host]]

    monkeypatch.setattr(outbound, "resolver", resolver)
    return names


@pytest.mark.parametrize(("kind", "text", "address"), [
    ("wled", "192.168.1.40", "http://192.168.1.40:80"),
    ("wled", " wled-shelf.lan ", "http://wled-shelf.lan:80"),
    ("wled", "HTTP://Shelf:8080/", "http://shelf:8080"),
    ("home_assistant", "homeassistant.lan", "http://homeassistant.lan:8123"),
    ("home_assistant", "https://ha.example.com", "https://ha.example.com:443"),
    ("hue", "192.168.1.2", "https://192.168.1.2:443"),
    ("openrgb", "pc.lan", "tcp://pc.lan:6742"),
    ("openrgb", "192.168.1.5:7000", "tcp://192.168.1.5:7000"),
    ("wled", "http://[fd00::1]", "http://[fd00::1]:80"),
])  # fmt: skip
def test_addresses_people_type(kind: str, text: str, address: str) -> None:
    assert str(network.parse(kind, text)) == address


@pytest.mark.parametrize(("kind", "text"), [
    ("wled", ""), ("wled", "a b"), ("wled", "192.168.1.40\r\nHost: x"), ("wled", "https://192.168.1.40"),
    ("wled", "http://user:secret@192.168.1.40"), ("wled", "192.168.1.40/json"), ("wled", "192.168.1.40?x=1"),
    ("wled", "192.168.1.40#x"), ("wled", "file:///etc/passwd"), ("wled", "http://"), ("wled", "192.168.1.40:99999"),
    ("wled", "192.168.1.40:0"), ("wled", "fe80::1%eth0"), ("hue", "http://192.168.1.2"), ("openrgb", "http://192.168.1.5"),
    ("home_assistant", "ftp://x"), ("wled", "a" * 300), ("wled", "-x"), ("wled", "[::1"), ("wled", "http://a..b"),
    ("wled", "tëst.lan"),
])  # fmt: skip
def test_what_isnt_an_address(kind: str, text: str) -> None:
    with pytest.raises(ValueError) as caught:  # noqa: PT011 - any sentence
        network.parse(kind, text)
    assert "secret" not in str(caught.value)


@pytest.mark.parametrize(("kind", "text", "code"), [
    ("wled", "127.0.0.1", "address_loopback"), ("wled", "http://[::1]", "address_loopback"),
    ("wled", "0.0.0.0", "address_loopback"),  # noqa: S104
    ("wled", "http://[::ffff:127.0.0.1]", "address_loopback"),
    ("wled", "169.254.169.254", "address_reserved"), ("wled", "224.0.0.1", "address_reserved"),
    ("wled", "255.255.255.255", "address_reserved"), ("wled", "http://[fe80::1]", "address_reserved"),
    ("wled", "8.8.8.8", "address_public"), ("hue", "8.8.8.8", "address_public"), ("openrgb", "8.8.8.8", "address_public"),
    ("home_assistant", "http://8.8.8.8", "address_plain_http"), ("home_assistant", "127.0.0.1", "address_loopback"),
    ("wled", "nobody.lan", "dns"),
    ("wled", "100.100.100.200", "address_reserved"), ("wled", "http://[fd00:ec2::254]", "address_reserved"),
    ("home_assistant", "https://168.63.129.16", "address_reserved"),
    ("wled", "http://[2002:7f00:1::1]", "address_reserved"), ("home_assistant", "https://[2001:0:4136:e378::1]", "address_reserved"),
])  # fmt: skip
def test_addresses_that_are_never_reached(kind: str, text: str, code: str) -> None:
    with pytest.raises(LightError) as caught:
        network.pin(network.parse(kind, text), public=not network.private_only(kind))
    assert caught.value.code == code


def test_every_address_of_a_name_counts(names: dict[str, list[str]]) -> None:
    names["shelf.lan"] = ["192.168.1.40"]
    assert network.pin(network.parse("wled", "shelf.lan"), public=False) == network.Pinned("192.168.1.40", 80)
    names["shelf.lan"] = ["192.168.1.40", "127.0.0.1"]
    with pytest.raises(LightError, match="address_loopback"):
        network.pin(network.parse("wled", "shelf.lan"), public=False)
    names["ha.example.com"] = ["93.184.216.34"]
    found = network.pin(network.parse("home_assistant", "https://ha.example.com"), public=True)
    assert found.ip == "93.184.216.34"


def test_a_name_that_changes_its_mind(names: dict[str, list[str]], lights_net: Net) -> None:
    """The address that was checked is the one that is used: the name is asked once per connection."""
    ip = lights_net.add(fakes.Wled())
    asked = []

    def rebinding(host: str, port: int, **_: Any) -> list[tuple[Any, ...]]:
        asked.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip if len(asked) == 1 else "127.0.0.1", port))]

    async def go() -> None:
        lamp = adapter(Link(network.parse("wled", "shelf.lan"), "wled"))
        await lamp.open()
        await lamp.probe()
        await lamp.close()

    outbound.resolver = rebinding  # the fixture puts it back
    asyncio.run(go())
    assert asked == ["shelf.lan"]


# --- certificates ---------------------------------------------------------------------------------------------------------

TOKEN = fakes.HomeAssistant.TOKEN


def _open(address: str, certificate: str = "") -> str:
    async def go() -> str:
        link = Link(
            network.parse("home_assistant", address),
            "home_assistant",
            secret=TOKEN,
            options={"certificate": certificate},
        )
        lamp = adapter(link)
        try:
            await lamp.open()
        except LightError as exc:
            return exc.code
        finally:
            await lamp.close()
        return "ok"

    return asyncio.run(go())


def test_a_certificate_that_was_accepted(lights_net: Net) -> None:
    """Something at home with its own certificate: not trusted until somebody accepts exactly this one."""
    context, der = fakes.server_context(
        "ha", days=-3
    )  # it also ran out, which doesn't make it another device
    house = fakes.HomeAssistant(context)
    ip = lights_net.add(house)
    address = f"https://{ip}:8123"
    assert _open(address) == "certificate_unknown"
    assert house.requests == []  # the token wasn't said
    parsed = network.parse("home_assistant", address)
    seen = asyncio.run(network.certificate_of(parsed, network.pin(parsed, public=True)))
    assert seen == der
    assert network.fingerprint(der).count(":") == 31
    assert _open(address, network.to_pem(der)) == "ok"
    _, other = fakes.server_context("ha")
    assert _open(address, network.to_pem(other)) == "certificate_changed"


def test_an_authority_of_ones_own(lights_net: Net) -> None:
    mine = fakes.authority("At home")
    context, _ = fakes.server_context("ha", by=mine)
    ip = lights_net.add(fakes.HomeAssistant(context))
    assert _open(f"https://{ip}:8123", mine.pem) == "ok"


def test_https_where_there_is_none(lights_net: Net) -> None:
    ip = lights_net.add(fakes.HomeAssistant())
    assert _open(f"https://{ip}:8123") == "wrong_device"


# --- errors ---------------------------------------------------------------------------------------------------------------


def test_errors_say_nothing_a_device_said() -> None:
    from sonara.models import visualizer as models

    for code, (status, sentence) in CODES.items():
        assert status in models.LIGHT_STATUSES
        assert len(code) <= 64
        assert sentence.endswith((".", ")."))
    assert LightError("<script>").code == "failed"
    assert status_of("nonsense") == "failing"


def test_a_token_is_nowhere_to_be_read(lights_net: Net, caplog: pytest.LogCaptureFixture) -> None:
    house = fakes.HomeAssistant()
    house.fail = (500, {"message": TOKEN})
    ip = lights_net.add(house)
    link = Link(network.parse("home_assistant", ip), "home_assistant", secret=TOKEN)
    assert TOKEN not in repr(link)

    async def go() -> LightError:
        with pytest.raises(LightError) as caught:
            await adapter(link).open()
        return caught.value

    with caplog.at_level(logging.DEBUG):
        error = asyncio.run(go())
    assert TOKEN not in repr(error) + error.message + str(error.details) + caplog.text
