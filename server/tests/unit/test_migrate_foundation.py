"""Sonara Migration (Phase 38) foundation without a database: the vocabularies and registries every builder relies
on, event payload guards, message redaction, the network policy, archive and file parsing safety, upload sniffing,
the migration context's policies, the module manifest's ``migration_adapters`` and the stubs' contract."""

from __future__ import annotations

import io
import ipaddress
import tarfile
import uuid
import zipfile
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from sonara.core.errors import SonaraError
from sonara.services.migrate import categories, events, history, records
from sonara.services.migrate import context as mctx
from sonara.services.migrate.adapters import registry
from sonara.services.migrate.archives import Limits, open_archive, safe_name
from sonara.services.migrate.base import NotSupported, SourceUnreachable, UnreadableFile, safe_message
from sonara.services.migrate.http import PUBLIC_ONLY, NetworkPolicy, check_address, validate_base_url
from sonara.services.migrate.parsing import CsvReader, check_xml, iter_json_array, iter_jsonl, load_small_json
from sonara.services.migrate.uploads import sniff
from sonara.services.settings import MigrationSettings

# --- vocabularies and registries ----------------------------------------------------------------------------------


def test_categories_are_complete_and_ordered() -> None:
    assert categories.CATEGORIES[0] == "users" and "playlists" in categories.CATEGORIES
    assert set(categories.INFO) == set(categories.CATEGORIES)
    positions = [categories.position(c) for c in categories.CATEGORIES]
    assert positions == sorted(positions)
    # every record type a category names exists
    for info in categories.INFO.values():
        assert (info.record in records.RECORD_TYPES) is (info.key not in categories.BUNDLE_ONLY)
    assert set(categories.BUNDLE_ONLY) == {"automation", "lyrics", "preferences", "settings"}
    assert set(categories.RUNNABLE_LEVELS) == {"full", "partial"}
    assert set(categories.DECLARED_LEVELS) <= set(categories.SUPPORT_LEVELS)


def test_every_builtin_adapter_loads_and_declares_known_categories() -> None:
    for adapter_id in registry.builtin_ids():
        adapter = registry.get(adapter_id)
        assert adapter.id == adapter_id and adapter.name
        assert set(adapter.categories) <= set(categories.CATEGORIES), adapter_id
        assert set(adapter.scopes) <= {"personal", "server"}
        for support in adapter.categories.values():
            assert support.level in categories.DECLARED_LEVELS
            assert support.level == "full" or support.reason, (adapter_id, support)
    # the playlist files adapter is the foundation's; the others wait for their builders
    assert registry.get("files").built is True


def test_unavailable_platforms_are_refused_with_a_reason() -> None:
    for adapter_id, item in registry.NOT_AVAILABLE.items():
        with pytest.raises(NotSupported) as caught:
            registry.get(adapter_id)
        assert item.reason in caught.value.message


def test_unbuilt_adapter_operations_say_so() -> None:
    from typing import ClassVar

    from sonara.services.migrate.adapters.base import BaseAdapter

    class Unbuilt(BaseAdapter):
        id: ClassVar[str] = "test_unbuilt"
        name: ClassVar[str] = "Unbuilt"
        built: ClassVar[bool] = False

    adapter = Unbuilt()
    assert registry.info(adapter).available is False
    with pytest.raises(NotSupported):
        adapter.test(None)  # type: ignore[arg-type]
    with pytest.raises(NotSupported):
        list(adapter.iter_records(None, "playlists", None))  # type: ignore[arg-type]


def test_settings_bounds() -> None:
    current = MigrationSettings()
    assert current.allow_private_networks is True and current.allow_loopback is False
    assert current.default_automation_policy == "suppress"
    with pytest.raises(ValidationError):
        MigrationSettings(batch_size=5000)
    with pytest.raises(ValidationError):
        MigrationSettings(default_automation_policy="allow_all")  # type: ignore[arg-type]


