from __future__ import annotations

import logging
import os
import sys
import threading
from pathlib import Path

import pytest
from pydantic import ValidationError
from starlette.requests import Request

from sonara.core import crypto
from sonara.core.errors import PathNotAllowed, RateLimited
from sonara.core.ids import uuid7
from sonara.core.logging import RedactionFilter, redact, redact_text
from sonara.core.net import client_ip, request_is_https
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.core.paths import resolve_within_bases, safe_join, sanitize_component
from sonara.core.ratelimit import Limit, RateLimiter
from sonara.core.redis import get_redis
from sonara.core.security import hash_password, hash_token, new_token, verify_password

# --- ids ----------------------------------------------------------------------------------------


def test_uuid7_version_variant_and_ordering() -> None:
    ids = [uuid7() for _ in range(5000)]
    assert all(u.version == 7 for u in ids)
    assert all(u.variant == "specified in RFC 4122" for u in ids)
    assert ids == sorted(ids), "ids generated in sequence must be strictly increasing"
    assert len(set(ids)) == len(ids)


# --- passwords and tokens -------------------------------------------------------------------------


def test_password_hash_roundtrip() -> None:
    hashed = hash_password("a very good password")
    assert hashed.startswith("$argon2id$")
    assert verify_password(hashed, "a very good password")
    assert not verify_password(hashed, "wrong password")
    assert not verify_password(None, "anything")
    assert not verify_password("not-a-hash", "anything")


def test_tokens_are_random_and_hash_stably() -> None:
    a, b = new_token(), new_token()
    assert a != b and len(a) >= 40
    assert hash_token(a) == hash_token(a)
    assert len(hash_token(a)) == 32


# --- paths -----------------------------------------------------------------------------------------


def test_resolve_within_bases_accepts_children(tmp_path: Path) -> None:
    child = tmp_path / "Rock"
    child.mkdir()
    resolved, base = resolve_within_bases(str(child), [tmp_path])
    assert resolved == Path(os.path.realpath(child))
    assert base == Path(os.path.realpath(tmp_path))


@pytest.mark.parametrize("suffix", ["..", "../..", "a/../../etc"])
def test_resolve_within_bases_rejects_traversal(tmp_path: Path, suffix: str) -> None:
    base = tmp_path / "base"
    base.mkdir()
    with pytest.raises(PathNotAllowed):
        resolve_within_bases(str(base / suffix), [base])


def test_resolve_within_bases_rejects_relative_and_nul(tmp_path: Path) -> None:
    with pytest.raises(PathNotAllowed):
        resolve_within_bases("music/rock", [tmp_path])
    with pytest.raises(PathNotAllowed):
        resolve_within_bases(str(tmp_path) + "\x00x", [tmp_path])


def test_resolve_within_bases_rejects_sibling_prefix(tmp_path: Path) -> None:
    base = tmp_path / "music"
    sibling = tmp_path / "music-private"
    base.mkdir()
    sibling.mkdir()
    with pytest.raises(PathNotAllowed):
        resolve_within_bases(str(sibling), [base])


def test_symlink_escape_is_rejected(tmp_path: Path) -> None:
    base = tmp_path / "base"
    outside = tmp_path / "outside"
    base.mkdir()
    outside.mkdir()
    link = base / "escape"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks not permitted on this platform")
    with pytest.raises(PathNotAllowed):
        resolve_within_bases(str(link), [base])
    with pytest.raises(PathNotAllowed):
        safe_join(base, "escape/file.flac")


def test_safe_join(tmp_path: Path) -> None:
    assert (
        safe_join(tmp_path, "Artist/Album/01.flac")
        == Path(os.path.realpath(tmp_path)) / "Artist/Album/01.flac"
    )
    for bad in ["../x", "/etc/passwd", "a/../../x", "a\\..\\..\\x"]:
        with pytest.raises(PathNotAllowed):
            safe_join(tmp_path, bad)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("AC/DC", "AC_DC"),
        ("What?", "What_"),
        ("  spaced   out  ", "spaced out"),
        ("trailing dots...", "trailing dots"),
        ("..", "Unknown"),
        ("", "Unknown"),
        ("CON", "_CON"),
        ("nul.txt", "_nul.txt"),
        ("tab\there", "tab_here"),
        ("Beyoncé", "Beyoncé"),
    ],
)
def test_sanitize_component(raw: str, expected: str) -> None:
    assert sanitize_component(raw) == expected


def test_sanitize_component_truncates_utf8_safely() -> None:
    value = sanitize_component("é" * 300)
    assert len(value.encode("utf-8")) <= 255
    value.encode("utf-8").decode("utf-8")


# --- logging redaction -------------------------------------------------------------------------------


def test_redact_structures_and_text() -> None:
    data = {
        "username": "zoey",
        "password": "hunter2",
        "nested": {"api_key": "x", "ok": 1},
        "list": ["Bearer abc.def"],
    }
    out = redact(data)
    assert out["username"] == "zoey"
    assert out["password"] == "[REDACTED]"
    assert out["nested"] == {"api_key": "[REDACTED]", "ok": 1}
    assert out["list"] == ["Bearer [REDACTED]"]
    assert "s3cret" not in redact_text("postgresql://sonara:s3cret@db/sonara")
    assert "abc" not in redact_text("token=abc&x=1")


