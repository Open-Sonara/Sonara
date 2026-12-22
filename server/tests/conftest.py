"""Shared test fixtures.

Integration tests need a PostgreSQL database supplied via ``SONARA_TEST_DATABASE_URL``; the schema
is rebuilt from migrations once per session and tables are truncated after each test. Redis is
replaced by ``fakeredis``.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import tempfile
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

_TMP = Path(tempfile.mkdtemp(prefix="sonara-tests-"))
_TEST_DB = os.environ.get("SONARA_TEST_DATABASE_URL")

os.environ.update(
    {
        "SONARA_ENVIRONMENT": "test",
        "SONARA_LOG_FORMAT": "console",
        "SONARA_LOG_LEVEL": "WARNING",
        "SONARA_DATA_DIR": str(_TMP / "data"),
        "SONARA_DOWNLOADS_DIR": str(_TMP / "downloads"),
        "SONARA_LIBRARY_BASES": str(_TMP / "music"),
        "SONARA_SECRET_KEY": "test-secret-key-that-is-long-enough-1234567890",
        "SONARA_REDIS_URL": "redis://fake:6379/0",
        "SONARA_DATABASE_URL": _TEST_DB or "postgresql+psycopg://invalid@localhost:1/none",
        "SONARA_TRUSTED_PROXIES": "127.0.0.0/8,10.0.0.0/8",
        # moto's S3 server (the moto_s3 fixture) listens on 127.0.0.1; a development and test setting only
        "SONARA_STORAGE_ALLOW_LOOPBACK": "true",
        # Set but empty: no module directory (otherwise the official ones are the default, fetched from GitHub)
        "SONARA_REGISTRY_URL": "",
        "SONARA_OFFICIAL_MODULES_URL": "",
        "SONARA_COMMUNITY_MODULES_URL": "",
    }
)
(_TMP / "music").mkdir(parents=True, exist_ok=True)

import fakeredis  # noqa: E402
import redis  # noqa: E402

_FAKE_SERVER = fakeredis.FakeServer()


def _fake_from_url(cls: type, url: str, **kwargs: Any) -> fakeredis.FakeRedis:
    del cls, url
    return fakeredis.FakeRedis(server=_FAKE_SERVER, decode_responses=kwargs.get("decode_responses", True))


redis.Redis.from_url = classmethod(_fake_from_url)  # type: ignore[method-assign,assignment]

from sonara.core.redis import get_redis  # noqa: E402
from sonara.services import counters  # noqa: E402
from tests.lights_fakes import lights_net  # noqa: E402, F401 - stand-ins for lamps (Visualizer)
from tests.module_storage import loopback, storage_module  # noqa: E402, F401 - module storage adapter fixtures
from tests.storage_helpers import moto_s3, moto_server  # noqa: E402, F401 - Sonara Storage fixtures
from tests.vault_helpers import vault_dir  # noqa: E402, F401 - Sonara Vault fixtures

PRESERVED_TABLES = {"alembic_version", "permissions", "roles", "role_permissions"}
# Seeded by migrations but changed by tests: snapshotted after migrating and restored after each test.
RESEEDED_TABLES = (
    "genres",
    "genre_aliases",
    "moods",
    "mood_aliases",
    "recording_version_types",
    "storage_providers",  # the built-in provider "This server"
)
_SEED_ROWS: dict[str, list[dict[str, Any]]] = {}


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """``SONARA_TEST_PART=2/3`` runs the second of three parts of the suite, split by test file (CI runs the parts
    on machines of their own): every third file in path order, so files on one subject (the many Blend ones) are
    spread over all of them."""
    part = os.environ.get("SONARA_TEST_PART")
    if not part:
        return
    index, count = (int(number) for number in part.split("/"))
    files = sorted({item.path for item in items})
    kept = {path for position, path in enumerate(files) if position % count == index - 1}
    config.hook.pytest_deselected(items=[item for item in items if item.path not in kept])
    items[:] = [item for item in items if item.path in kept]


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    del session, exitstatus
    shutil.rmtree(_TMP, ignore_errors=True)


@pytest.fixture(scope="session")
def tmp_root() -> Path:
    return _TMP


@pytest.fixture(scope="session")
def music_base() -> Path:
    return _TMP / "music"


@pytest.fixture(autouse=True)
def _admins_follow_authorized_sources(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests of the authorized-source rules make their requests as administrators, who skip the list by default
    (``acquisition.admins_any_source``): hold them to it here. Tests of the override put the real check back."""
    from sonara.services import acquisition

    monkeypatch.setattr(acquisition, "admin_any_source", lambda db, user: False)


@pytest.fixture(autouse=True)
def _reset_redis() -> None:
    counters.drain()  # what the test before this one still had to write
    get_redis().flushall()


