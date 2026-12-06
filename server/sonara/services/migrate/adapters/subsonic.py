"""Subsonic and OpenSubsonic servers: Navidrome, gonic, Airsonic, Airsonic-Advanced and other compatible servers
(``subsonic``; builder MS, decisions §13, research §1).

**Read-only.** Only the methods in :data:`READ_METHODS` are ever called (``ping``, ``getOpenSubsonicExtensions``,
``tokenInfo``, ``getUser``/``getUsers``, ``getMusicFolders``, ``search3``, ``getAlbumList2``/``getAlbum``,
``getPlaylists``/``getPlaylist``, ``getStarred2``): never ``scrobble``, ``star``, ``setRating``, ``createPlaylist`` or
anything that changes the server.

**Credentials.** An OpenSubsonic API key first (``apiKey``; sending ``u`` with it is an error, so it isn't sent); a
password otherwise, as a salted token (``t``/``s``) or, for accounts that can't use tokens (error 41, LDAP), the
encoded password (``p=enc:``). The password's user name is the credential's ``extra.username`` or the source's
``account_ref``. Passwords are removed after the job unless the administrator keeps them (``sources.create``). Each
account's stars, ratings, play counts and playlists are readable only with that account's own key or password
(research §1): they are kept in the same credential's ``extra`` as ``user:<user name>`` (the same kind as the main
credential). An administrator's credential also lists other accounts' playlists on servers that honour
``getPlaylists?username=`` (only playlists that account owns are kept).

**Data.** The library from ``search3`` with an empty query (every OpenSubsonic server supports it), or album by album
(``getAlbumList2`` + ``getAlbum``) on servers that don't; tracks carry OpenSubsonic MusicBrainz ids, ISRCs, genres and
the reported ``path`` (a hint: Navidrome makes paths up unless "Report Real Path" is on for the player, which the
capability probe detects). Playlists in order with duplicates (``getPlaylist``), dated stars (``getStarred2``) as
favorites, ``userRating`` 1-5 as ratings, ``playCount`` and OpenSubsonic ``played`` as play counts. **No listening
history**: the Subsonic API has none. Smart playlists (Navidrome ``.nsp``) arrive with the playlists as their current
tracks: the API neither marks them nor returns their rules. No change tokens: every run reads everything again and
the writers import only what's new (mappings).
"""

from __future__ import annotations

import hashlib
import re
import secrets
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, ClassVar

from sonara.core.timeutil import utcnow
from sonara.services.migrate import records as rec
from sonara.services.migrate.adapters.base import (
    AdapterContext,
    BaseAdapter,
    CapabilityReport,
    CategoryEstimate,
    ConnectionResult,
    Media,
    Page,
    Scope,
    Support,
    full,
    partial,
    unsupported,
)
from sonara.services.migrate.adapters.server_common import (
    PAGE_SIZE,
    allow,
    area,
    declared,
    failure,
    isrc,
    mbid,
    mbids,
    names,
    parse_time,
    positive,
    require_credential,
    require_http,
    run_marker,
    selected_libraries,
    stable_id,
    to_int,
    user_secret,
    version_tuple,
)
from sonara.services.migrate.base import SourceUnreachable

API_VERSION = "1.13.0"  # the protocol version Sonara speaks (the first with token authentication)
MIN_VERSION = (1, 13, 0)
CLIENT = (
    "Sonara"  # Navidrome lists Sonara as a "player" under this name (where "Report Real Path" is turned on)
)
ALBUM_PAGE = 50
SAMPLE = 20
READ_METHODS = frozenset({
    "ping", "getOpenSubsonicExtensions", "tokenInfo", "getUser", "getUsers", "getMusicFolders", "search3",
    "getAlbumList2", "getAlbum", "getPlaylists", "getPlaylist", "getStarred2",
})  # fmt: skip
NOT_SUBSONIC = (
    "This address doesn't answer like a Subsonic server (check the address and that it's the server's own)."
)
NAVIDROME_PATHS = (
    "Navidrome reports made-up file paths (Artist/Album/Track) unless “Report Real Path” is on for the player named "
    "Sonara (Navidrome's Players page) or Subsonic.DefaultReportRealPath is set: turn it on and test again, or match "
    "the files by their tags."
)
NO_USER_CREDENTIAL = (
    "Sonara has no credential for the {name} account: add that account's own API key (or password) to the source "
    "to read its {what}."
)
_ERRORS = {
    30: ("The server's Subsonic API is older than 1.13.0, which Sonara needs.", "unsupported_version"),
    40: ("The server refused the credentials: check the API key or the password and user name.", "unauthorized"),
    44: ("The server refused the API key: check it, or create a new one on the server.", "unauthorized"),
    42: ("The server doesn't accept this kind of credential: use an API key on OpenSubsonic servers, otherwise the "
         "account's password.", "unsupported_auth"),
    43: ("The server refused the combination of credentials Sonara sent.", "unsupported_auth"),
    50: ("The account isn't allowed to do that on the server.", "not_authorized"),
    70: ("The server has no such item (it may have been removed).", "not_found"),
}  # fmt: skip


