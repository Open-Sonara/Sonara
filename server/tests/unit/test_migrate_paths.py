"""Sonara Migration (Phase 38, builder MA) path mapping without a database: every path style a source writes (POSIX,
Windows drives, UNC shares, file URLs, S3 keys, playlist-relative paths), NFC and NFD spellings, case-insensitive
sources, the longest prefix first, refusals for anything that would leave its library, folder placement, mapping
suggestions' display and a bulk lookup of 100,000 paths within a time budget."""

from __future__ import annotations

import time
import unicodedata
import uuid
from pathlib import Path

import pytest

from sonara.models import MigrationPathMapping
from sonara.services.migrate import paths
from sonara.services.migrate.paths import Mapper, Parsed, Refused, RootIndex, RootInfo, Rule

ROOT = uuid.uuid4()
REMOTE = uuid.uuid4()


def _rule(prefix: str, style: str, *, root: uuid.UUID = ROOT, dest: str = "", case_insensitive: bool = False,
          unicode_form: str = "none", position: int = 0) -> Rule:  # fmt: skip
    row = MigrationPathMapping(id=uuid.uuid4(), source_id=uuid.uuid4(), position=position, source_prefix=prefix,
                               style=style, case_insensitive=case_insensitive, unicode_form=unicode_form,
                               library_root_id=root, dest_prefix=dest)  # fmt: skip
    rule = Rule.of(row)
    assert rule is not None
    return rule


def _mapper(rules: list[Rule], files: list[str] | None = None, remote: list[str] | None = None) -> Mapper:
    indexes = {ROOT: RootIndex((uuid.uuid4(), f) for f in files or []),
               REMOTE: RootIndex((uuid.uuid4(), f) for f in remote or [])}  # fmt: skip
    roots = {ROOT: RootInfo(ROOT, str(Path("/srv/music").resolve()), False, "Music"),
             REMOTE: RootInfo(REMOTE, f"storage://{uuid.uuid4()}", True, "Bucket")}  # fmt: skip
    return Mapper(rules, roots, lambda root_id: indexes[root_id])


@pytest.mark.parametrize(
    ("raw", "style", "anchor", "parts"),
    [
        ("/music/A/b.flac", "posix", "/", ("music", "A", "b.flac")),
        ("/music/./A//b.flac", "posix", "/", ("music", "A", "b.flac")),
        ("/music/X/../A/b.flac", "posix", "/", ("music", "A", "b.flac")),
        (
            "/music/back\\slash.mp3",
            "posix",
            "/",
            ("music", "back\\slash.mp3"),
        ),  # a backslash is a name in POSIX
        ("C:\\Music\\A\\b.mp3", "windows", "c:", ("Music", "A", "b.mp3")),
        ("c:/Music/A/b.mp3", "windows", "c:", ("Music", "A", "b.mp3")),
        ("\\\\NAS\\Share\\A\\b.mp3", "unc", "unc:nas", ("Share", "A", "b.mp3")),
        ("//nas/Share/A/b.mp3", "unc", "unc:nas", ("Share", "A", "b.mp3")),
        ("file:///Users/me/Music/A%20B/c%C3%A9.m4a", "posix", "/", ("Users", "me", "Music", "A B", "cé.m4a")),
        ("file://localhost/C:/Users/Me/Music/x.mp3", "windows", "c:", ("Users", "Me", "Music", "x.mp3")),
        ("file:///D:/Media/x.mp3", "windows", "d:", ("Media", "x.mp3")),
        ("file://nas/share/x.mp3", "unc", "unc:nas", ("share", "x.mp3")),
        ("s3://bucket/a/b.mp3", "s3", "s3:bucket", ("a", "b.mp3")),
        ("a/b.mp3", "s3", "s3:", ("a", "b.mp3")),
        (
            "../Album/c.mp3",
            "posix",
            "",
            ("..", "Album", "c.mp3"),
        ),  # relative: resolved against the playlist later
        ("Album\\c.mp3", "windows", "", ("Album", "c.mp3")),
    ],
)
def test_every_style_parses(raw: str, style: str, anchor: str, parts: tuple[str, ...]) -> None:
    assert paths.parse(raw, style) == Parsed(anchor, parts)


