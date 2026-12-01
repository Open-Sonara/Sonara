"""The cloud gateway's tokens and callback signatures (Phase 34), without a database: the same bytes as the Worker
(``deploy/cloud-gateway/test/vectors.json`` is shared with its tests), expiry, tampering, wrong secrets, rotation,
and the allowance ledger on a stand-in for enforcement's ``storage.quota``."""

from __future__ import annotations

import json
import types
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from sonara.core.errors import ValidationFailed
from sonara.services.storage import gateway

VECTORS = json.loads(
    (Path(__file__).resolve().parents[3] / "deploy" / "cloud-gateway" / "test" / "vectors.json").read_text(
        "utf-8"
    )
)
SECRET = "unit-test-gateway-secret-0123456789abcdef"
OTHER = "another-gateway-secret-0123456789abcdefgh"


def claims(**overrides: Any) -> dict[str, Any]:
    base = {"v": 1, "loc": str(uuid.uuid4()), "k": "music/a.flac", "u": str(uuid.uuid4()), "d": None, "sid": "s",
            "jti": "j", "iat": 1_000_000, "exp": 1_000_300, "b": 100, "sz": 100, "ct": "audio/flac", "mt": "audio",
            "p": "stream", "ms": 0, "top": False}  # fmt: skip
    return {**base, **overrides}


def test_tokens_match_the_workers_bytes() -> None:
    assert gateway.sign(VECTORS["claims"], VECTORS["secret"]) == VECTORS["token"]
    verified = gateway.verify(VECTORS["token"], [VECTORS["secret"]], now=VECTORS["claims"]["iat"] + 10)
    assert verified["k"] == VECTORS["claims"]["k"]  # non-ASCII: "Ärtist", an en dash
    assert verified["b"] == 4194304


def test_callback_signatures_match_the_workers() -> None:
    cb = VECTORS["callback"]
    signature = gateway.callback_signature(
        VECTORS["secret"], cb["kind"], cb["location_id"], cb["timestamp"], cb["body"].encode()
    )
    assert signature == cb["signature"]


def test_expiry_allows_the_clock_skew_and_no_more() -> None:
    token = gateway.sign(claims(), SECRET)
    assert gateway.verify(token, [SECRET], now=1_000_300 + 30)["jti"] == "j"
    with pytest.raises(gateway.InvalidToken) as err:
        gateway.verify(token, [SECRET], now=1_000_300 + 31)
    assert err.value.code == "token_expired"
    with pytest.raises(gateway.InvalidToken) as err:
        gateway.verify(token, [SECRET], now=1_000_000 - 31)  # issued "in the future"
    assert err.value.code == "invalid_token"


def test_tampering_and_wrong_secrets_are_refused() -> None:
    token = gateway.sign(claims(b=100), SECRET)
    version, payload, signature = token.split(".")
    bigger = json.loads(gateway.b64url_decode(payload))
    bigger["b"] = 10**12
    forged = f"{version}.{gateway.b64url(json.dumps(bigger).encode())}.{signature}"
    for bad in (forged, f"{version}.{payload}.{signature[:-2]}AA", "v2.x.y", "v1.!!.x", "", "a.b"):
        with pytest.raises(gateway.InvalidToken):
            gateway.verify(bad, [SECRET], now=1_000_000)
    with pytest.raises(gateway.InvalidToken):
        gateway.verify(token, [OTHER], now=1_000_000)
    # during a rotation either secret is accepted
    assert gateway.verify(token, [OTHER, SECRET], now=1_000_000)["b"] == 100


def test_signature_headers_take_one_signature_per_secret() -> None:
    a, b = "a" * 64, "b" * 64
    assert gateway._signatures(f"v1={a}, v1={b}") == [a, b]
    assert gateway._signatures(f"v0={a},v1=short,{b}") == []
    assert gateway._signatures(None) == []