@dataclass(slots=True)
class ServerInfo:
    """What a Subsonic server says about itself (``subsonic-response`` fields; research §1)."""

    version: str
    open_subsonic: bool = False
    product: str | None = None
    server_version: str | None = None
    extensions: frozenset[str] = field(default_factory=frozenset)

    @property
    def navidrome(self) -> bool:
        return (self.product or "").lower() == "navidrome"

    def label(self) -> str:
        api = f"Subsonic API {self.version}"
        if self.product:
            name = self.product[:1].upper() + self.product[1:]
            return (f"{name} {self.server_version or ''}".strip() + f" ({api}, OpenSubsonic)")[:100]
        return api + (" (OpenSubsonic)" if self.open_subsonic else "")


def _error(code: int | None, message: Any) -> SourceUnreachable:
    text, reason = _ERRORS.get(
        code or -1, (f"The server answered with Subsonic error {code}.", "subsonic_error")
    )
    if code == 0 and message:
        text = f"The server answered with an error ({rec.text(message, 200)})."
    return SourceUnreachable(text, details={"reason": reason, "code": code})


def _code(exc: SourceUnreachable) -> int | None:
    return to_int((exc.details or {}).get("code"))


class NoCredential(Exception):
    """No credential can read this account's data (the caller turns it into an item failure)."""


def _main_account(ctx: AdapterContext) -> str | None:
    """The account the main credential belongs to (``tokenInfo`` or the password's user name)."""
    if ctx.credential is not None and ctx.credential.extra.get("username"):
        return ctx.credential.extra["username"]
    return ctx.source.account_ref or None


def _auth(ctx: AdapterContext, user: str, plain: bool) -> list[tuple[str, str]]:
    cred = require_credential(ctx)
    own = user_secret(ctx, user)
    main = _main_account(ctx)
    if user and own is None and user != main:
        raise NoCredential(user)
    secret = own or cred.secret
    if cred.kind in ("api_key", "token"):
        return [("apiKey", secret)]
    username = user if own else main
    if not username:
        raise SourceUnreachable("A password needs the account's user name: add it as the source's account.",
                                details={"reason": "no_username"})  # fmt: skip
    if plain:
        return [("u", username), ("p", "enc:" + secret.encode("utf-8").hex())]
    salt = secrets.token_hex(6)
    token = hashlib.md5((secret + salt).encode("utf-8"), usedforsecurity=False).hexdigest()
    return [("u", username), ("t", token), ("s", salt)]


