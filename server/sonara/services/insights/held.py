"""What Sonara keeps about a person, table by table: what deleting their listening does with it, what "Delete all my analytics"
does, and where it is in ``GET /me/export`` (``services/privacy.py`` writes that file; :func:`stream` its part about the tables
that nobody else writes).

Every table with a person in it (a column ``user_id`` or ``owner_id``, or one that goes with the account) has a line in
:data:`TABLES`; ``tests/integration/test_insights_held.py`` names the one that is missing. A new table therefore says:

* ``history``: :data:`GOES`, when something in it was made from what they played (a follower in ``insights/privacy.py`` sees to it),
  or why it stays;
* ``export``: its place in the export (``"insights.cards"``, or a section ``services/privacy.py`` writes), or None with the reason
  in ``without``;
* ``analytics``: what "Delete all my analytics" does with it (``goes``, ``ticked``: only when asked for), None when it isn't
  Insights'.

**What is exported** are the rows with the names of their columns (``docs/DATABASE.md`` describes them), without the person's own id,
the server's housekeeping and everything that signs somebody in: binary columns, and those whose name says token, hash,
password or secret. Such names inside stored settings are dropped too. A row about a recording names it. Somebody whose library is
limited gets no row about a recording they can't see, and not the stored results that name music (:data:`NAMES_MUSIC`)."""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy import LargeBinary, Table, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from sonara.core.timeutil import utc_iso
from sonara.db.base import Base

__all__ = [
    "GOES",
    "LEFT_OUT",
    "NAMES_MUSIC",
    "SECTIONS",
    "TABLES",
    "Held",
    "columns",
    "readme",
    "rows",
    "stream",
]

GOES = "goes"  # with the plays it was made from

# why something has nothing to do with deleting history
THEIRS = "they made or chose it"
NOTHING = "it says nothing about what was played"
ENDED = "a queue of work, and what is in it begins again"


@dataclass(frozen=True)
class Held:
    """One table. ``person``: the column that says whose. ``through``: for a table without one, ``(its column, the table that
    has it, that table's column)``. ``only``: a column that must be true. ``leave``: columns the export leaves out."""

    table: str
    history: str
    export: str | None = None
    without: str = ""
    analytics: str | None = None
    person: str = "user_id"
    through: tuple[str, str, str] | None = None
    only: str | None = None
    leave: tuple[str, ...] = ()

    @property
    def own_section(self) -> bool:
        """Written by ``services/privacy.py`` or the area it belongs to, not from the rows."""
        return self.export is not None and "." not in self.export


AGAIN = "Worked out from the listening history in this file."
WORK = "Work that waits or runs; what comes of it is in this file."
OTHERS = "Belongs to who made it."


def _h(table: str, history: str, export: str | None = None, /, **more: Any) -> Held:
    return Held(table, history, export, **more)