@pytest.fixture(autouse=True)
def _forget_flow_listeners() -> None:
    """Sonara Flow caches which event types workflows listen to, and modules' automation (per process): start each
    test afresh. Checking workflow files the command-line way (``portable.check_files``) turns module nodes off for
    the process; turn them back on."""
    from sonara.services.flow import intake
    from sonara.services.flow.nodes import modules as flow_modules

    intake.invalidate()
    flow_modules.forget()
    flow_modules.OFFLINE = False


@pytest.fixture(autouse=True)
def _forget_storage_caches() -> None:
    """Sonara Storage caches its settings, S3 clients, whether remote locations exist and whether the local cache
    has entries (per process). The background transfer settings are cached for 15 s: a window or pause one test
    sets would otherwise hold up the next test's transfers."""
    from sonara.core import network
    from sonara.services.storage import (
        background,
        cache,
        config,
        enforce,
        media,
        registry,
        routing,
        variants,
    )

    background.invalidate()
    config.invalidate()
    registry.forget()
    media.invalidate_remote_flag()
    routing.invalidate()
    cache.forget()
    network.invalidate()
    variants.invalidate()
    enforce.invalidate()  # allowances and protective actions


@pytest.fixture(autouse=True)
def _forget_server_caches() -> None:
    """What else is kept per process for a few seconds: who listens to events, maintenance mode, modules' catalogs and
    the recommendation index. The next test starts within milliseconds, so nothing here may count on time passing."""
    from sonara.providers.catalog import registry
    from sonara.services import hooks, maintenance
    from sonara.services.discovery import library_index

    hooks.forget_targets()
    maintenance.invalidate()
    registry.forget_modules()
    library_index.clear_cache()


@pytest.fixture(autouse=True)
def _forget_service_keys() -> None:
    """API keys saved on the page are cached per process: each test reads its own."""
    from sonara.services import service_keys

    service_keys.invalidate()


@pytest.fixture(autouse=True)
def _forget_subsonic_settings() -> None:
    """The subsonic settings group is cached per process for a few seconds: each test reads its own."""
    from sonara.services.subsonic import config

    config.invalidate()


@pytest.fixture(autouse=True)
def _forget_vault_settings() -> None:
    """The vault settings group and recovery state are cached per process for a few seconds: each test reads its
    own."""
    from sonara.services.vault import config

    config.invalidate()


@pytest.fixture(autouse=True)
def _forget_timemachine_settings() -> None:
    """The ``timemachine`` settings group is cached per process for 5 s; a test that changes it mustn't leak."""
    from sonara.services.timemachine import config

    config.invalidate()


@pytest.fixture(autouse=True)
def _forget_blend_settings() -> None:
    """The ``blend`` settings group is cached per process for 5 s. Handlers of Blend's signals fail loudly in tests
    (in production a failing one is logged and skipped)."""
    from sonara.services.blend import config, signals

    config.invalidate()
    signals.strict = True


@pytest.fixture(autouse=True)
def _fresh_scrobbling_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """The ``scrobbling`` settings group is cached per process for 5 s, and ListenBrainz gets one request per second:
    no test waits for that."""
    from sonara.services.scrobble import config
    from sonara.services.scrobble.clients import listenbrainz

    config.invalidate()
    monkeypatch.setattr(listenbrainz, "MIN_INTERVAL_MS", 0)


@pytest.fixture(autouse=True)
def _forget_insights_settings() -> None:
    """The ``insights`` settings group is cached per process for 5 s; a test that changes it mustn't leak. Handlers of
    Insights' signals fail loudly in tests (in production a failing one is logged and skipped)."""
    from sonara.services.insights import config, signals

    config.invalidate()
    signals.strict = True


@pytest.fixture(autouse=True)
def _forget_visualizer_settings() -> None:
    """The ``visualizer`` settings group is cached per process for 5 s; a test that changes it mustn't leak. Nor who was
    connected to ``/ws/visualizer``."""
    from sonara.services.visualizer import config, live

    config.invalidate()
    live.hub.reset()


@pytest.fixture(autouse=True)
def _forget_module_directories() -> None:
    """Module directories set on the page are cached per process: each test reads its own."""
    from sonara.services.modules import directory_settings

    directory_settings.invalidate()


@pytest.fixture(autouse=True)
def _no_youtube_thumbnails(monkeypatch: pytest.MonkeyPatch) -> None:
    """Downloads from YouTube fetch their video's thumbnail as a cover: never from the network in tests."""
    from sonara.services.videos import sources

    monkeypatch.setattr(sources, "fetch_thumbnail", lambda video_id: None)


@pytest.fixture(scope="session")
def migrated_db() -> str:
    if not _TEST_DB:
        pytest.skip("SONARA_TEST_DATABASE_URL is not set")
    from sqlalchemy import create_engine, text

    engine = create_engine(_TEST_DB)
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    engine.dispose()

    from sonara.db.migrations import upgrade_to_head

    upgrade_to_head()
    engine = create_engine(_TEST_DB)
    with engine.connect() as conn:
        for table in RESEEDED_TABLES:
            # Parents before children so self-referencing genres insert cleanly.
            order = " ORDER BY parent_id NULLS FIRST" if table == "genres" else ""
            _SEED_ROWS[table] = [
                dict(r._mapping)
                for r in conn.execute(text(f"SELECT * FROM {table}{order}"))  # noqa: S608
            ]
    engine.dispose()
    return _TEST_DB