def call(ctx: AdapterContext, method: str, params: list[tuple[str, Any]] | None = None, *, user: str = "",
         auth: bool = True) -> dict[str, Any]:  # fmt: skip
    """One read-only Subsonic call (JSON); the ``subsonic-response`` object. Raises :class:`SourceUnreachable` with a
    safe message (``details.reason``, ``details.code`` for Subsonic errors) and :class:`NoCredential`."""
    allow(method, READ_METHODS)
    http = require_http(ctx)
    plain = False
    while True:
        query: list[tuple[str, Any]] = [("v", API_VERSION), ("c", CLIENT), ("f", "json")]
        if auth:
            query += _auth(ctx, user, plain)
        query += params or []
        try:
            data = http.get_json(f"rest/{method}.view", params=query)
        except SourceUnreachable as exc:
            if (exc.details or {}).get("reason") in ("malformed", "http_status"):
                raise SourceUnreachable(NOT_SUBSONIC, details={"reason": "wrong_product"}) from None
            raise
        body = data.get("subsonic-response") if isinstance(data, dict) else None
        if not isinstance(body, dict) or "status" not in body:
            raise SourceUnreachable(NOT_SUBSONIC, details={"reason": "wrong_product"})
        if body.get("status") == "ok":
            return body
        raw_error = body.get("error")
        error: dict[str, Any] = raw_error if isinstance(raw_error, dict) else {}
        code = to_int(error.get("code"))
        if (
            code == 41
            and auth
            and not plain
            and ctx.credential is not None
            and ctx.credential.kind == "password"
        ):
            plain = True  # token authentication isn't available for this account (LDAP): the encoded password
            continue
        raise _error(code, error.get("message"))


def server_info(ctx: AdapterContext) -> ServerInfo:
    """``ping`` (authenticated) and, on OpenSubsonic servers, ``getOpenSubsonicExtensions`` (unauthenticated)."""
    body = call(ctx, "ping")
    info = ServerInfo(version=str(body.get("version") or "")[:20], open_subsonic=body.get("openSubsonic") is True,
                      product=rec.text(body.get("type"), 40), server_version=rec.text(body.get("serverVersion"), 40))  # fmt: skip
    if info.open_subsonic:
        try:
            ext = call(ctx, "getOpenSubsonicExtensions", auth=False)
        except SourceUnreachable:
            ext = {}
        found = {str(e.get("name")) for e in ext.get("openSubsonicExtensions") or [] if isinstance(e, dict)}
        info.extensions = frozenset(found)
    return info


def _absolute(path: str) -> bool:
    return path.startswith(("/", "\\\\")) or re.match(r"^[A-Za-z]:[\\/]", path) is not None


def track(song: Any) -> rec.TrackRecord | None:
    """A song (``Child``) as a :class:`TrackRecord`; None for videos, podcasts and audiobooks."""
    if not isinstance(song, dict) or not song.get("id") or song.get("isVideo") is True:
        return None
    if str(song.get("type") or "music").lower() not in ("music", ""):
        return None
    artists = names(a.get("name") for a in song.get("artists") or [] if isinstance(a, dict)) or names(
        [song.get("artist")]
    )
    album_artists = names(a.get("name") for a in song.get("albumArtists") or [] if isinstance(a, dict))
    genres = names(g.get("name") for g in song.get("genres") or [] if isinstance(g, dict)) or names(
        [song.get("genre")]
    )
    duration = positive(song.get("duration"))
    explicit = str(song.get("explicitStatus") or "").lower()
    extra = {k: song[k] for k in ("suffix", "bitRate", "bitDepth", "samplingRate") if song.get(k) is not None}
    return rec.TrackRecord(
        source_id=rec.source_key(song["id"]), title=rec.text(song.get("title")), artists=artists,
        album=rec.text(song.get("album")),
        album_artist=rec.text(song.get("displayAlbumArtist"), rec.NAME_MAX) or (album_artists[0] if album_artists
                                                                               else None),
        track_number=positive(song.get("track")), disc_number=positive(song.get("discNumber")),
        duration_ms=duration * 1000 if duration else None, year=positive(song.get("year")),
        isrc=isrc(song.get("isrc")), musicbrainz_recording_id=mbid(song.get("musicBrainzId")),
        musicbrainz_artist_ids=mbids(a.get("musicBrainzId") for a in song.get("artists") or []
                                     if isinstance(a, dict)),
        path=rec.text(song.get("path"), rec.PATH_MAX), size_bytes=positive(song.get("size")), genres=genres,
        explicit=True if explicit == "explicit" else False if explicit == "clean" else None,
        added_at=parse_time(song.get("created")), extra=extra,
    )  # fmt: skip