def test_history_client_event_ids_are_stable_and_scoped() -> None:
    source = uuid.uuid4()
    first = history.client_event_id(source, "scrobble-1")
    assert first == history.client_event_id(source, "scrobble-1")
    assert first.startswith("mig:") and len(first) <= 64
    assert first != history.client_event_id(uuid.uuid4(), "scrobble-1")


def test_unavailable_parts_raise_not_supported_with_501() -> None:
    from sonara.services.migrate.base import unavailable

    with pytest.raises(NotSupported) as caught:
        unavailable("Discovering source accounts")
    assert caught.value.status_code == 501 and caught.value.code == "not_supported"
    assert caught.value.details == {"feature": "Discovering source accounts"}
    assert caught.value.message == "Discovering source accounts isn't available on this server."


# --- events -------------------------------------------------------------------------------------------------------


def test_hook_events_are_registered_everywhere() -> None:
    from sonara.services.flow.nodes.triggers import EVENTS as TRIGGERS
    from sonara.services.modules.manifest import HOOK_EVENTS

    for name in events.HOOK:
        assert HOOK_EVENTS[name] == ("user", "library:read")
        assert name in TRIGGERS


@pytest.mark.parametrize(
    "payload",
    [
        {"path": "x"},
        {"base_url": "https://example.org"},
        {"api_key": "k"},
        {"source_password": "p"},
        {"detail": "https://user:pw@example.org/"},
        {"where": "/srv/music/a.flac"},
        {"where": "C:\\Music\\a.flac"},
        {"nested": {"token": "t"}},
    ],
)
def test_event_payloads_refuse_secrets_and_paths(payload: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="migration event payloads"):
        events.clean(payload)


def test_event_payloads_keep_ids_and_counts() -> None:
    job = uuid.uuid4()
    data = events.clean(
        {"migration_job_id": job, "track_ids": [str(uuid.uuid4()) for _ in range(150)], "n": 3}
    )
    assert data["migration_job_id"] == str(job) and data["count"] == 150 and len(data["track_ids"]) == 100


def test_logs_redact_music_server_credentials() -> None:
    from sonara.core.logging import redact, redact_text

    line = redact_text("GET https://music.example/rest/ping?u=me&t=abc123&s=salt9&apiKey=KEY1 X-Plex-Token: PLEX9 "
                       "/library?X-Plex-Token=PLEX8 X-Emby-Token: EMBY7")  # fmt: skip
    for secret in ("abc123", "salt9", "KEY1", "PLEX9", "PLEX8", "EMBY7"):
        assert secret not in line
    assert "u=me" in line
    assert redact({"t": "x", "s": "y", "p": "z", "name": "n"}) == {"t": "[REDACTED]", "s": "[REDACTED]",
                                                                   "p": "[REDACTED]", "name": "n"}  # fmt: skip


def test_safe_message_drops_urls_paths_and_secrets() -> None:
    text = ("GET https://music.example.org:4533/rest/ping?u=me&t=abc&s=salt failed reading /srv/music/a/b.flac and "
            "C:\\Users\\me\\x.json and \\\\nas\\share\\y token=supersecret")  # fmt: skip
    cleaned = safe_message(text)
    assert "https://music.example.org:4533" in cleaned
    assert "salt" not in cleaned and "/rest/ping" not in cleaned
    assert "/srv/music" not in cleaned and "C:\\Users" not in cleaned and "\\\\nas" not in cleaned
    assert "supersecret" not in cleaned
    assert len(safe_message("x" * 2000)) <= 500


# --- network policy -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("address", ["127.0.0.1", "::1", "169.254.169.254", "10.0.0.5", "192.168.1.2", "0.0.0.0",  # noqa: S104
                                     "::ffff:127.0.0.1", "224.0.0.1"])  # fmt: skip
def test_public_policy_refuses_local_and_private(address: str) -> None:
    with pytest.raises(SourceUnreachable):
        check_address(ipaddress.ip_address(address), PUBLIC_ONLY)