TABLES: dict[str, Held] = {h.table: h for h in (
    # --- the account ---
    _h("user_preferences", THEIRS, "preferences"),
    _h("user_roles", NOTHING, "account"),
    _h("sessions", NOTHING, "access.sign_ins", leave=("csrf_token",)),
    _h("user_identities", NOTHING, "access.identities", leave=("subject",)),
    _h("user_two_factor", NOTHING, "access.two_factor", leave=("recovery_codes", "last_step")),
    _h("api_keys", THEIRS, "access.api_keys"),
    _h("subsonic_credentials", THEIRS, "access.app_passwords"),
    _h("provider_accounts", THEIRS, "access.connected_accounts"),
    _h("widget_tokens", THEIRS, "access.widgets", analytics=GOES),
    _h("webhooks", THEIRS, "access.notification_webhooks"),
    _h("webhook_subscriptions", THEIRS, "access.event_webhooks"),
    _h("invites", NOTHING, None, without="One-time codes to sign in or set a password."),
    _h("storage_protective_actions", NOTHING, "access.limits"),
    _h("public_profiles", THEIRS, "public_profile.settings"),
    _h("notifications", GOES, "notifications.received", leave=("group_key",)),
    _h("devices", NOTHING, "devices"),
    _h("private_sessions", GOES, "private_sessions"),
    # --- how Sonara looks and works for them ---
    _h("user_workspace_layouts", THEIRS, "workspace.layouts"),
    _h("user_panel_preferences", THEIRS, "workspace.panels"),
    _h("user_sidebar_items", THEIRS, "workspace.sidebar"),
    _h("user_pinned_collections", THEIRS, "workspace.pinned"),
    _h("user_version_preferences", THEIRS, "choices.versions"),
    _h("video_preferences", THEIRS, "choices.videos"),
    _h("user_discovery_preferences", THEIRS, "choices.discover"),
    _h("eq_presets", THEIRS, "equalizer"),
    _h("track_eq", THEIRS, "equalizer"),
    _h("visualizer_presets", THEIRS, "visualizer.presets"),
    _h("visualizer_marks", THEIRS, "visualizer.favorites_and_controls"),
    _h("visualizer_collections", THEIRS, "visualizer.collections"),
    _h("visualizer_rules", THEIRS, "visualizer.rules"),
    _h("visualizer_timelines", THEIRS, "visualizer.timelines"),
    _h("visualizer_images", THEIRS, "visualizer.pictures", leave=("sha256",)),
    _h("visualizer_device_settings", THEIRS, "visualizer.devices"),
    _h("visualizer_blend_theme_offs", THEIRS, "visualizer.blend_looks_off"),
    _h("visualizer_usage", NOTHING, "visualizer.usage"),
    # --- music ---
    _h("favorites", THEIRS, "favorites"),
    _h("user_ratings", THEIRS, "ratings"),
    _h("recommendation_hides", THEIRS, "hidden_from_recommendations"),
    _h("playlist_folders", THEIRS, "playlist_folders", person="owner_id"),
    _h("playlists", THEIRS, "playlists", person="owner_id"),
    _h("smart_playlists", THEIRS, "watch", person="generated_for_id"),
    _h("playlist_members", NOTHING, "shared_with_you.playlists"),
    _h("collections", THEIRS, "collections.collections", person="owner_id"),
    _h("collection_requirements", THEIRS, "collections.contents",
       through=("collection_id", "collections", "owner_id")),
    _h("collection_profiles", THEIRS, "collections.profiles", person="owner_id"),
    _h("collection_history", NOTHING, "collections.history"),
    _h("collection_milestones", NOTHING, "collections.milestones"),
    _h("collection_shares", NOTHING, "shared_with_you.collections"),
    _h("quality_profiles", THEIRS, "collections.quality_profiles", person="owner_id"),
    _h("lyrics_contributions", THEIRS, "lyrics.contributions"),
    _h("subsonic_bookmarks", THEIRS, "queue.bookmarks"),
    _h("playback_queues", NOTHING, "queue.state", leave=("changed_by",)),
    _h("playback_queue_entries", NOTHING, "queue.songs"),
    _h("discovery_feedback", THEIRS, "discover.feedback"),
    _h("discovery_wishlist", THEIRS, "discover.wishlist", leave=("source_candidates", "title_key")),
    _h("discovery_candidates", GOES, None, without="What Discover suggests now, worked out again every day."),
    _h("original_candidate_rejections", THEIRS, "discover.rejected_originals"),
    _h("recording_relationship_reviews", THEIRS, "discover.reviews"),
    _h("followed_artists", THEIRS, "watch"),
    _h("monitoring_targets", THEIRS, "watch"),
    _h("release_reminders", THEIRS, "watch"),
    _h("watch_calendar_feeds", THEIRS, "watch"),
    _h("watch_inbox_state", THEIRS, "watch"),
    _h("watch_notification_ledger", NOTHING, "watch"),
    _h("watch_video_discoveries", NOTHING, "watch"),
    _h("acquisition_log", NOTHING, "downloads", person="requester_id"),
    _h("transfer_usage_records", NOTHING, "transfers"),
    _h("flow_workflows", THEIRS, "automations.workflows", person="owner_id", leave=("limit_hit_hour", "limit_hit_streak")),
    _h("flow_workflow_shares", NOTHING, "shared_with_you.workflows"),
    _h("flow_events", ENDED, None, without=WORK),
    # --- bringing music and history here ---
    _h("import_batches", THEIRS, "imports.batches", person="owner_id"),
    _h("source_subscriptions", THEIRS, "imports.subscriptions", person="owner_id"),
    _h("compilation_imports", THEIRS, "imports.compilations"),
    _h("migration_sources", THEIRS, "imports.sources", person="owner_id"),
    _h("migration_plans", THEIRS, "imports.plans", person="owner_id"),
    _h("migration_jobs", NOTHING, "imports.runs", person="owner_id", leave=("context", "preview_fingerprint")),
    _h("migration_user_mappings", NOTHING, "imports.accounts"),
    _h("migration_review_items", THEIRS, "imports.reviews", person="owner_id"),
    _h("migration_uploads", THEIRS, "imports.uploads", person="owner_id", leave=("stored_path",)),
    _h("migration_exports", NOTHING, "imports.exports", person="owner_id", leave=("stored_path",)),
    _h("migration_deferred_events", ENDED, None, without=WORK),
    # --- listening ---
    _h("listening_events", GOES, "listening_history"),
    _h("imported_play_statistics", GOES, "imported_play_counts.counts", leave=("sealed_after",)),
    _h("user_track_statistics", GOES, "track_statistics"),
    _h("timemachine_months", GOES, "summarized_listening.months", only="sealed", leave=("sealed", "day_mask")),
    _h("timemachine_days", GOES, "summarized_listening.days", only="sealed", leave=("sealed",)),
    _h("listening_hours", GOES, "summarized_listening.hours", only="sealed", leave=("sealed",)),
    _h("listening_sessions", GOES, "summarized_listening.sessions", only="sealed", leave=("sealed",)),
    _h("timemachine_state", GOES, None, without=AGAIN),
    _h("timemachine_dirty", GOES, None, without=AGAIN),
    _h("preference_changes", GOES, "preference_changes"),
    _h("video_plays", GOES, "video_plays"),
    _h("scrobble_accounts", GOES, "scrobbling"),
    # --- Rewind and Time Machine ---
    _h("rewind_reports", GOES, "rewind.reports"),
    _h("rewind_quizzes", GOES, "rewind.quizzes", leave=("served_at",)),
    _h("rewind_achievements", "they were earned in quizzes", "rewind.achievements"),
    _h("timemachine_memories", THEIRS, "time_machine"),
    _h("timemachine_chapters", THEIRS, "time_machine"),
    _h("timemachine_eras", GOES, "time_machine"),
    _h("timemachine_refs", THEIRS, "time_machine"),
    _h("timemachine_images", THEIRS, "time_machine"),
    _h("timemachine_exclusions", THEIRS, "time_machine"),
    _h("timemachine_shares", GOES, "time_machine"),
    _h("timemachine_mixes", THEIRS, "time_machine"),
    _h("timemachine_mix_snapshots", "a list of songs they saved", "time_machine_mixes.saved"),
    _h("timemachine_substitutions", THEIRS, "time_machine"),
    _h("timemachine_forgotten", GOES, "time_machine"),
    _h("timemachine_comparisons", GOES, None, without=AGAIN),
    _h("timemachine_era_analyses", GOES, None, without=AGAIN),
    _h("timemachine_milestones", GOES, None, without=AGAIN),
    _h("timemachine_missing", GOES, None, without=AGAIN),
    _h("timemachine_runs", GOES, None, without=AGAIN),
    _h("timemachine_ledger", GOES, None, without="That a notification was sent, so it isn't sent twice."),
    _h("timemachine_jobs", ENDED, None, without=WORK),
    # --- Blends ---
    _h("blend_members", THEIRS, "blends"),
    _h("blend_consents", THEIRS, "blends"),
    _h("blend_taste_profiles", GOES, "blends"),
    _h("blend_invitations", NOTHING, "blends", person="invited_user_id"),
    _h("blend_artwork_designs", THEIRS, "blend_designs.designs"),
    _h("blend_jobs", ENDED, None, without=WORK),
    # --- Insights ---
    _h("recommendation_offers", GOES, "recommendations", analytics=GOES),
    _h("recommendation_offer_days", GOES, "recommendation_days", analytics=GOES),
    _h("insights_dashboards", THEIRS, "insights.dashboards", analytics="ticked"),
    _h("insights_reports", THEIRS, "insights.reports", analytics="ticked"),
    _h("insights_filters", THEIRS, "insights.filters", analytics="ticked"),
    _h("insights_card_designs", THEIRS, "insights.card_designs", analytics="ticked"),
    _h("insights_report_runs", GOES, "insights.finished_reports", analytics=GOES),
    _h("insights_report_recipients", "other people's reports; theirs decide what becomes of them", "shared_with_you.reports",
       analytics="stays: other people's reports that they get, or said they don't want"),
    _h("insights_cards", GOES, "insights.cards", analytics=GOES, leave=("job_key",)),
    _h("insights_exports", GOES, "insights.files", analytics=GOES),
    _h("insights_shares", GOES, "insights.shares", analytics=GOES, leave=("data",)),
    _h("insights_share_recipients", "other people's numbers", None, without=OTHERS, analytics=GOES),
    _h("insights_links", GOES, "insights.links", analytics=GOES, leave=("snapshot",)),
    _h("insights_profiles", THEIRS, "insights.public_page", analytics=GOES),
    _h("insights_achievements", GOES, "insights.achievements", analytics=GOES),
    _h("insights_achievement_states", GOES, None, without=AGAIN, analytics=GOES),
    _h("insights_checks", GOES, "insights.data_checks", analytics=GOES),
    _h("insights_ledger", GOES, None, without="That something was announced, so it isn't announced twice.", analytics=GOES),
    _h("insights_extension_results", GOES, None, without="What modules last answered: they are asked again.", analytics=GOES),
    _h("insights_jobs", GOES, None, without=WORK, analytics=GOES),
    # --- the Vault ---
    _h("vault_recycle_bin", THEIRS, "recycle_bin.entries", person="owner_id",
       leave=("operation_id", "snapshot_id", "group_id", "expiry_notified_at")),
    _h("vault_revisions", THEIRS, "recycle_bin.earlier_versions", person="owner_id", leave=("state", "operation_id")),
)}  # fmt: skip

