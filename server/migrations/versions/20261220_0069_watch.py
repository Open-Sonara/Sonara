"""watch (Phase 37, Sonara Watch): release intelligence on the shared catalog, follow vs monitor, monitoring targets,
reminders, the notification ledger, Discovery Inbox state, calendar feeds, provider usage, change events, date history
and regional availability; generated playlists, Radar snapshots and external playlist watching

* ``followed_artists``: ``followed`` (true for every existing row: today a follow is a follow), ``followed_at``
  (``created_at``), ``monitoring_paused_reason`` (``cap`` where monitoring is paused: only the server's limit paused it
  before); the name uniqueness only applies to follows without a MusicBrainz artist (same-name artists, WC29).
* ``external_catalog_references``: ``priority``, ``checked_at`` (``fetched_at``), ``content_hash``,
  ``last_modified``, ``details``; kinds ``label``, ``work``, ``feed``, ``channel``, ``search``, ``module``.
* ``release_groups``: ``lifecycle`` (future day dates ``scheduled``, future months or years ``announced``, the rest
  ``released``; every edition withdrawn or cancelled → that state; undated ``unconfirmed``), ``lifecycle_changed_at``,
  ``date_precision`` (from the date's length), ``release_timezone``, ``date_confidence`` (``catalog`` for every dated
  group: each came from a catalog listing), ``announced_at`` (``created_at`` of groups still to come),
  ``released_at``, ``checked_at`` (``refreshed_at``), ``genres``.
* ``release_editions``: ``label``, ``catalog_number``, ``available_since``; ``release_edition_tracks.available_since``.
* ``collection_history.release_group_id``; ``collection_jobs.kind`` ``watch_refresh``, ``watch_preview``,
  ``watch_report``.
* ``smart_playlists``: ``generator``, ``generated_for_id``, ``refresh_hours``; ``playlists.kind`` ``snapshot``.
* ``source_subscriptions``: ``notify_changes`` (false), ``discovery_playlist_id``, acquisition mode ``wishlist``;
  ``subscription_entries``: ``metadata_hash``, ``metadata_changed_at``, ``replaced_by_item_id``, ``available_at``,
  status ``wishlisted``; ``source_sync_runs``: ``metadata_changed``, ``replaced``, ``newly_available``.
* New tables: ``release_date_history``, ``catalog_change_events``, ``release_availability``,
  ``monitoring_provider_usage``, ``monitoring_targets``, ``release_reminders``, ``watch_notification_ledger``,
  ``watch_inbox_state``, ``watch_calendar_feeds``.
* Data: each person's ``collections`` digest frequency is copied to the new ``watch`` category, a muted
  ``collections`` category mutes ``watch`` too, notification webhooks that filter on ``collections`` also get ``watch``,
  the server's Collections digest frequency becomes Watch's, and a stored ``collections.history_days`` of 365 (the old
  default) becomes 400. Nothing existing is deleted.

Revision ID: 0069
Revises: 0068
Create Date: 2026-12-20 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0069"
down_revision: str | None = "0068"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copies (sonara/models/watch.py, collections.py, subscriptions.py and playlists.py at this revision).
OLD_REFERENCE_KINDS = ("artist", "release_group", "release")
REFERENCE_KINDS = (*OLD_REFERENCE_KINDS, "label", "work", "credits", "feed", "channel", "search", "module")
OLD_JOB_KINDS = ("scan", "refresh", "preview", "complete", "replicate", "report", "import", "export",
                 "cleanup_preview", "cleanup", "reconcile")  # fmt: skip
JOB_KINDS = (*OLD_JOB_KINDS, "watch_refresh", "watch_preview", "watch_report")
OLD_PLAYLIST_KINDS = ("custom", "smart", "imported", "source_managed")
PLAYLIST_KINDS = (*OLD_PLAYLIST_KINDS, "snapshot")
OLD_SUBSCRIPTION_ACQUISITION = ("none", "manual_approval", "automatic")
SUBSCRIPTION_ACQUISITION = (*OLD_SUBSCRIPTION_ACQUISITION, "wishlist")
OLD_ENTRY_STATUSES = ("pending", "matched", "unmatched", "acquiring", "awaiting_approval", "unavailable", "filtered",
                      "failed", "removed")  # fmt: skip
ENTRY_STATUSES = (*OLD_ENTRY_STATUSES, "wishlisted")
LIFECYCLES = ("unconfirmed", "announced", "scheduled", "pre_release", "partially_released", "released", "available",
              "delayed", "cancelled", "withdrawn", "unavailable", "archived")  # fmt: skip
DATE_PRECISIONS = ("day", "month", "year", "window", "unknown")
DATE_CONFIDENCES = ("official", "catalog", "unconfirmed", "conflicting")
CHANGE_TYPES = ("addition", "update", "removal", "correction", "lifecycle", "announcement", "collaboration", "video",
                "version")  # fmt: skip
CHANGE_SUBJECTS = ("artist", "release_group", "edition", "track", "recording", "video", "feed_item")
AVAILABILITY_STATES = ("available", "unavailable", "preorder", "scheduled")
TARGET_KINDS = ("label", "composition", "credit_role", "channel", "feed", "search", "module")
TARGET_STATES = ("active", "paused", "archived")
PAUSE_REASONS = ("person", "cap")
MONITORING_MODES = ("disabled", "manual", "selected", "studio", "existing", "future", "full", "completionist",
                    "custom")  # fmt: skip
ACQUISITION_MODES = ("disabled", "suggest", "ask", "wishlist", "auto")
ORIGINS = ("user", "template", "import", "registry", "flow", "module", "enrollment")
REMINDER_STATES = ("pending", "sent", "cancelled", "skipped")
REMINDER_ORIGINS = ("auto", "user", "flow")
INBOX_STATES = ("dismissed", "snoozed", "ignored", "done")
NEW_TABLES = ("watch_calendar_feeds", "watch_inbox_state", "watch_notification_ledger", "release_reminders",
              "monitoring_targets", "monitoring_provider_usage", "release_availability", "catalog_change_events",
              "release_date_history")  # fmt: skip


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _null_or_in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IS NULL OR {_in(column, values)}"


def _json(name: str, default: str = "'{}'::jsonb") -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(name, postgresql.JSONB(), server_default=sa.text(default), nullable=False)


def _ts(name: str) -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(name, sa.DateTime(timezone=True))


def _now(name: str) -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def _flag(name: str, default: bool) -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(name, sa.Boolean(), server_default=sa.text("true" if default else "false"), nullable=False)


def _count(name: str) -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(name, sa.Integer(), server_default="0", nullable=False)


def _fk(name: str, target: str, ondelete: str, *, nullable: bool = True) -> sa.Column:  # type: ignore[type-arg]
    # Postgres names the constraint <table>_<column>_fkey, as in the other migrations
    return sa.Column(name, sa.Uuid(), sa.ForeignKey(target, ondelete=ondelete), nullable=nullable)


def _check(table: str, name: str, condition: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(condition, name=op.f(f"ck_{table}_{name}"))


def _swap_check(table: str, name: str, condition: str) -> None:
    op.drop_constraint(op.f(f"ck_{table}_{name}"), table, type_="check")
    op.create_check_constraint(op.f(f"ck_{table}_{name}"), table, condition)


# The UTC day and month at migration time, in SQL (shared transitions use UTC unless a release states its zone).
TODAY = "to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD')"


def _extend_existing() -> None:
    # --- followed_artists: follow vs monitor --------------------------------------------------------------------
    t = "followed_artists"
    op.add_column(t, _flag("followed", True))
    op.add_column(t, _ts("followed_at"))
    op.add_column(t, sa.Column("monitoring_paused_reason", sa.String(8)))
    op.execute("UPDATE followed_artists SET followed_at = created_at")
    op.execute("UPDATE followed_artists SET monitoring_paused_reason = 'cap' WHERE monitoring_paused_at IS NOT NULL")
    op.create_check_constraint(op.f(f"ck_{t}_monitoring_paused_reason"), t,
                               _null_or_in("monitoring_paused_reason", PAUSE_REASONS))  # fmt: skip
    op.drop_index("uq_followed_artists", table_name=t)
    op.create_index("uq_followed_artists", t, ["user_id", "name_key"], unique=True,
                    postgresql_where=sa.text("musicbrainz_artist_id IS NULL"))  # fmt: skip
    op.create_index("ix_followed_artists_followed", t, ["user_id"], postgresql_where=sa.text("followed"))

    # --- external_catalog_references ----------------------------------------------------------------------------
    t = "external_catalog_references"
    _swap_check(t, "kind", _in("kind", REFERENCE_KINDS))
    op.add_column(t, sa.Column("priority", sa.SmallInteger(), server_default="0", nullable=False))
    op.add_column(t, _ts("checked_at"))
    op.add_column(t, sa.Column("content_hash", sa.String(64)))
    op.add_column(t, sa.Column("last_modified", sa.String(64)))
    op.add_column(t, _json("details"))
    op.execute("UPDATE external_catalog_references SET checked_at = fetched_at")

    # --- release_groups: lifecycle, precision, confidence -------------------------------------------------------
    t = "release_groups"
    op.add_column(t, sa.Column("lifecycle", sa.String(24), server_default="unconfirmed", nullable=False))
    op.add_column(t, _ts("lifecycle_changed_at"))
    op.add_column(t, sa.Column("date_precision", sa.String(8), server_default="unknown", nullable=False))
    op.add_column(t, sa.Column("release_timezone", sa.String(64)))
    op.add_column(t, sa.Column("date_confidence", sa.String(12)))
    op.add_column(t, _ts("announced_at"))
    op.add_column(t, _ts("released_at"))
    op.add_column(t, _ts("checked_at"))
    op.add_column(t, sa.Column("genres", postgresql.ARRAY(sa.String(64)), server_default=sa.text("'{}'::varchar[]"),
                               nullable=False))  # fmt: skip
    op.execute(
        "UPDATE release_groups SET date_precision = CASE length(first_release_date) WHEN 10 THEN 'day' "
        "WHEN 7 THEN 'month' WHEN 4 THEN 'year' ELSE 'unknown' END, "
        "date_confidence = CASE WHEN first_release_date IS NULL THEN NULL ELSE 'catalog' END, "
        "checked_at = refreshed_at"
    )
    # A day date that has begun is released; a month or year is released once it has ended, or earlier when an
    # edition has a day date that has begun or a complete tracklist (decisions 8). Later dates are to come.
    op.execute(
        f"UPDATE release_groups g SET lifecycle = CASE "  # noqa: S608 - constants only
        f"WHEN g.date_precision = 'day' THEN CASE WHEN g.first_release_date <= {TODAY} THEN 'released' "
        f"ELSE 'scheduled' END "
        f"WHEN g.date_precision IN ('month', 'year') THEN CASE "
        f"WHEN g.first_release_date < substr({TODAY}, 1, length(g.first_release_date)) THEN 'released' "
        f"WHEN EXISTS (SELECT 1 FROM release_editions e WHERE e.release_group_id = g.id AND ("
        f"(length(e.release_date) = 10 AND e.release_date <= {TODAY}) OR e.catalog_state = 'complete')) "
        f"THEN 'released' ELSE 'announced' END "
        f"ELSE 'unconfirmed' END "
        f"WHERE g.first_release_date IS NOT NULL"
    )
    op.execute(
        "UPDATE release_groups g SET lifecycle = CASE WHEN NOT EXISTS (SELECT 1 FROM release_editions e WHERE "
        "e.release_group_id = g.id AND e.status IS DISTINCT FROM 'cancelled') THEN 'cancelled' ELSE 'withdrawn' END "
        "WHERE EXISTS (SELECT 1 FROM release_editions e WHERE e.release_group_id = g.id) AND NOT EXISTS ("
        "SELECT 1 FROM release_editions e WHERE e.release_group_id = g.id "
        "AND (e.status IS NULL OR e.status NOT IN ('withdrawn', 'cancelled')))"
    )
    op.execute("UPDATE release_groups SET announced_at = created_at WHERE lifecycle IN ('scheduled', 'announced')")
    op.create_check_constraint(op.f(f"ck_{t}_lifecycle"), t, _in("lifecycle", LIFECYCLES))
    op.create_check_constraint(op.f(f"ck_{t}_date_precision"), t, _in("date_precision", DATE_PRECISIONS))
    op.create_check_constraint(op.f(f"ck_{t}_date_confidence"), t, _null_or_in("date_confidence", DATE_CONFIDENCES))
    op.create_index("ix_release_groups_lifecycle", t, ["lifecycle"])

    # --- editions and their tracks ------------------------------------------------------------------------------
    op.add_column("release_editions", sa.Column("label", sa.String(300)))
    op.add_column("release_editions", sa.Column("catalog_number", sa.String(100)))
    op.add_column("release_editions", sa.Column("available_since", sa.String(10)))
    op.add_column("release_edition_tracks", sa.Column("available_since", sa.String(10)))

    # --- collection history and jobs ----------------------------------------------------------------------------
    op.add_column("collection_history", _fk("release_group_id", "release_groups.id", "SET NULL"))
    op.create_index("ix_collection_history_release_group", "collection_history", ["release_group_id"])
    _swap_check("collection_jobs", "kind", _in("kind", JOB_KINDS))

    # --- generated playlists and snapshots ----------------------------------------------------------------------
    t = "smart_playlists"
    op.add_column(t, sa.Column("generator", sa.String(32)))
    op.add_column(t, _fk("generated_for_id", "users.id", "CASCADE"))
    op.add_column(t, sa.Column("refresh_hours", sa.SmallInteger()))
    op.create_check_constraint(op.f(f"ck_{t}_generator"), t, "(generator IS NULL) = (generated_for_id IS NULL)")
    op.create_check_constraint(op.f(f"ck_{t}_refresh_hours"), t,
                               "refresh_hours IS NULL OR refresh_hours BETWEEN 1 AND 720")  # fmt: skip
    op.create_index("uq_smart_playlists_generator", t, ["generated_for_id", "generator"], unique=True,
                    postgresql_where=sa.text("generator IS NOT NULL"))  # fmt: skip
    _swap_check("playlists", "kind", _in("kind", PLAYLIST_KINDS))

    # --- external playlists ------------------------------------------------------------------------------------
    t = "source_subscriptions"
    op.add_column(t, _flag("notify_changes", False))
    op.add_column(t, _fk("discovery_playlist_id", "playlists.id", "SET NULL"))
    _swap_check(t, "acquisition_mode", _in("acquisition_mode", SUBSCRIPTION_ACQUISITION))
    t = "subscription_entries"
    op.add_column(t, sa.Column("metadata_hash", sa.String(64)))
    op.add_column(t, _ts("metadata_changed_at"))
    op.add_column(t, sa.Column("replaced_by_item_id", sa.String(200)))
    op.add_column(t, _ts("available_at"))
    _swap_check(t, "status", _in("status", ENTRY_STATUSES))
    for column in ("metadata_changed", "replaced", "newly_available"):
        op.add_column("source_sync_runs", _count(column))


def _create_tables() -> None:
    t = "release_date_history"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        _fk("release_group_id", "release_groups.id", "CASCADE", nullable=False),
        _fk("edition_id", "release_editions.id", "CASCADE"),
        sa.Column("provider", sa.String(24)),
        sa.Column("old_value", sa.String(10)),
        sa.Column("new_value", sa.String(10)),
        sa.Column("old_precision", sa.String(8)),
        sa.Column("new_precision", sa.String(8)),
        sa.Column("confidence", sa.String(12)),
        _now("observed_at"),
        _check(t, "old_precision", _null_or_in("old_precision", DATE_PRECISIONS)),
        _check(t, "new_precision", _null_or_in("new_precision", DATE_PRECISIONS)),
        _check(t, "confidence", _null_or_in("confidence", DATE_CONFIDENCES)),
        sa.PrimaryKeyConstraint("id", name=f"pk_{t}"),
    )
    op.create_index("ix_release_date_history_group", t, ["release_group_id", "observed_at"])
    op.create_index("ix_release_date_history_edition", t, ["edition_id"])

    t = "catalog_change_events"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("subject_kind", sa.String(16), nullable=False),
        _fk("artist_id", "artists.id", "SET NULL"),
        sa.Column("musicbrainz_artist_id", sa.Uuid()),
        _fk("release_group_id", "release_groups.id", "SET NULL"),
        _fk("edition_id", "release_editions.id", "SET NULL"),
        _fk("track_id", "tracks.id", "SET NULL"),
        _fk("external_recording_id", "external_recordings.id", "SET NULL"),
        _fk("music_video_id", "music_videos.id", "SET NULL"),
        sa.Column("change_type", sa.String(16), nullable=False),
        sa.Column("field", sa.String(48)),
        sa.Column("old_value", postgresql.JSONB()),
        sa.Column("new_value", postgresql.JSONB()),
        sa.Column("title", sa.String(500)),
        sa.Column("provider", sa.String(24)),
        sa.Column("source_kind", sa.String(16)),
        sa.Column("source_id", sa.String(200)),
        sa.Column("confidence", sa.String(12)),
        _flag("is_new_release", False),
        _json("details"),
        _now("observed_at"),
        sa.Column("dedupe_key", sa.String(200), nullable=False),
        _check(t, "subject_kind", _in("subject_kind", CHANGE_SUBJECTS)),
        _check(t, "change_type", _in("change_type", CHANGE_TYPES)),
        _check(t, "confidence", _null_or_in("confidence", DATE_CONFIDENCES)),
        sa.PrimaryKeyConstraint("id", name=f"pk_{t}"),
    )
    op.create_index("uq_catalog_change_events_dedupe", t, ["dedupe_key"], unique=True)
    op.create_index("ix_catalog_change_events_observed", t, ["observed_at"])
    for name, columns in (("artist", ["artist_id", "observed_at"]), ("mb_artist", ["musicbrainz_artist_id",
                          "observed_at"]), ("group", ["release_group_id", "observed_at"]),
                          ("type", ["change_type", "observed_at"]), ("edition", ["edition_id"]),
                          ("track", ["track_id"]), ("recording", ["external_recording_id"]),
                          ("video", ["music_video_id"])):  # fmt: skip
        op.create_index(f"ix_catalog_change_events_{name}", t, columns)

    t = "release_availability"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        _fk("edition_id", "release_editions.id", "CASCADE"),
        _fk("release_group_id", "release_groups.id", "CASCADE"),
        sa.Column("provider", sa.String(24), nullable=False),
        sa.Column("region", sa.String(8), nullable=False),
        sa.Column("state", sa.String(12), nullable=False),
        sa.Column("available_from", sa.String(10)),
        _now("checked_at"),
        _check(t, "state", _in("state", AVAILABILITY_STATES)),
        _check(t, "subject", "edition_id IS NOT NULL OR release_group_id IS NOT NULL"),
        sa.PrimaryKeyConstraint("id", name=f"pk_{t}"),
    )
    op.create_index("uq_release_availability_edition", t, ["edition_id", "provider", "region"], unique=True,
                    postgresql_where=sa.text("edition_id IS NOT NULL"))  # fmt: skip
    op.create_index("uq_release_availability_group", t, ["release_group_id", "provider", "region"], unique=True,
                    postgresql_where=sa.text("edition_id IS NULL"))  # fmt: skip
    op.create_index("ix_release_availability_group", t, ["release_group_id"])

    t = "monitoring_provider_usage"
    op.create_table(
        t,
        sa.Column("provider", sa.String(24), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        _count("requests"),
        _count("errors"),
        _count("throttled"),
        _ts("blocked_until"),
        _now("updated_at"),
        sa.PrimaryKeyConstraint("provider", "day", name=f"pk_{t}"),
    )

    t = "monitoring_targets"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        _fk("user_id", "users.id", "CASCADE", nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("ref_provider", sa.String(24), nullable=False),
        sa.Column("ref_kind", sa.String(16), nullable=False),
        sa.Column("ref_external_id", sa.String(200), nullable=False),
        sa.Column("name", sa.String(300), nullable=False),
        sa.Column("module_type", sa.String(200)),
        _fk("artist_id", "artists.id", "SET NULL"),
        _fk("composition_id", "compositions.id", "SET NULL"),
        _json("filters"),
        _fk("profile_id", "collection_profiles.id", "SET NULL"),
        _json("overrides"),
        sa.Column("monitoring", sa.String(16), server_default="future", nullable=False),
        sa.Column("acquisition_mode", sa.String(16), server_default="disabled", nullable=False),
        sa.Column("state", sa.String(16), server_default="active", nullable=False),
        sa.Column("paused_reason", sa.String(8)),
        sa.Column("origin", sa.String(16), server_default="user", nullable=False),
        sa.Column("priority", sa.SmallInteger(), server_default="0", nullable=False),
        _ts("paused_at"),
        _ts("archived_at"),
        _ts("last_matched_at"),
        _now("created_at"),
        _now("updated_at"),
        _check(t, "kind", _in("kind", TARGET_KINDS)),
        _check(t, "state", _in("state", TARGET_STATES)),
        _check(t, "paused_reason", _null_or_in("paused_reason", PAUSE_REASONS)),
        _check(t, "monitoring", _in("monitoring", MONITORING_MODES)),
        _check(t, "acquisition_mode", _in("acquisition_mode", ACQUISITION_MODES)),
        _check(t, "origin", _in("origin", ORIGINS)),
        _check(t, "module_type", "(kind = 'module') = (module_type IS NOT NULL)"),
        sa.PrimaryKeyConstraint("id", name=f"pk_{t}"),
    )
    op.create_index("uq_monitoring_targets_reference", t,
                    ["user_id", "kind", "ref_provider", "ref_kind", "ref_external_id"], unique=True)  # fmt: skip
    op.create_index("ix_monitoring_targets_user", t, ["user_id", "state"])
    op.create_index("ix_monitoring_targets_reference", t, ["ref_provider", "ref_kind", "ref_external_id"])
    op.create_index("ix_monitoring_targets_artist", t, ["artist_id"])
    op.create_index("ix_monitoring_targets_composition", t, ["composition_id"])
    op.create_index("ix_monitoring_targets_profile", t, ["profile_id"])

    t = "release_reminders"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        _fk("user_id", "users.id", "CASCADE", nullable=False),
        _fk("release_group_id", "release_groups.id", "CASCADE", nullable=False),
        sa.Column("offset_days", sa.SmallInteger(), nullable=False),
        sa.Column("due_on", sa.Date()),
        sa.Column("precision", sa.String(8), server_default="unknown", nullable=False),
        sa.Column("state", sa.String(12), server_default="pending", nullable=False),
        sa.Column("origin", sa.String(8), server_default="auto", nullable=False),
        sa.Column("date_seen", sa.String(10)),
        _ts("sent_at"),
        _now("created_at"),
        _now("updated_at"),
        _check(t, "offset_days", "offset_days BETWEEN 0 AND 365"),
        _check(t, "precision", _in("precision", DATE_PRECISIONS)),
        _check(t, "state", _in("state", REMINDER_STATES)),
        _check(t, "origin", _in("origin", REMINDER_ORIGINS)),
        sa.PrimaryKeyConstraint("id", name=f"pk_{t}"),
    )
    op.create_index("uq_release_reminders_offset", t, ["user_id", "release_group_id", "offset_days"], unique=True)
    op.create_index("ix_release_reminders_due", t, ["state", "due_on"])
    op.create_index("ix_release_reminders_group", t, ["release_group_id"])

    t = "watch_notification_ledger"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        _fk("user_id", "users.id", "CASCADE", nullable=False),
        sa.Column("subject_key", sa.String(200), nullable=False),
        sa.Column("event", sa.String(64), nullable=False),
        sa.Column("variant", sa.String(64), server_default="", nullable=False),
        _now("sent_at"),
        sa.PrimaryKeyConstraint("id", name=f"pk_{t}"),
    )
    op.create_index("uq_watch_notification_ledger_key", t, ["user_id", "subject_key", "event", "variant"],
                    unique=True)  # fmt: skip
    op.create_index("ix_watch_notification_ledger_sent", t, ["sent_at"])

    t = "watch_inbox_state"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        _fk("user_id", "users.id", "CASCADE", nullable=False),
        sa.Column("item_key", sa.String(200), nullable=False),
        sa.Column("state", sa.String(12), nullable=False),
        _ts("snooze_until"),
        _now("created_at"),
        _now("updated_at"),
        _check(t, "state", _in("state", INBOX_STATES)),
        _check(t, "snooze", "state <> 'snoozed' OR snooze_until IS NOT NULL"),
        sa.PrimaryKeyConstraint("id", name=f"pk_{t}"),
    )
    op.create_index("uq_watch_inbox_state_item", t, ["user_id", "item_key"], unique=True)
    op.create_index("ix_watch_inbox_state_user", t, ["user_id", "state"])

    t = "watch_calendar_feeds"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        _fk("user_id", "users.id", "CASCADE", nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("token_hash", sa.LargeBinary(32), nullable=False),
        sa.Column("token_encrypted", sa.LargeBinary()),
        sa.Column("prefix", sa.String(16), nullable=False),
        _json("filters"),
        _ts("last_used_at"),
        _ts("revoked_at"),
        _now("created_at"),
        sa.PrimaryKeyConstraint("id", name=f"pk_{t}"),
    )
    op.create_index("uq_watch_calendar_feeds_hash", t, ["token_hash"], unique=True)
    op.create_index("ix_watch_calendar_feeds_user", t, ["user_id"])


def _data() -> None:
    # The new notification category "watch" starts as each person had "collections" (frequency and mute), and
    # notification webhooks that only pass on Collections notifications pass on Watch's too.
    op.execute(
        "UPDATE user_preferences SET preferences = jsonb_set(preferences, '{notification_frequency,watch}', "
        "preferences->'notification_frequency'->'collections') "
        "WHERE jsonb_typeof(preferences->'notification_frequency') = 'object' "
        "AND preferences->'notification_frequency' ? 'collections'"
    )
    op.execute(
        "UPDATE user_preferences SET muted_notifications = array_append(muted_notifications, 'watch') "
        "WHERE 'collections' = ANY(muted_notifications) AND NOT ('watch' = ANY(muted_notifications))"
    )
    op.execute(
        "UPDATE webhooks SET categories = array_append(categories, 'watch') "
        "WHERE 'collections' = ANY(categories) AND NOT ('watch' = ANY(categories))"
    )
    # The server's Watch digest default starts as Collections' (the release notifications move to it).
    op.execute(
        "INSERT INTO system_settings (key, value) SELECT 'watch', jsonb_build_object('digest_frequency', "
        "value->'digest_frequency') FROM system_settings WHERE key = 'collections' AND value ? 'digest_frequency' "
        "ON CONFLICT (key) DO NOTHING"
    )
    # Collections history is kept long enough for Rewind in January (WX25): the old default 365 becomes 400.
    op.execute(
        "UPDATE system_settings SET value = jsonb_set(value, '{history_days}', '400') "
        "WHERE key = 'collections' AND value->>'history_days' = '365'"
    )


def upgrade() -> None:
    _extend_existing()
    _create_tables()
    _data()


def downgrade() -> None:
    op.execute(
        "UPDATE system_settings SET value = jsonb_set(value, '{history_days}', '365') "
        "WHERE key = 'collections' AND value->>'history_days' = '400'"
    )
    op.execute("DELETE FROM system_settings WHERE key = 'watch'")
    op.execute("UPDATE webhooks SET categories = array_remove(categories, 'watch')")
    op.execute("UPDATE user_preferences SET muted_notifications = array_remove(muted_notifications, 'watch')")
    op.execute(
        "UPDATE user_preferences SET preferences = preferences #- '{notification_frequency,watch}' "
        "WHERE jsonb_typeof(preferences->'notification_frequency') = 'object'"
    )
    op.execute("DELETE FROM notifications WHERE category = 'watch'")

    for table in NEW_TABLES:
        op.drop_table(table)

    # external playlists: wishlisted entries are pending again, wishlist subscriptions ask for approval
    for column in ("newly_available", "replaced", "metadata_changed"):
        op.drop_column("source_sync_runs", column)
    t = "subscription_entries"
    op.drop_constraint(op.f(f"ck_{t}_status"), t, type_="check")
    op.execute("UPDATE subscription_entries SET status = 'pending' WHERE status = 'wishlisted'")
    op.create_check_constraint(op.f(f"ck_{t}_status"), t, _in("status", OLD_ENTRY_STATUSES))
    for column in ("available_at", "replaced_by_item_id", "metadata_changed_at", "metadata_hash"):
        op.drop_column(t, column)
    t = "source_subscriptions"
    op.drop_constraint(op.f(f"ck_{t}_acquisition_mode"), t, type_="check")
    op.execute("UPDATE source_subscriptions SET acquisition_mode = 'manual_approval' WHERE acquisition_mode = 'wishlist'")
    op.create_check_constraint(op.f(f"ck_{t}_acquisition_mode"), t,
                               _in("acquisition_mode", OLD_SUBSCRIPTION_ACQUISITION))  # fmt: skip
    op.drop_column(t, "discovery_playlist_id")
    op.drop_column(t, "notify_changes")

    # snapshot playlists stay as ordinary playlists; generated smart playlists stay as the person's smart playlists
    op.drop_constraint(op.f("ck_playlists_kind"), "playlists", type_="check")
    op.execute("UPDATE playlists SET kind = 'custom' WHERE kind = 'snapshot'")
    op.create_check_constraint(op.f("ck_playlists_kind"), "playlists", _in("kind", OLD_PLAYLIST_KINDS))
    t = "smart_playlists"
    op.drop_index("uq_smart_playlists_generator", table_name=t)
    op.drop_constraint(op.f(f"ck_{t}_refresh_hours"), t, type_="check")
    op.drop_constraint(op.f(f"ck_{t}_generator"), t, type_="check")
    for column in ("refresh_hours", "generated_for_id", "generator"):
        op.drop_column(t, column)

    # Watch's collection jobs go (they are durable job records, not data)
    op.drop_constraint(op.f("ck_collection_jobs_kind"), "collection_jobs", type_="check")
    op.execute("DELETE FROM collection_jobs WHERE kind IN ('watch_refresh', 'watch_preview', 'watch_report')")
    op.create_check_constraint(op.f("ck_collection_jobs_kind"), "collection_jobs", _in("kind", OLD_JOB_KINDS))
    op.drop_index("ix_collection_history_release_group", table_name="collection_history")
    op.drop_column("collection_history", "release_group_id")

    op.drop_column("release_edition_tracks", "available_since")
    for column in ("available_since", "catalog_number", "label"):
        op.drop_column("release_editions", column)

    t = "release_groups"
    op.drop_index("ix_release_groups_lifecycle", table_name=t)
    for name in ("date_confidence", "date_precision", "lifecycle"):
        op.drop_constraint(op.f(f"ck_{t}_{name}"), t, type_="check")
    for column in ("genres", "checked_at", "released_at", "announced_at", "date_confidence", "release_timezone",
                   "date_precision", "lifecycle_changed_at", "lifecycle"):  # fmt: skip
        op.drop_column(t, column)

    # references of the new kinds belonged to monitoring targets, which are gone
    t = "external_catalog_references"
    op.drop_constraint(op.f(f"ck_{t}_kind"), t, type_="check")
    op.execute(f"DELETE FROM external_catalog_references WHERE NOT ({_in('kind', OLD_REFERENCE_KINDS)})")  # noqa: S608
    op.create_check_constraint(op.f(f"ck_{t}_kind"), t, _in("kind", OLD_REFERENCE_KINDS))
    for column in ("details", "last_modified", "content_hash", "checked_at", "priority"):
        op.drop_column(t, column)

    # follows: names are unique per person again (same-name artists get a suffix rather than being deleted);
    # monitor-only rows become follows (the older version can't tell them apart)
    t = "followed_artists"
    op.drop_index("ix_followed_artists_followed", table_name=t)
    op.drop_index("uq_followed_artists", table_name=t)
    op.execute(
        "UPDATE followed_artists f SET name_key = left(f.name_key, 290) || ' #' || left(f.id::text, 8) "
        "WHERE EXISTS (SELECT 1 FROM followed_artists o WHERE o.user_id = f.user_id AND o.name_key = f.name_key "
        "AND o.id < f.id)"
    )
    op.create_index("uq_followed_artists", t, ["user_id", "name_key"], unique=True)
    op.drop_constraint(op.f(f"ck_{t}_monitoring_paused_reason"), t, type_="check")
    for column in ("monitoring_paused_reason", "followed_at", "followed"):
        op.drop_column(t, column)