def test_server_policy_allows_private_networks_but_not_metadata_or_loopback() -> None:
    lan = NetworkPolicy(allow_private=True)
    check_address(ipaddress.ip_address("192.168.1.2"), lan)
    check_address(ipaddress.ip_address("93.184.216.34"), PUBLIC_ONLY)
    with pytest.raises(SourceUnreachable):
        check_address(ipaddress.ip_address("169.254.169.254"), lan)
    with pytest.raises(SourceUnreachable):
        check_address(ipaddress.ip_address("127.0.0.1"), lan)
    check_address(ipaddress.ip_address("127.0.0.1"), NetworkPolicy(allow_private=True, allow_loopback=True))


def test_base_urls_never_carry_credentials() -> None:
    assert validate_base_url("https://Music.Example.org/sub/", PUBLIC_ONLY) == "https://music.example.org/sub"
    for bad in ("https://me:pw@music.example.org", "ftp://music.example.org", "https://music.example.org/?t=1",
                "http://127.0.0.1:4533"):  # fmt: skip
        with pytest.raises(SourceUnreachable):
            validate_base_url(bad, PUBLIC_ONLY)


# --- archives -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["../evil.json", "/etc/passwd", "C:/x.json", "a/../../b", "", "a\x00b"])
def test_unsafe_member_names_are_refused(name: str) -> None:
    with pytest.raises(UnreadableFile):
        safe_name(name)


def _zip(path: Path, members: dict[str, bytes], *, link: str | None = None) -> Path:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for name, data in members.items():
            z.writestr(name, data)
        if link is not None:
            info = zipfile.ZipInfo(link)
            info.external_attr = 0o120777 << 16
            z.writestr(info, "/etc/passwd")
    return path


def test_zip_archives_open_and_stream(tmp_path: Path) -> None:
    path = _zip(tmp_path / "ok.zip", {"Takeout/a.json": b"[1,2]", "Takeout/dir/b.csv": b"x\n1\n"})
    with open_archive(path) as archive:
        assert sorted(m.name for m in archive.members()) == ["Takeout/a.json", "Takeout/dir/b.csv"]
        with archive.open("Takeout/a.json") as f:
            assert list(iter_json_array(f)) == [1, 2]


def test_zip_links_and_traversal_are_refused(tmp_path: Path) -> None:
    with (
        pytest.raises(UnreadableFile) as caught,
        open_archive(_zip(tmp_path / "l.zip", {"a": b"1"}, link="x")),
    ):
        pass
    assert caught.value.details["reason"] == "link"
    with pytest.raises(UnreadableFile), open_archive(_zip(tmp_path / "t.zip", {"../a": b"1"})):
        pass


def test_zip_bombs_are_refused(tmp_path: Path) -> None:
    path = _zip(tmp_path / "bomb.zip", {"zeros.bin": b"\0" * (5 * 1024 * 1024)})
    with pytest.raises(UnreadableFile) as caught, open_archive(path, limits=Limits(max_ratio=50)):
        pass
    assert caught.value.details["reason"] == "ratio"
    with (
        pytest.raises(UnreadableFile),
        open_archive(path, limits=Limits(max_total_bytes=1024, max_ratio=10**6)),
    ):
        pass


def test_tar_links_are_refused(tmp_path: Path) -> None:
    path = tmp_path / "x.tar"
    with tarfile.open(path, "w") as t:
        info = tarfile.TarInfo("link")
        info.type = tarfile.SYMTYPE
        info.linkname = "/etc/passwd"
        t.addfile(info)
    with pytest.raises(UnreadableFile), open_archive(path, "tar"):
        pass


# --- parsing ------------------------------------------------------------------------------------------------------