# Tables whose column only looks like a person
NOT_A_PERSON = {
    "vault_snapshots": "``owner_id`` is the recycle bin entry, revision or restore the copy belongs to",
}
# Rows that aren't the database's to delete with the account: no foreign key. Who does it instead.
BY_HAND = {
    "transfer_usage_records": "storage.metering.forget: the day's totals stay, without whose they were",
    "flow_events": "flow.maintenance: deleted a day after the workflows have had them",
}
# Stored results that name music as it was then: not for somebody who may not see all of the library
NAMES_MUSIC = frozenset({"insights_report_runs", "insights_cards", "rewind_reports", "rewind_quizzes", "insights_achievements",
                         "timemachine_mix_snapshots", "lyrics_contributions", "notifications", "playback_queue_entries",
                         "imported_play_statistics", "timemachine_months", "insights_exports", "compilation_imports"})  # fmt: skip

# The sections of the file, in their order, for who reads it
SECTIONS: dict[str, str] = {
    "account": "Your name, email address and roles here.",
    "preferences": "Your settings, also those of Watch, Time Machine, Blend, Quality and Insights.",
    "private_sessions": "When you listened privately. Such plays never count for others.",
    "scrobbling": "Your Last.fm and ListenBrainz accounts (without their keys) and what waits to be sent.",
    "playlist_folders": "The folders of your playlists.",
    "playlists": "Your playlists with their songs, and the rules of smart playlists.",
    "favorites": "What you like: songs, albums, artists and playlists.",
    "ratings": "Your ratings, 1 to 5.",
    "hidden_from_recommendations": "What you don't want suggested.",
    "devices": "The devices you use Sonara on.",
    "video_plays": "The music videos you watched: how often, and when last.",
    "transfers": "What you streamed and downloaded per day, in bytes.",
    "downloads": "The music you asked Sonara to get, and what became of it.",
    "equalizer": "Your equalizer presets and the settings of single songs.",
    "visualizer": "Your visualizer presets, collections, rules and timelines, which pictures you uploaded (by id), what you marked, "
                  "the settings per device, the Blends whose shared look you turned off, and how often you used which preset if you turned that on.",
    "watch": "Artists you follow, what you monitor, reminders, calendar feeds and the history of it.",
    "time_machine": "Memories, life chapters, listening eras, images (by id), shares and soundtracks.",
    "blends": "The Blends you are in: what you share there, votes, notes, suggestions and your taste as it's stored.",
    "track_statistics": "What each song adds up to: plays, skips, time.",
    "listening_history": "Every single play: when, how long, how it ended, on which device and where it was started from. "
                         "Imported plays say so. Plays of summarized months are in summarized_listening instead.",
    "preference_changes": "When you liked, rated, hid something or changed a playlist.",
    "recommendations": "What Sonara recommended to you, where, and whether it was on a screen.",
    "recommendation_days": "What became of older recommendations, as sums per day.",
    "summarized_listening": "Months whose single plays were summarized: per song and month (by_day: what it counted on each day of the month; "
                            "t in it: plays, heard to the end, ended before, skipped), per day, per hour, and the sessions. A count "
                            "that isn't there is 0. Empty when nothing was summarized.",
    "imported_play_counts": "Play counts from other apps that came without single plays.",
    "insights": "What you made in Insights: dashboards, reports with their results, saved filters, cards and how they look, shares and "
                "links (never their addresses), your public page, achievements, files and what the checks of your data found.",
    "rewind": "Your Rewinds as they're stored, quizzes and what you earned in them.",
    "time_machine_mixes": "The versions of your soundtracks that were saved.",
    "blend_designs": "Covers you designed for Blends.",
    "collections": "Your collections with what's in them, their history, and your collection and quality profiles.",
    "discover": "Your feedback, your wishlist and what you decided about relationships between recordings.",
    "choices": "Which versions and videos you prefer, and your settings for Discover.",
    "queue": "What is in your queue now, and bookmarks.",
    "lyrics": "Lyrics you sent to LRCLIB or timed here.",
    "automations": "Your workflows.",
    "imports": "Imports, synced sources, and moves from other services.",
    "shared_with_you": "Playlists, collections, workflows and reports of others that you get. Their content is theirs.",
    "workspace": "Your layouts, panels, sidebar and pinned things.",
    "notifications": "The notifications you have.",
    "public_profile": "What your public page shows.",
    "access": "Sign-ins with their device and address, linked accounts, API keys, app passwords, widgets and webhooks, by name: never a "
              "key or a password. Limits an administrator set for you.",
    "recycle_bin": "What you deleted and can still restore, and the earlier versions Sonara Vault keeps of your things, by name: restore "
                   "them to have their content.",
}  # fmt: skip
LEFT_OUT = (
    "Keys, passwords, tokens and the addresses of links: whoever has them can sign in as you or open what you shared.",
    "Music, pictures and files: download them in Sonara. Files you made in Insights are listed, and can be made again.",
    "What others made, also when they share it with you.",
    "The server's queues of work, and its own records: who did what as an administrator, and backups.",
)