@pytest.mark.parametrize(
    ("raw", "style"),
    [("/music/../../etc/passwd", "posix"), ("C:\\Music\\..\\..\\Windows", "windows"),
     ("\\\\nas\\share\\..\\..\\x", "unc"), ("file:///x%FF.mp3", "posix"), ("/music/a\x00b.mp3", "posix"),
     ("s3://bucket/../x", "s3"), ("/" + "a/" * 2100, "posix")],
)  # fmt: skip
def test_paths_that_climb_out_or_cannot_be_names_are_refused(raw: str, style: str) -> None:
    with pytest.raises(Refused):
        paths.parse(raw, style)


@pytest.mark.parametrize(
    ("raw", "style"),
    [("C:\\x", "windows"), ("\\\\nas\\s\\x", "unc"), ("s3://b/k", "s3"), ("/x", "posix"), ("file:///C:/x", "windows"),
     ("file://nas/s/x", "unc"), ("relative/x", "posix")],
)  # fmt: skip
def test_styles_are_guessed(raw: str, style: str) -> None:
    assert paths.guess_style(raw) == style


def test_the_longest_prefix_wins_then_the_first_position() -> None:
    mapper = _mapper([_rule("/music", "posix", dest="all", position=0),
                      _rule("/music/Jazz", "posix", dest="jazz", position=1),
                      _rule("/music", "posix", dest="second", position=2)],
                     files=["all/Rock/a.mp3", "jazz/b.mp3"])  # fmt: skip
    rock = mapper.resolve("/music/Rock/a.mp3")
    jazz = mapper.resolve("/music/Jazz/b.mp3")
    assert (
        rock.state == "mapped" and rock.mapped is not None and rock.mapped.relative_path == "all/Rock/a.mp3"
    )
    assert jazz.mapped is not None and jazz.mapped.relative_path == "jazz/b.mp3" and jazz.mapped.audio_file_id
    assert mapper.resolve("/elsewhere/x.mp3").state == "unmapped"


def test_windows_unc_and_file_url_paths_map_case_insensitively() -> None:
    rules = [_rule("D:\\Media\\Music", "windows", case_insensitive=True),
             _rule("\\\\NAS\\Share", "unc", case_insensitive=True, dest="nas")]  # fmt: skip
    mapper = _mapper(rules, files=["Artist/Album/01.flac", "nas/Other/02.flac"])
    for raw in ("D:\\Media\\Music\\Artist\\Album\\01.flac", "d:/media/music/ARTIST/album/01.FLAC",
                "file:///D:/Media/Music/Artist/Album/01.flac"):  # fmt: skip
        outcome = mapper.resolve(raw)
        assert outcome.state == "mapped" and outcome.mapped is not None, raw
        assert (
            outcome.mapped.relative_path == "Artist/Album/01.flac"
            and outcome.mapped.audio_file_id is not None
        )
    unc = mapper.resolve("\\\\nas\\SHARE\\other\\02.flac")
    assert unc.mapped is not None and unc.mapped.relative_path == "nas/Other/02.flac"
    assert mapper.resolve("file://nas/Share/Other/02.flac").mapped is not None


def test_case_matters_unless_the_mapping_says_otherwise() -> None:
    mapper = _mapper([_rule("/music", "posix")], files=["Artist/a.mp3"])
    outcome = mapper.resolve("/music/artist/a.mp3")
    assert outcome.state == "mapped" and outcome.mapped is not None and outcome.mapped.audio_file_id is None
    assert mapper.resolve("/MUSIC/Artist/a.mp3").state == "unmapped"