def test_json_streams() -> None:
    assert list(iter_json_array(io.BytesIO(b'{"tracks": [{"a": 1}, {"a": 2.5}]}'), "tracks.item")) == [
        {"a": 1},
        {"a": 2.5},
    ]
    assert list(iter_jsonl(io.BytesIO(b'{"a": 1}\n\n{"a": 2}\n'))) == [{"a": 1}, {"a": 2}]
    with pytest.raises(UnreadableFile):
        list(iter_json_array(io.BytesIO(b"[1, 2")))
    with pytest.raises(UnreadableFile):
        load_small_json(io.BytesIO(b"[" + b"1," * 100 + b"1]"), max_bytes=50)


def test_csv_header_aliases() -> None:
    data = (
        "Track Name,Artist Name(s),Album Name,Track URI,Something else\nSong,Band,Record,spotify:track:1,x\n"
    )
    reader = CsvReader(io.BytesIO(data.encode("utf-8")))
    rows = list(reader)
    assert reader.columns["title"] == "Track Name" and reader.columns["spotify_uri"] == "Track URI"
    assert reader.unrecognized == ["Something else"]
    assert rows[0]["title"] == "Song" and rows[0]["artist"] == "Band"
    tsv = CsvReader(io.BytesIO(b"title\tartist\nA\tB\n"))
    assert tsv.delimiter == "\t" and next(iter(tsv))["artist"] == "B"


def test_xml_entities_are_refused() -> None:
    bomb = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;">]><plist>&b;</plist>'
    with pytest.raises(UnreadableFile) as caught:
        check_xml(io.BytesIO(bomb))
    assert caught.value.details["reason"] == "entities"
    external = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]><x>&e;</x>'
    with pytest.raises(UnreadableFile):
        check_xml(io.BytesIO(external))
    check_xml(io.BytesIO(b"<plist><dict><key>a</key></dict></plist>"))


@pytest.mark.parametrize(
    ("head", "name", "kind"),
    [
        (b"PK\x03\x04rest", "export.zip", "zip"),
        (b"#EXTM3U\n#EXTINF:1,a\n/a.mp3\n", "list.m3u8", "m3u"),
        (b'[{"ts": "2020"}]', "StreamingHistory.json", "json"),
        (b"a,b,c\n1,2,3\n", "x.csv", "csv"),
        (b'<?xml version="1.0"?><plist version="1.0">', "Library.xml", "plist"),
    ],
)
def test_upload_sniffing(head: bytes, name: str, kind: str) -> None:
    assert sniff(head, name) == kind


# --- the migration context ----------------------------------------------------------------------------------------


def test_policies_never_widen_on_their_own() -> None:
    wid = uuid.uuid4()
    assert mctx.policy_of(None) == ("suppress", ())
    assert mctx.policy_of({"mode": "allow_all"}) == ("suppress", ())  # not approved explicitly
    assert mctx.policy_of({"mode": "allow_all", "approved": True}) == ("allow_all", ())
    assert mctx.policy_of({"mode": "allow_selected"}) == ("suppress", ())  # nothing selected
    assert mctx.policy_of({"mode": "allow_selected", "workflow_ids": [str(wid), "nope"]}) == (
        "allow_selected",
        (wid,),
    )
    assert mctx.policy_of({"mode": "anything"}) == ("suppress", ())


def test_context_round_trips_through_its_document() -> None:
    from types import SimpleNamespace

    job = SimpleNamespace(id=uuid.uuid4(), source_id=uuid.uuid4(), owner_id=uuid.uuid4(),
                          automation_policy={"mode": "defer"}, context={})  # fmt: skip
    doc = mctx.document(job)  # type: ignore[arg-type]
    ctx = mctx.from_document(doc)
    assert ctx is not None and ctx.job_id == job.id and ctx.policy == "defer" and ctx.bulk is True
    with mctx.inside(ctx):
        assert mctx.active() is ctx
        with mctx.historical() as inner:
            assert inner is not None and inner.historical and not inner.reaches_outward()
        assert mctx.active() is ctx
    assert mctx.active() is None