def test_redaction_filter_scrubs_records() -> None:
    record = logging.LogRecord("t", logging.INFO, __file__, 1, "login with password=%s", ("x",), None)
    record.client_secret = "shh"
    RedactionFilter().filter(record)
    assert "shh" not in str(record.__dict__)
    assert record.getMessage() == "login with password=[REDACTED]"


# --- pagination ------------------------------------------------------------------------------------------


def test_cursor_roundtrip_and_validation() -> None:
    cursor = encode_cursor(["abc", "123"])
    assert decode_cursor(cursor, 2) == ["abc", "123"]
    from sonara.core.errors import BadRequest

    with pytest.raises(BadRequest):
        decode_cursor(cursor, 1)
    with pytest.raises(BadRequest):
        decode_cursor("!!!not-base64", 1)


# --- client IP resolution ----------------------------------------------------------------------------------


def _request(peer: str, headers: dict[str, str] | None = None, scheme: str = "http") -> Request:
    raw = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    return Request({"type": "http", "client": (peer, 1234), "headers": raw, "scheme": scheme, "path": "/",
                    "server": ("testserver", 80), "query_string": b"", "method": "GET"})  # fmt: skip


def test_client_ip_ignores_forwarded_header_from_untrusted_peer() -> None:
    assert client_ip(_request("203.0.113.9", {"X-Forwarded-For": "1.2.3.4"})) == "203.0.113.9"


def test_client_ip_walks_trusted_chain() -> None:
    req = _request("10.0.0.5", {"X-Forwarded-For": "1.2.3.4, 198.51.100.7, 10.0.0.2"})
    assert client_ip(req) == "198.51.100.7"


def test_https_detection_requires_trusted_proxy() -> None:
    assert request_is_https(_request("10.0.0.5", {"X-Forwarded-Proto": "https"}))
    assert not request_is_https(_request("203.0.113.9", {"X-Forwarded-Proto": "https"}))
    assert request_is_https(_request("203.0.113.9", scheme="https"))


# --- rate limiting ---------------------------------------------------------------------------------------------


def test_rate_limiter_blocks_after_limit() -> None:
    limiter = RateLimiter(get_redis())
    limit = Limit("t:user", 3, 60)
    for _ in range(3):
        limiter.check(limit)
        limiter.hit(limit)
    with pytest.raises(RateLimited) as info:
        limiter.check(limit)
    assert info.value.headers and int(info.value.headers["Retry-After"]) > 0
    limiter.reset(limit)
    limiter.check(limit)


# --- settings ----------------------------------------------------------------------------------


def test_empty_environment_variables_count_as_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    # docker-compose.yml passes optional settings left blank in .env as empty strings.
    from sonara.core.config import Settings

    for name in ("SECRET_KEY", "SETUP_TOKEN", "PUBLIC_URL", "DEMO_PLAYLIST", "TIDAL_COUNTRY", "LOG_LEVEL"):
        monkeypatch.setenv(f"SONARA_{name}", "")
    settings = Settings(_env_file=None)
    assert settings.secret_key is None  # a key is generated and kept in the data folder
    assert settings.setup_token is None  # the setup wizard doesn't ask for a token
    assert settings.public_url is None
    assert settings.demo_playlist is None
    assert settings.tidal_country is None  # US, unless saved under API keys
    assert settings.log_level == "INFO"


# --- secret key & credential encryption ------------------------------------------------------------------------


def test_secret_file_created_once_under_concurrency(tmp_path: Path) -> None:
    results: list[bytes] = []

    def worker() -> None:
        results.append(crypto.load_or_create_secret(tmp_path))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(results) == 8 and len(set(results)) == 1  # every thread got the key, none failed
    assert len(results[0]) >= 48
    if sys.platform != "win32":
        assert (tmp_path / "secret.key").stat().st_mode & 0o777 == 0o600


def test_encrypt_decrypt_roundtrip() -> None:
    token = crypto.encrypt_secret("spotify-client-secret")
    assert b"spotify" not in token
    assert crypto.decrypt_secret(token) == "spotify-client-secret"
    with pytest.raises(crypto.CredentialDecryptionError):
        crypto.decrypt_secret(token[:-4] + b"AAAA")


# --- settings schemas ------------------------------------------------------------------------------------------------


def test_library_template_validation() -> None:
    from sonara.services.settings import LibrarySettings

    assert LibrarySettings(organization_template="{artist}/{album}/{track} - {title}")
    for bad in [
        "/abs/{title}",
        "{artist}/../{title}",
        "{artist}/{album}",
        "{nope}/{title}",
        "{artist/{title}",
        "C:/{title}",
    ]:
        with pytest.raises(ValidationError):
            LibrarySettings(organization_template=bad)


def test_transcoding_bitrates_must_be_ordered() -> None:
    from sonara.services.settings import TranscodingSettings

    with pytest.raises(ValidationError):
        TranscodingSettings(high_kbps=128, standard_kbps=192, data_saver_kbps=64)


def test_download_concurrency_respects_env_ceiling() -> None:
    from sonara.core.config import get_settings
    from sonara.services.settings import BackgroundSettings

    ceiling = get_settings().max_download_concurrency
    assert BackgroundSettings(download_concurrency=ceiling).download_concurrency == ceiling
    with pytest.raises(ValidationError):
        BackgroundSettings(download_concurrency=ceiling + 1)


def test_settings_reject_unknown_keys() -> None:
    from sonara.services.settings import AudioSettings

    with pytest.raises(ValidationError):
        AudioSettings.model_validate({"preferred_formats": ["flac"], "surprise": True})