def test_nfd_and_nfc_spellings_are_one_name() -> None:
    nfc = unicodedata.normalize("NFC", "Beyoncé")
    nfd = unicodedata.normalize("NFD", "Beyoncé")
    assert nfc != nfd
    mapper = _mapper([_rule("/Volumes/Music", "posix", unicode_form="nfc")], files=[f"{nfc}/Halo.m4a"])
    outcome = mapper.resolve(f"/Volumes/Music/{nfd}/Halo.m4a")  # macOS writes NFD
    assert outcome.mapped is not None and outcome.mapped.audio_file_id is not None
    assert outcome.mapped.relative_path == f"{nfc}/Halo.m4a"
    strict = _mapper([_rule("/Volumes/Music", "posix")], files=[f"{nfc}/Halo.m4a"])
    assert strict.resolve(f"/Volumes/Music/{nfd}/Halo.m4a").mapped.audio_file_id is None  # type: ignore[union-attr]


def test_two_files_answering_one_case_folded_name_are_ambiguous() -> None:
    mapper = _mapper([_rule("/m", "posix", case_insensitive=True)], files=["A/x.mp3", "a/X.mp3"])
    assert mapper.resolve("/m/a/x.MP3").state == "ambiguous"
    assert mapper.resolve("/m/A/x.mp3").state == "mapped"  # the exact spelling still wins


def _on_disk(folder: Path, rule: Rule) -> Mapper:
    """A mapper over a real folder whose catalogue is still empty (the files are on disk, not scanned yet)."""
    roots = {ROOT: RootInfo(ROOT, str(folder), False, "Music")}
    return Mapper([rule], roots, lambda _root_id: RootIndex([]))


def test_an_uncatalogued_file_is_looked_for_as_its_folders_spell_it(tmp_path: Path) -> None:
    # a case-sensitive filesystem keeps "Artist B" apart from the source's "ARTIST B": the scan has to look in the
    # folder that's really there, so the spelling comes from the folders' entries (on any filesystem)
    nfc = unicodedata.normalize("NFC", "Beyoncé")
    (tmp_path / "Artist B").mkdir()
    (tmp_path / "Artist B" / "Single.mp3").write_bytes(b"x")
    (tmp_path / nfc).mkdir()
    (tmp_path / nfc / "Halo.m4a").write_bytes(b"x")
    mapper = _on_disk(
        tmp_path, _rule("D:\\Media\\Music", "windows", case_insensitive=True, unicode_form="nfc")
    )
    outcome = mapper.resolve("d:\\media\\music\\ARTIST B\\single.mp3")
    assert outcome.state == "mapped" and outcome.mapped is not None and outcome.mapped.audio_file_id is None
    assert outcome.mapped.relative_path == "Artist B/Single.mp3"
    assert outcome.mapped.absolute == Path(tmp_path, "Artist B", "Single.mp3")
    nfd = unicodedata.normalize("NFD", "BEYONCÉ")
    assert mapper.resolve(f"D:\\Media\\Music\\{nfd}\\halo.M4A").mapped.relative_path == f"{nfc}/Halo.m4a"  # type: ignore[union-attr]
    # what isn't there keeps the source's spelling (the scan reports it missing)
    gone = mapper.resolve("D:\\Media\\Music\\Nobody\\x.mp3")
    assert gone.mapped is not None and gone.mapped.relative_path == "Nobody/x.mp3"
    # a mapping that compares names exactly never reads the folders
    exact = _on_disk(tmp_path, _rule("/music", "posix"))
    assert exact.resolve("/music/artist b/single.mp3").mapped.relative_path == "artist b/single.mp3"  # type: ignore[union-attr]


def test_two_folders_answering_one_case_folded_name_are_ambiguous_on_disk(tmp_path: Path) -> None:
    (tmp_path / "Artist").mkdir()
    (tmp_path / "artist").mkdir(exist_ok=True)
    if len(list(tmp_path.iterdir())) < 2:
        pytest.skip("this filesystem doesn't tell names apart by case")
    for folder in ("Artist", "artist"):
        (tmp_path / folder / "a.mp3").write_bytes(b"x")
    mapper = _on_disk(tmp_path, _rule("/m", "posix", case_insensitive=True))
    assert mapper.resolve("/m/ARTIST/a.mp3").state == "ambiguous"
    assert mapper.resolve("/m/Artist/a.mp3").mapped.relative_path == "Artist/a.mp3"  # type: ignore[union-attr]