# --- module manifest ----------------------------------------------------------------------------------------------


def _manifest(**extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {"id": "io.example.navi", "name": "Navi", "version": "1.0.0", "sonara_api_version": "1",
                            "runtime": "container", "entrypoint": "http://navi:8080", "permissions": ["migration:adapter"],
                            "capabilities": ["migration_integration"],
                            "migration_adapters": [{"key": "navi", "name": "Navi server", "scope": "server",
                                                    "categories": {"playlists": {"support": "full"},
                                                                   "history": {"support": "partial",
                                                                               "reason": "Only the last year."}}}]}  # fmt: skip
    base.update(extra)
    return base


def test_manifest_migration_adapters() -> None:
    from sonara.services.modules.manifest import Manifest

    manifest = Manifest.model_validate(_manifest())
    assert manifest.migration_adapters[0].key == "navi"
    for broken in (
        _manifest(permissions=[]),
        _manifest(capabilities=[]),
        _manifest(
            migration_adapters=[
                {"key": "navi", "name": "N", "categories": {"history": {"support": "partial"}}}
            ]
        ),
        _manifest(migration_adapters=[], permissions=["migration:adapter"], capabilities=[]),
        _manifest(
            migration_adapters=[{"key": "navi", "name": "N", "categories": {"settings": {"support": "full"}}}]
        ),
    ):
        with pytest.raises(ValidationError):
            Manifest.model_validate(broken)


def test_protocol_describes_migration_adapters() -> None:
    from sonara.services.modules.protocol import describe

    block = describe()["migration_adapters"]
    assert block["needs"] == "migration:adapter" and block["operation_names"] == ["test", "capabilities", "users",
                                                                                  "records"]  # fmt: skip
    assert set(block["record_types"]) == set(records.RECORD_TYPES)
    assert set(block["category_records"]) == set(categories.CATEGORIES) - set(categories.BUNDLE_ONLY)
    assert set(block["category_records"].values()) <= set(records.RECORD_TYPES)
    assert block["bundle_only_categories"] == list(categories.BUNDLE_ONLY)


# --- registries touched once --------------------------------------------------------------------------------------


def test_registries() -> None:
    from sonara.services import demo, templates, workspace
    from sonara.services.events import CHANNEL_SCOPES, TYPES
    from sonara.services.flow.nodes.base import ENTITY_FIELDS
    from sonara.services.flow.portable import STORED_FIELDS
    from sonara.services.notifications import CATEGORIES
    from sonara.services.permissions import PERMISSIONS
    from sonara.worker import tasks_migrate  # noqa: F401 - registers the tasks
    from sonara.worker.app import QUEUES, celery_app

    assert {"migration.use", "migration.manage"} <= set(PERMISSIONS)
    assert "migration" in demo.RESTRICTED
    assert CATEGORIES["migration"].permission == "migration.use"
    assert CHANNEL_SCOPES["migration"] == "session"
    assert set(events.REALTIME) <= set(TYPES)
    assert {"migration_source", "migration_job"} <= ENTITY_FIELDS & STORED_FIELDS
    assert "migration_plan" in templates.KINDS and templates.PERMISSIONS["migration_plan"] == "migration.use"
    assert "migration" in {d.id for d in workspace.DESTINATIONS}
    assert "migrate" in QUEUES
    assert celery_app.conf.task_routes["migrate.*"] == {"queue": "migrate"}
    assert {"migrate.job", "migrate.cleanup"} <= set(celery_app.tasks)
    assert "sonara.worker.tasks_migrate" in celery_app.conf.include


def test_errors_have_their_codes() -> None:
    from sonara.services.migrate.base import PreviewStale

    for error, status, code in ((PreviewStale("x"), 409, "preview_stale"), (SourceUnreachable("x"), 502, None),
                                (UnreadableFile("x"), 422, None)):  # fmt: skip
        assert isinstance(error, SonaraError) and error.status_code == status
        if code:
            assert error.code == code
