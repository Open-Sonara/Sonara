"""The cloud gateway's tokens and callback signatures (Phase 34), without a database: the same bytes as the Worker
(``deploy/cloud-gateway/test/vectors.json`` is shared with its tests), expiry, tampering, wrong secrets, rotation,
and the allowance ledger on a stand-in for enforcement's ``storage.quota``."""

from __future__ import annotations

import json
import uuid
from datetime import date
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


# --- the ledger on enforcement's quota module (fakeredis with Lua; allowances stand in for the database) ----------


def test_quota_ledger_keeps_reservations_as_json_between_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    from sonara.core.redis import get_redis
    from sonara.services.storage import quota

    counter = quota.Counter(allowance_id=uuid.uuid4(), subject="*", period_start=date(2026, 12, 1),
                            period_end=date(2027, 1, 1), byte_limit=1000)  # fmt: skip
    seen: list[dict[str, Any]] = []

    def key_for(db: Any, **kw: Any) -> quota.QuotaKey:
        seen.append(kw)
        return quota.QuotaKey((counter,))

    def seed(db: Any, c: quota.Counter) -> None:  # the real seed reads the counters' Postgres mirror
        quota._script("seed", quota._SEED)(keys=[c.key, quota.REGISTRY_KEY], args=[0, 0, 0, 3600])

    monkeypatch.setattr(quota, "key_for", key_for)
    monkeypatch.setattr(quota, "seed", seed)

    class NoRows:
        def get(self, model: Any, ident: Any) -> None:
            return None

    db: Any = NoRows()
    book = gateway.QuotaLedger(quota)
    record = {"user_id": str(uuid.uuid4()), "location_id": str(uuid.uuid4()), "device_id": None, "purpose": "prefetch",
              "media_type": "audio"}  # fmt: skip
    first = book.reserve(db, record=record, nbytes=600, strict=True)
    assert first is not None
    json.dumps(first)  # what's kept in Redis
    assert book.reserve(db, record=record, nbytes=600, strict=True) is None  # all or nothing
    second = book.reserve(db, record=record, nbytes=300, strict=True)
    assert second is not None
    assert seen[0]["delivery"] == "gateway" and seen[0]["purpose"] == "prefetch"
    used = lambda: int(get_redis().hget(counter.key, "used") or 0)  # noqa: E731
    assert used() == 900
    book.commit(db, json.loads(json.dumps(first)), 450)
    book.refund(db, json.loads(json.dumps(second)))
    assert used() == 450
    late = book.reserve(
        db, record=record, nbytes=900, strict=False
    )  # usage reported late: charged past the limit
    assert late is not None
    book.commit(db, late, 900)
    assert used() == 1350