class SubsonicAdapter(BaseAdapter):
    id: ClassVar[str] = "subsonic"
    name: ClassVar[str] = "Subsonic or OpenSubsonic server"
    scopes: ClassVar[tuple[Scope, ...]] = ("server",)
    auth_methods: ClassVar[tuple[str, ...]] = ("api_key", "password")
    supported_versions: ClassVar[str | None] = (
        "Subsonic API 1.13.0 to 1.16.1 and OpenSubsonic (Navidrome, gonic, Airsonic-Advanced and others)"
    )
    categories: ClassVar[dict[str, Support]] = {
        "users": partial("Each account's own data needs that account's credentials."),
        "library": full(),
        "media": partial("Files are adopted from the folders the server reads, through path mappings."),
        "playlists": full(),
        "smart_playlists": unsupported(
            "Smart playlists arrive with the playlists as their current tracks: the Subsonic API neither marks them "
            "nor returns their rules."
        ),
        "favorites": full(),
        "ratings": partial("Song ratings (1-5); album and artist ratings aren't imported."),
        "play_counts": partial("Play counts, and last played on OpenSubsonic servers."),
        "history": unsupported(
            "The Subsonic API has no listening history, only play counts and last played."
        ),
    }
    media: ClassVar[Media] = "paths"
    limitations: ClassVar[tuple[str, ...]] = (
        "No listening history: the Subsonic API keeps only play counts and when a song was last played.",
        "Each account's playlists, stars, ratings and play counts need that account's own API key or password.",
        "Navidrome reports made-up file paths unless “Report Real Path” is turned on for the Sonara player.",
        "No change detection: every run reads everything again and imports only what's new.",
    )
    requirements: ClassVar[tuple[str, ...]] = (
        "The server's address and an API key (OpenSubsonic servers such as Navidrome) or a user name and password.",
    )

    # --- connection -------------------------------------------------------------------------------------------

    def test(self, ctx: AdapterContext) -> ConnectionResult:
        info = server_info(ctx)
        if version_tuple(info.version) < MIN_VERSION:
            return ConnectionResult(ok=False, version=info.label(),
                                    detail=f"The server speaks Subsonic API {info.version or 'of an unknown version'}"
                                           "; Sonara needs 1.13.0 or later.")  # fmt: skip
        account = _main_account(ctx)
        if (
            ctx.credential is not None
            and ctx.credential.kind in ("api_key", "token")
            and ("apiKeyAuthentication" in info.extensions)
        ):
            try:
                username = call(ctx, "tokenInfo").get("tokenInfo", {}).get("username")
            except SourceUnreachable:
                username = None
            account = rec.text(username, 255) or account
        detail = f"Connected to {info.label()}."
        if (
            ctx.credential is not None
            and ctx.credential.kind == "password"
            and ("apiKeyAuthentication" in info.extensions)
        ):
            detail += " This server accepts API keys: prefer one to a password."
        return ConnectionResult(ok=True, detail=detail, version=info.label(), account_ref=account)

    def detect_version(self, ctx: AdapterContext) -> str | None:
        return server_info(ctx).label()

    def discover_libraries(self, ctx: AdapterContext) -> list[Any]:
        body = call(ctx, "getMusicFolders")
        folders = (body.get("musicFolders") or {}).get("musicFolder") or []
        return [rec.LibraryRecord(source_id=rec.source_key(f.get("id")), name=rec.text(f.get("name"), rec.NAME_MAX)
                                  or f"Folder {f.get('id')}", kind="music")
                for f in folders if isinstance(f, dict) and f.get("id") is not None]  # fmt: skip

    def _users(self, ctx: AdapterContext) -> tuple[list[rec.UserRecord], bool]:
        """The server's accounts and whether the main credential is an administrator's (``getUsers`` answers)."""
        try:
            body = call(ctx, "getUsers")
        except SourceUnreachable as exc:
            if _code(exc) not in (50, 0, 70):
                raise
        else:
            found = [
                self._user(u) for u in (body.get("users") or {}).get("user") or [] if isinstance(u, dict)
            ]
            return [u for u in found if u is not None], True
        main = _main_account(ctx)
        if not main:
            return [], False
        try:
            user = self._user(call(ctx, "getUser", [("username", main)]).get("user"))
        except SourceUnreachable:
            user = rec.UserRecord(source_user_id=main, name=main)
        return ([user] if user is not None else []), False

    @staticmethod
    def _user(raw: Any) -> rec.UserRecord | None:
        if not isinstance(raw, dict) or not raw.get("username"):
            return None
        name = rec.text(raw["username"], 255) or ""
        return rec.UserRecord(
            source_user_id=rec.source_key(name), name=name, is_admin=raw.get("adminRole") is True
        )

    def discover_users(self, ctx: AdapterContext) -> list[Any]:
        return self._users(ctx)[0]

    def user_access(self, ctx: AdapterContext, users: list[rec.UserRecord],
                    report: CapabilityReport) -> dict[str, dict[str, str]]:  # fmt: skip
        """Per account, what these credentials can read (``users.discover``)."""
        main = _main_account(ctx)
        admin = any(u.is_admin and u.source_user_id == main for u in users) or len(users) > 1
        out: dict[str, dict[str, str]] = {}
        for user in users:
            own = user_secret(ctx, user.source_user_id) is not None or user.source_user_id == main
            levels: dict[str, str] = {}
            for category in ("playlists", "favorites", "ratings", "play_counts"):
                level = report.get(category).level
                if not Support(level).runnable() or own:
                    levels[category] = level
                elif category == "playlists" and admin:
                    levels[category] = "partial"
                else:
                    levels[category] = "needs_permission"
            levels["history"] = report.get("history").level
            out[user.source_user_id] = levels
        return out

    # --- capabilities (the live probe) ---------------------------------------------------------------------

    def capabilities(self, ctx: AdapterContext) -> CapabilityReport:
        info = server_info(ctx)
        report = declared(self.id, info.label(), self.categories)
        if version_tuple(info.version) < MIN_VERSION:
            for category in list(report.categories):
                report.narrow(
                    category, Support("unsupported", "The server's Subsonic API is older than 1.13.0.")
                )
            return report
        if not info.open_subsonic:
            report.narrow("play_counts", partial(
                "Play counts only: plain Subsonic servers don't say when a song was last played."))  # fmt: skip
        sample, mode = self._sample(ctx)
        paths = [str(s.get("path")) for s in sample if isinstance(s, dict) and s.get("path")]
        if sample and not paths:
            report.narrow("media", Support("needs_setup", "The server doesn't report file paths, so its files can't "
                                                          "be found in your library folders."))  # fmt: skip
        elif paths and not any(_absolute(p) for p in paths):
            if info.navidrome:
                report.narrow("media", Support("needs_setup", NAVIDROME_PATHS))
            else:
                report.narrow("media", partial("The server reports paths relative to its music folder: map that "
                                               "folder to a library folder."))  # fmt: skip
        if mode == "albums":
            report.notes.append(
                "This server can't list every song at once: Sonara reads it album by album (slower)."
            )
        users, admin = self._users(ctx)
        if not admin:
            report.narrow("users", partial("Only the connected account is visible: the server lists other accounts "
                                           "to administrators only."))  # fmt: skip
        libraries = len(self.discover_libraries(ctx))
        report.areas = {
            "libraries": area("full", None) if libraries else area("unknown", "The server lists no music folders."),
            "users": area("partial", f"{len(users)} account(s) visible; each account's own data needs its own API "
                                     "key or password."),
            "media_files": report.get("media"),
            "playlists": area("full" if report.get("playlists").level == "full" else "partial",
                              "In order with duplicates; smart playlists as their current tracks; no folders."),
            "favorites": area("full", None),
            "ratings": area("partial", "Song ratings 1-5 only."),
            "history": area("unsupported", "The Subsonic API has no listening history: play counts and last played "
                                           "come as play counts, never as invented plays."),
            "collections": area("unsupported", "Subsonic servers have no collections."),
            "monitoring": area("unsupported", "Subsonic servers don't monitor artists or releases."),
            "incremental": area("partial", "No change detection: each run reads everything again and imports only "
                                           "what's new or changed."),
            "export_limits": area("full", None),
            "required_permissions": area("partial", "An administrator's credential lists the accounts; each "
                                                    "account's stars, ratings and play counts need its own."),
        }  # fmt: skip
        return report

    # --- the library walk ------------------------------------------------------------------------------------

    def _folders(self, ctx: AdapterContext) -> list[str | None]:
        chosen = selected_libraries(ctx.source)
        return list(chosen) if chosen else [None]

    def _search(
        self, ctx: AdapterContext, user: str, offset: int, size: int, folder: str | None
    ) -> list[Any]:
        params: list[tuple[str, Any]] = [("query", ""), ("songCount", size), ("songOffset", offset),
                                         ("artistCount", 0), ("albumCount", 0)]  # fmt: skip
        if folder:
            params.append(("musicFolderId", folder))
        songs = (call(ctx, "search3", params, user=user).get("searchResult3") or {}).get("song") or []
        return [s for s in songs if isinstance(s, dict)]

    def _albums(
        self, ctx: AdapterContext, user: str, offset: int, folder: str | None
    ) -> tuple[list[Any], int]:
        params: list[tuple[str, Any]] = [
            ("type", "alphabeticalByName"),
            ("size", ALBUM_PAGE),
            ("offset", offset),
        ]
        if folder:
            params.append(("musicFolderId", folder))
        albums = (call(ctx, "getAlbumList2", params, user=user).get("albumList2") or {}).get("album") or []
        songs: list[Any] = []
        for album in albums:
            if not isinstance(album, dict) or album.get("id") is None:
                continue
            try:
                body = call(ctx, "getAlbum", [("id", album["id"])], user=user)
            except SourceUnreachable as exc:
                if _code(exc) == 70:
                    continue  # removed since it was listed
                raise
            songs += [s for s in (body.get("album") or {}).get("song") or [] if isinstance(s, dict)]
        return songs, len(albums)

    def _mode(self, ctx: AdapterContext, user: str, folder: str | None) -> str:
        """``search3`` (an empty query lists every song) or ``albums`` for servers that don't support that."""
        if server_info(ctx).open_subsonic or self._search(ctx, user, 0, 1, folder):
            return "search3"
        albums = (call(ctx, "getAlbumList2", [("type", "alphabeticalByName"), ("size", 1)], user=user)
                  .get("albumList2") or {}).get("album") or []  # fmt: skip
        return "albums" if albums else "search3"

    def _sample(self, ctx: AdapterContext) -> tuple[list[Any], str]:
        folder = self._folders(ctx)[0]
        mode = self._mode(ctx, "", folder)
        if mode == "search3":
            return self._search(ctx, "", 0, SAMPLE, folder), mode
        return self._albums(ctx, "", 0, folder)[0][:SAMPLE], mode

    def _walk(self, ctx: AdapterContext, user: str, cursor: dict[str, Any] | None
              ) -> Iterator[tuple[list[Any], dict[str, Any] | None]]:  # fmt: skip
        """Every song, page by page: ``(songs, next cursor)``. The cursor names the page to read."""
        folders = self._folders(ctx)
        state = dict(cursor or {})
        index = int(state.get("folder", 0))
        offset = int(state.get("offset", 0))
        started = state.get("started") or run_marker()
        mode = state.get("mode")
        while index < len(folders):
            folder = folders[index]
            mode = mode or self._mode(ctx, user, folder)
            if mode == "search3":
                songs = self._search(ctx, user, offset, PAGE_SIZE, folder)
                more, offset_next = len(songs) >= PAGE_SIZE, offset + PAGE_SIZE
            else:
                songs, listed = self._albums(ctx, user, offset, folder)
                more, offset_next = listed >= ALBUM_PAGE, offset + ALBUM_PAGE
            if more:
                following: dict[str, Any] | None = {"mode": mode, "folder": index, "offset": offset_next,
                                                     "started": started}  # fmt: skip
            elif index + 1 < len(folders):
                following = {"folder": index + 1, "offset": 0, "started": started}
            else:
                following = None
            yield songs, following
            if following is None:
                return
            index, offset = int(following["folder"]), int(following["offset"])
            mode = following.get("mode")

    def _track_pages(self, ctx: AdapterContext, user: str, cursor: dict[str, Any] | None,
                     convert: Callable[[rec.TrackRecord, dict[str, Any], datetime], Any]) -> Iterator[Page]:  # fmt: skip
        state = dict(cursor or {})
        state.setdefault("started", run_marker())
        started = parse_time(state["started"]) or utcnow()
        for songs, following in self._walk(ctx, user, state):
            out: list[Any] = []
            for song in songs:
                found = track(song)
                if found is None:
                    continue
                converted = convert(found, song, started)
                if converted is not None:
                    out.append(converted)
            yield Page(records=out, cursor=following)

    # --- records ---------------------------------------------------------------------------------------------

    def _can_read(self, ctx: AdapterContext, user: str) -> bool:
        return not user or user_secret(ctx, user) is not None or user == _main_account(ctx)

    def iter_records(self, ctx: AdapterContext, category: str, cursor: dict[str, Any] | None, *,
                     source_user_id: str = "") -> Iterator[Page]:  # fmt: skip
        user = source_user_id
        if category == "users":
            yield Page(records=self.discover_users(ctx))
            return
        if category in ("library", "media"):
            yield from self._track_pages(ctx, "", cursor, lambda t, _song, _at: t)
            return
        what = {
            "ratings": "ratings",
            "play_counts": "play counts",
            "favorites": "stars",
            "playlists": "playlists",
        }
        if category not in what:
            yield from super().iter_records(ctx, category, cursor, source_user_id=source_user_id)
            return
        if category == "playlists":
            yield from self._playlist_pages(ctx, user, cursor)
            return
        if not self._can_read(ctx, user):
            yield Page(records=[failure(NO_USER_CREDENTIAL.format(name=user, what=what[category]))])
            return
        if category == "favorites":
            yield Page(records=self._favorites(ctx, user))
        elif category == "ratings":
            yield from self._track_pages(ctx, user, cursor, lambda t, song, _at: self._rating(t, song, user))
        else:
            yield from self._track_pages(
                ctx, user, cursor, lambda t, song, at: self._aggregate(t, song, user, at)
            )

    @staticmethod
    def _rating(found: rec.TrackRecord, song: dict[str, Any], user: str) -> rec.RatingRecord | None:
        value = to_int(song.get("userRating"))
        if value is None or not 1 <= value <= 5:
            return None
        return rec.RatingRecord(source_id=stable_id("track", found.source_id), value=float(value), scale_max=5.0,
                                scale_min=0.0, kind="track", source_user_id=user, track=found)  # fmt: skip

    @staticmethod
    def _aggregate(found: rec.TrackRecord, song: dict[str, Any], user: str, as_of: datetime
                   ) -> rec.AggregateRecord | None:  # fmt: skip
        plays = to_int(song.get("playCount")) or 0
        last = parse_time(song.get("played"))
        if plays <= 0 and last is None:
            return None
        return rec.AggregateRecord(source_key=stable_id("track", found.source_id), track=found, as_of=as_of,
                                   source_user_id=user, play_count=max(plays, 0), last_played_at=last)  # fmt: skip

    def _favorites(self, ctx: AdapterContext, user: str) -> list[Any]:
        params: list[tuple[str, Any]] = []
        chosen = selected_libraries(ctx.source)
        if len(chosen) == 1:
            params.append(("musicFolderId", chosen[0]))
        starred = call(ctx, "getStarred2", params, user=user).get("starred2") or {}
        out: list[Any] = []
        for song in starred.get("song") or []:
            found = track(song)
            if found is not None:
                out.append(rec.FavoriteRecord(source_id=stable_id("track", found.source_id), kind="track",
                                              source_user_id=user, track=found,
                                              created_at=parse_time(song.get("starred"))))  # fmt: skip
        for album in starred.get("album") or []:
            if isinstance(album, dict) and album.get("id") is not None:
                out.append(rec.FavoriteRecord(source_id=stable_id("album", album["id"]), kind="album",
                                              source_user_id=user, name=rec.text(album.get("name") or album.get("title")),
                                              artist=rec.text(album.get("artist"), rec.NAME_MAX),
                                              musicbrainz_id=mbid(album.get("musicBrainzId")),
                                              created_at=parse_time(album.get("starred"))))  # fmt: skip
        for artist in starred.get("artist") or []:
            if isinstance(artist, dict) and artist.get("id") is not None:
                out.append(rec.FavoriteRecord(source_id=stable_id("artist", artist["id"]), kind="artist",
                                              source_user_id=user, name=rec.text(artist.get("name"), rec.NAME_MAX),
                                              musicbrainz_id=mbid(artist.get("musicBrainzId")),
                                              created_at=parse_time(artist.get("starred"))))  # fmt: skip
        return out

    def _owned_playlists(self, ctx: AdapterContext, user: str) -> list[dict[str, Any]]:
        """The account's own playlists (others' public playlists aren't theirs), sorted by id for stable paging.
        Without the account's own credential, an administrator's ``getPlaylists?username=`` (kept only when the
        server answered with that account's playlists)."""
        main = _main_account(ctx)
        if self._can_read(ctx, user):
            body = call(ctx, "getPlaylists", user=user)
            owner = user or main
        else:
            body = call(ctx, "getPlaylists", [("username", user)])
            owner = user
        listed = [p for p in (body.get("playlists") or {}).get("playlist") or []
                  if isinstance(p, dict) and p.get("id") is not None]  # fmt: skip
        if owner:
            listed = [p for p in listed if str(p.get("owner") or "") == owner]
        return sorted(listed, key=lambda p: str(p["id"]))

    def _playlist_pages(
        self, ctx: AdapterContext, user: str, cursor: dict[str, Any] | None
    ) -> Iterator[Page]:
        try:
            listed = self._owned_playlists(ctx, user)
        except NoCredential:
            yield Page(records=[failure(NO_USER_CREDENTIAL.format(name=user, what="playlists"))])
            return
        except SourceUnreachable as exc:
            if _code(exc) != 50:
                raise
            yield Page(records=[failure(NO_USER_CREDENTIAL.format(name=user, what="playlists"))])
            return
        index = int((cursor or {}).get("index", 0))
        while index < len(listed):
            item = listed[index]
            following = {"index": index + 1} if index + 1 < len(listed) else None
            yield Page(records=[self._playlist(ctx, user, item)], cursor=following, total=len(listed))
            index += 1

    def _playlist(self, ctx: AdapterContext, user: str, listed: dict[str, Any]) -> Any:
        try:
            body = call(
                ctx, "getPlaylist", [("id", listed["id"])], user=user if self._can_read(ctx, user) else ""
            )
        except SourceUnreachable as exc:
            if _code(exc) in (50, 70):
                return failure(f"Playlist {rec.text(listed.get('name'), 100) or listed['id']}: {exc.message}")
            raise
        playlist = body.get("playlist") or {}
        items: list[rec.PlaylistItem] = []
        for entry in playlist.get("entry") or []:
            found = track(entry)
            if found is not None:
                items.append(rec.PlaylistItem(track=found, position=len(items)))
        return rec.PlaylistRecord(
            source_id=rec.source_key(listed["id"]),
            name=rec.text(playlist.get("name") or listed.get("name"), rec.NAME_MAX) or f"Playlist {listed['id']}",
            source_user_id=user, description=rec.text(playlist.get("comment"), rec.DESCRIPTION_MAX), items=items,
            visibility="public" if playlist.get("public", listed.get("public")) is True else "private",
            created_at=parse_time(playlist.get("created") or listed.get("created")),
            updated_at=parse_time(playlist.get("changed") or listed.get("changed")),
            owner_name=rec.text(playlist.get("owner") or listed.get("owner"), rec.NAME_MAX),
        )  # fmt: skip

    # --- previews --------------------------------------------------------------------------------------------

    def estimate(self, ctx: AdapterContext, category: str, options: dict[str, Any]) -> CategoryEstimate:
        if category == "playlists":
            listed = self._owned_playlists(ctx, "")
            entries = sum(positive(p.get("songCount")) or 0 for p in listed)
            return CategoryEstimate(category=category, records=len(listed), details={"entries": entries})
        if category == "favorites":
            starred = self._favorites(ctx, "")
            kinds = {k: sum(1 for f in starred if f.kind == k) for k in ("track", "album", "artist")}
            warnings = []
            if kinds["album"] or kinds["artist"]:
                warnings.append(f"{kinds['album']} starred album(s) and {kinds['artist']} starred artist(s) are "
                                "listed with the favorites; Sonara keeps favorite recordings.")  # fmt: skip
            return CategoryEstimate(category=category, records=len(starred), details=kinds, warnings=warnings)
        return CategoryEstimate(category=category)


ADAPTERS = (SubsonicAdapter(),)