_SECRET = re.compile(r"token|secret|password|hash|encrypted|csrf|credential", re.I)
_HOUSEKEEPING = frozenset({"heartbeat_at", "worker_id", "attempts", "next_attempt_at", "job_key"})
_NAMED = ("track_id", "artist_id", "album_id")
CHUNK = 500


def columns(held: Held) -> list[Any]:
    """The columns of a table that are exported. Its id is there when other rows can name it."""
    table: Table = Base.metadata.tables[held.table]
    left = {held.person, *held.leave, *_HOUSEKEEPING}
    return [c for c in table.c if c.name not in left and not isinstance(c.type, LargeBinary) and not _SECRET.search(c.name)]  # fmt: skip


def _plain(value: Any) -> Any:
    if isinstance(value, datetime):
        return utc_iso(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, list | tuple):
        return [_plain(v) for v in value]
    return value if isinstance(value, str | int | float | bool | dict | None) else str(value)


def _without_secrets(value: Any) -> Any:
    """Stored settings without what signs somebody in (a workflow's or a source's settings may hold it)."""
    if isinstance(value, dict):
        return {k: _without_secrets(v) for k, v in value.items() if not _SECRET.search(str(k))}
    if isinstance(value, list):
        return [_without_secrets(v) for v in value]
    if isinstance(value, str) and re.match(r"[a-z][a-z0-9+.-]*://[^/\s]*@", value, re.I):
        return None  # an address with a password in it
    return value