def test_worker_addresses() -> None:
    assert gateway.check_url(" https://media.example.com/ ") == "https://media.example.com"
    assert (
        gateway.check_url("https://gw.example.workers.dev/sonara") == "https://gw.example.workers.dev/sonara"
    )
    for bad in ("http://media.example.com", "https://user:pw@media.example.com", "https://media.example.com/?a=1",
                "ftp://x", "https://", "https://media.example.com:port"):  # fmt: skip
        with pytest.raises(ValidationFailed):
            gateway.check_url(bad)


def test_budgets_and_fingerprints() -> None:
    mib = 1024**2
    assert gateway.initial_budget(5 * mib, 0) == 5 * mib
    assert gateway.initial_budget(100 * mib, 0) == gateway.GRANT_BYTES
    assert gateway.initial_budget(5 * mib, 4 * mib) == mib, "the rest of the file from where the player reads"
    assert gateway.initial_budget(None, 0) == gateway.GRANT_BYTES
    assert gateway.initial_budget(10, 50) == 0
    assert gateway.fingerprint(SECRET).startswith("sha256:") and len(gateway.fingerprint(SECRET)) == 15
    assert SECRET not in gateway.fingerprint(SECRET)
    assert gateway.media_class("video/mp4") == "video" and gateway.media_class("audio/flac") == "audio"


# --- the ledger on enforcement's quota module (a stand-in with the contract's names) -----------------------------


@dataclass(frozen=True)
class QuotaKey:
    user_id: uuid.UUID | None
    location_id: uuid.UUID | None
    device_id: uuid.UUID | None
    traffic_class: str
    media_type: str


@dataclass
class Reservation:
    id: str
    nbytes: int
    key: dict[str, Any] = field(default_factory=dict)


def fake_quota(limit: int) -> types.ModuleType:
    state: dict[str, Any] = {"reserved": 0, "committed": 0, "refunded": 0, "n": 0}

    def reserve(db: Any, *, key: QuotaKey, nbytes: int, strict: bool) -> Reservation | None:
        if state["reserved"] + nbytes > limit:
            return None
        state["reserved"] += nbytes
        state["n"] += 1
        return Reservation(id=f"r{state['n']}", nbytes=nbytes, key={"user": str(key.user_id)})

    def commit(reservation: Reservation, used: int) -> None:
        assert isinstance(reservation, Reservation), "loaded back from JSON"
        state["committed"] += used
        state["reserved"] -= reservation.nbytes

    def refund(reservation: Reservation) -> None:
        state["refunded"] += reservation.nbytes
        state["reserved"] -= reservation.nbytes

    module = types.ModuleType("sonara.services.storage.quota")
    module.QuotaKey = QuotaKey  # type: ignore[attr-defined]
    module.Reservation = Reservation  # type: ignore[attr-defined]
    module.reserve = reserve  # type: ignore[attr-defined]
    module.commit = commit  # type: ignore[attr-defined]
    module.refund = refund  # type: ignore[attr-defined]
    module.state = state  # type: ignore[attr-defined]
    return module


def test_quota_ledger_keeps_reservations_as_json_between_requests() -> None:
    quota = fake_quota(limit=1000)
    book = gateway.QuotaLedger(quota)
    record = {"user_id": str(uuid.uuid4()), "location_id": str(uuid.uuid4()), "device_id": None, "purpose": "prefetch",
              "media_type": "audio"}  # fmt: skip
    first = book.reserve(None, record=record, nbytes=600, strict=True)  # type: ignore[arg-type]
    assert first is not None
    json.dumps(first)  # what's kept in Redis
    assert book.reserve(None, record=record, nbytes=600, strict=True) is None  # type: ignore[arg-type]
    second = book.reserve(None, record=record, nbytes=300, strict=True)  # type: ignore[arg-type]
    assert second is not None
    book.commit(None, json.loads(json.dumps(first)), 450)  # type: ignore[arg-type]
    book.refund(None, json.loads(json.dumps(second)))  # type: ignore[arg-type]
    assert quota.state == {"reserved": 0, "committed": 450, "refunded": 300, "n": 2}  # type: ignore[attr-defined]