def test_playlist_relative_paths_resolve_against_the_playlist_folder() -> None:
    mapper = _mapper([_rule("/music", "posix")], files=["Album/c.mp3"])
    outcome = mapper.resolve("../Album/c.mp3", relative_to="/music/Playlists")
    assert outcome.mapped is not None and outcome.mapped.relative_path == "Album/c.mp3"
    assert mapper.resolve("../../../etc/passwd", relative_to="/music/Playlists").state == "refused"
    windows = _mapper([_rule("C:\\Music", "windows")], files=["Album/c.mp3"])
    assert windows.resolve("..\\Album\\c.mp3", relative_to="C:\\Music\\Lists").mapped is not None


def test_s3_keys_map_into_a_remote_library_with_or_without_a_bucket() -> None:
    mapper = _mapper([_rule("s3://media/music", "s3", root=REMOTE)], remote=["Artist/a.mp3"])
    outcome = mapper.resolve("s3://media/music/Artist/a.mp3")
    assert outcome.mapped is not None and outcome.mapped.absolute == Path("Artist/a.mp3")
    assert (
        mapper.resolve(
            "music/Artist/a.mp3",
        ).mapped
        is not None
    )  # a bare key, any bucket
    assert mapper.resolve("s3://other/music/Artist/a.mp3").state == "unmapped"


def test_nothing_maps_outside_its_library() -> None:
    mapper = _mapper([_rule("/music", "posix", dest="sub")])
    assert mapper.resolve("/music").state == "refused"  # the folder itself isn't a file
    assert mapper.resolve("/music/../etc/passwd").state == "unmapped"  # resolved first: not under the prefix
    assert mapper.resolve("/music/a/../../../x").state == "refused"
    named = mapper.resolve("/music/a:b.mp3")
    assert named.state == ("refused" if paths.os.name == "nt" else "mapped")  # a drive separator on Windows
    assert _rule("/music", "posix", dest="ok").dest_parts == ("ok",)
    row = MigrationPathMapping(id=uuid.uuid4(), source_id=uuid.uuid4(), position=0, source_prefix="/m",
                               style="posix", case_insensitive=False, unicode_form="none", library_root_id=ROOT,
                               dest_prefix="../escape")  # fmt: skip
    assert Rule.of(row) is None


def test_folders_place_into_a_library_and_a_folder_of_it() -> None:
    mapper = _mapper([_rule("D:\\Media\\Music", "windows", case_insensitive=True, dest="Shared")])
    assert mapper.resolve_folder("D:\\Media\\Music") == (ROOT, "Shared")
    assert mapper.resolve_folder("d:\\media\\music\\Jazz") == (ROOT, "Shared/Jazz")
    assert mapper.resolve_folder("E:\\Other") is None
    top = _mapper([_rule("/music", "posix")])
    assert top.resolve_folder("/music") == (ROOT, None)


def test_a_root_index_of_100k_files_maps_100k_paths_quickly() -> None:
    files = [f"Artist {n // 1000:03d}/Album {n // 10 % 100:02d}/{n:06d} Track.flac" for n in range(100_000)]
    started = time.perf_counter()
    mapper = _mapper([_rule("\\\\NAS\\Music", "unc", case_insensitive=True, unicode_form="nfc")], files=files)
    found = 0
    for n, relative in enumerate(files):
        raw = "\\\\nas\\music\\" + relative.replace("/", "\\")
        if n % 2:
            raw = raw.upper()
        outcome = mapper.resolve(raw)
        found += outcome.mapped is not None and outcome.mapped.audio_file_id is not None
    elapsed = time.perf_counter() - started
    assert found == 100_000
    assert elapsed < 20.0, f"100,000 lookups took {elapsed:.1f}s"


def test_suggestions_display_prefixes_in_their_style() -> None:
    assert paths._display(paths.parse("\\\\nas\\Share\\Music", "unc"), "unc") == "\\\\nas\\Share\\Music"
    assert paths._display(paths.parse("c:/Music", "windows"), "windows") == "C:\\Music"
    assert paths._display(paths.parse("s3://b/music", "s3"), "s3") == "s3://b/music"
    assert paths._display(paths.parse("/srv/music", "posix"), "posix") == "/srv/music"