def rows(db: Session, user_id: uuid.UUID, held: Held, *, limited: bool = False) -> Iterator[dict[str, Any]]:
    """The rows of a table that are about somebody. ``limited``: they may not see all of the library."""
    from sonara.services import privacy

    if limited and held.table in NAMES_MUSIC:
        return
    table: Table = Base.metadata.tables[held.table]
    shown = columns(held)
    mine: Any
    if held.through is not None:
        column, parent, owner = held.through
        there = Base.metadata.tables[parent]
        mine = table.c[column].in_(select(there.c.id).where(there.c[owner] == user_id))
    else:
        mine = table.c[held.person] == user_id
    stmt = select(*shown).where(mine).order_by(*table.primary_key.columns)
    if held.only is not None:
        stmt = stmt.where(table.c[held.only])
    stored = {c.name for c in shown if isinstance(c.type, JSONB)}
    songs = "track_id" in table.c and any(c.name == "track_id" for c in shown)
    for part in db.execute(stmt, execution_options={"yield_per": CHUNK}).mappings().partitions():
        tracks = privacy._tracks(db, {r["track_id"] for r in part if r["track_id"]}) if songs else {}
        for row in part:
            if songs and limited and row["track_id"] is not None and row["track_id"] not in tracks:
                continue
            out = {
                name: _without_secrets(value) if name in stored else _plain(value)
                for name, value in row.items()
                # sums of a long history are many: a count that isn't there is 0 (the readme says so)
                if value is not None and (held.only != "sealed" or value != 0 or name == "hour")
            }
            if songs and row["track_id"] in tracks:
                track = tracks[row["track_id"]]
                out["recording"] = {
                    "title": track.title,
                    "artists": ", ".join(a.name for a in track.display_artists),
                }
            yield out