# Above this, deleting rows one by one is slower than truncating, and what it leaves behind could change query plans.
_TRUNCATE_ABOVE_BYTES = 4 * 1024 * 1024


def _empty(conn: Any, tables: list[str]) -> None:
    """Empties the tables a test used. Truncating all 300 with their 1,100 indexes made every test two seconds slower.

    A table without a single page was never written to. The same lock as TRUNCATE's, so a transaction a test left open
    still stops the run instead of leaking its rows into the next test."""
    from sqlalchemy import text

    sizes = {
        str(name): int(size)
        for name, size in conn.execute(
            text(
                "SELECT c.relname, pg_relation_size(c.oid) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
                " WHERE n.nspname = 'public' AND c.relkind = 'r' AND pg_relation_size(c.oid) > 0"
            )
        )
    }
    used = [t for t in tables if t in sizes]
    superuser = conn.execute(text("SELECT current_setting('is_superuser')")).scalar() == "on"
    if not superuser or any(sizes[t] > _TRUNCATE_ABOVE_BYTES for t in used):
        conn.execute(text(f"TRUNCATE {', '.join(tables)} RESTART IDENTITY CASCADE"))
        return
    if used:
        conn.execute(text(f"LOCK TABLE {', '.join(used)} IN ACCESS EXCLUSIVE MODE"))
        conn.execute(text("SET LOCAL session_replication_role = replica"))  # no foreign keys, no triggers
        for table in used:
            conn.execute(text(f"DELETE FROM {table}"))  # noqa: S608
        conn.execute(text("SET LOCAL session_replication_role = DEFAULT"))
    # Every sequence (there are few): one that was moved but not used since looks like a fresh one in pg_sequences.
    for sequence in conn.execute(
        text("SELECT quote_ident(sequencename) FROM pg_sequences WHERE schemaname = 'public'")
    ).scalars():
        conn.execute(text(f"ALTER SEQUENCE {sequence} RESTART"))


@pytest.fixture
def db_clean(migrated_db: str) -> Iterator[None]:
    yield
    from sqlalchemy import text

    from sonara.db.base import Base
    from sonara.db.session import get_engine

    tables = [t.name for t in Base.metadata.sorted_tables if t.name not in PRESERVED_TABLES]
    with get_engine().begin() as conn:
        _empty(conn, tables)
        # roles made by tests (modules' service-account roles, the demo guests' role); their users are gone
        conn.execute(
            text("DELETE FROM roles WHERE code NOT IN ('admin', 'library_manager', 'user', 'restricted')")
        )
        for table in RESEEDED_TABLES:
            rows = _SEED_ROWS.get(table) or []
            if rows:
                conn.execute(Base.metadata.tables[table].insert(), rows)


@pytest.fixture
def db(db_clean: None) -> Iterator[Any]:
    from sonara.db.session import get_sessionmaker

    session = get_sessionmaker()()
    try:
        yield session
        session.commit()
    finally:
        session.close()


@pytest.fixture
def app(db_clean: None) -> Any:
    from sonara.main import create_app

    return create_app()


@pytest.fixture
def client(app: Any) -> Iterator[Any]:
    from fastapi.testclient import TestClient

    with TestClient(app, base_url="http://testserver") as c:
        yield c


@pytest.fixture(autouse=True)
def _end_entered_clients(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Clients a test entered by hand (``TestClient(app).__enter__()`` in helpers that sign somebody in) end with the test.
    Each one runs the app's lifespan on a thread of its own, which kept that test's whole app alive: about 30 MB a test,
    10 GB for a quarter of the suite, more than CI's machines have. One that doesn't end within ten seconds (a socket
    left open) is left behind as before."""
    from fastapi.testclient import TestClient

    entered: list[Any] = []
    enter = TestClient.__enter__

    def entering(self: Any) -> Any:
        entered.append(self)
        return enter(self)

    monkeypatch.setattr(TestClient, "__enter__", entering)
    yield

    def end(client: Any) -> None:
        with contextlib.suppress(Exception):
            client.__exit__(None, None, None)  # a second time is nothing for one that ended already

    for client in reversed(entered):
        ending = threading.Thread(target=end, args=(client,), daemon=True)
        ending.start()
        ending.join(10)


@pytest.fixture
def music_dir(music_base: Path) -> Iterator[Path]:
    """A fresh, empty directory inside the allowed library base."""
    path = Path(tempfile.mkdtemp(dir=music_base))
    yield path
    shutil.rmtree(path, ignore_errors=True)


@pytest.fixture(autouse=True)
def dispatched(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    """Capture tasks that would be sent to Celery instead of contacting a broker."""
    from sonara.worker import dispatch

    sent: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(dispatch, "sender", lambda name, kwargs, queue: sent.append((name, kwargs)))
    return sent