def stream(db: Session, user_id: uuid.UUID) -> Iterator[str]:
    """The sections of the export that are made from rows, each ``, "name": {"table": [rows]}``."""
    from sonara.models import User
    from sonara.services import restrictions

    user = db.get(User, user_id)
    limits = restrictions.of(user) if user is not None else None
    limited = limits is not None and (limits.hide_explicit or bool(limits.library_root_ids))
    db.expunge_all()
    groups: dict[str, list[tuple[str, Held]]] = {}
    for held in TABLES.values():
        if held.export is not None and not held.own_section:
            group, name = held.export.split(".")
            groups.setdefault(group, []).append((name, held))
    for group in (name for name in SECTIONS if name in groups):
        yield f', "{group}": {{'
        for place, (name, held) in enumerate(groups[group]):
            yield (", " if place else "") + f'"{name}": ['
            for number, row in enumerate(rows(db, user_id, held, limited=limited)):
                yield ("," if number else "") + json.dumps(row, ensure_ascii=False, default=str)
            yield "]"
            db.expunge_all()
        yield "}"


def readme() -> dict[str, Any]:
    """The entry that explains the file, in the file itself."""
    return {
        "about": "Everything this Sonara server keeps about you, in one JSON document. Times say how far they are from "
                 "UTC, durations are milliseconds (names ending in _ms) and ids Sonara's own. Songs are named, so the file makes sense without the server.",
        "sections": SECTIONS,
        "not_in_here": list(LEFT_OUT),
        "keep_it_safe": "The file is as private as the account. Sonara can't take it back after you downloaded it, also when you delete "
                        "your history or your account.",
    }  # fmt: skip
