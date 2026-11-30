"""System actions: the library report, audio integrity checks, backups, integration health checks and discovery
feedback ("less like this"). "Execute approved module action" and "Run another workflow" live elsewhere
(the ecosystem's module nodes and ``action.flow.run_workflow``).

* **Library report** reads what Sonara already tracks: the library statistics, files the scanner found missing
  or couldn't read, analysis and fingerprint failures, open duplicate groups and the storage of the data,
  downloads and music folders. It's the step's output (readable on the run page), optionally sent as a
  notification. Its dry run computes the same report and only skips the notification.
* **Verify audio integrity** uses the existing checks: the scanner's ``unreadable`` and ``missing`` files and
  failed analyses and fingerprints, library-wide or for one track. For one track it also checks that the file
  is still on disk with its scanned size, and with ``decode`` it runs the analysis now (a full FFmpeg decode,
  as the track's "Analyze" button does) and reports a file that can't be decoded.
* **Trigger backup** queues a backup like the Backups page's button. "Rotate" backups count as scheduled ones
  and are pruned with them; "keep" backups stay until someone deletes them. Only one backup runs at a time.
* **Refresh integration** re-checks a music service's health (``providers.check``).
* **Discovery feedback**: "hide" or "less" on a track hides it from Sonara's own recommendations and mixes (as the
  track's "Don't recommend" does); more, less or hide on an artist or genre tunes the Discover suggestions, as
  the More/Less like this buttons do.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select

from sonara.services.flow import expr
from sonara.services.flow.entities import as_uuid
from sonara.services.flow.nodes import Field, NodeResult, NodeType, Option, Produced, StepError, node
from sonara.services.flow.nodes._common import (
    AS_USER,
    check_person,
    person,
    quote,
    service_errors,
    title,
    track,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from sonara.services.flow.runtime import RunContext


def _size(value: int | None) -> str:
    if value is None:
        return "unknown"
    amount = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if amount < 1024 or unit == "TB":
            return f"{amount:.0f} {unit}" if unit == "B" else f"{amount:.1f} {unit}"
        amount /= 1024
    return f"{amount:.1f} TB"  # pragma: no cover


def _files(db: Session, status: str, limit: int) -> list[dict[str, Any]]:
    """Files the scanner marked ``status`` (missing, unreadable), with their folder and track."""
    from sonara.models import AudioFile, LibraryRoot, Track

    rows = db.execute(
        select(AudioFile, LibraryRoot.name, Track.title)
        .join(LibraryRoot, LibraryRoot.id == AudioFile.library_root_id)
        .outerjoin(Track, Track.id == AudioFile.track_id)
        .where(AudioFile.status == status)
        .order_by(LibraryRoot.name, AudioFile.relative_path)
        .limit(limit)
    ).all()
    return [{"problem": status, "track_id": str(a.track_id) if a.track_id else None, "title": name_of,
             "library": root, "path": a.relative_path, "detail": a.status_detail} for a, root, name_of in rows]  # fmt: skip


def _failures(db: Session, model: Any, problem: str, limit: int) -> tuple[int, list[dict[str, Any]]]:
    """Primary files whose analysis or fingerprint failed (and still describe the file as it is)."""
    from sonara.models import AudioFile, LibraryRoot, Track

    condition = (model.status == "failed", model.file_size == AudioFile.size_bytes, model.file_mtime == AudioFile.mtime,
                 AudioFile.status == "present", Track.available.is_(True))  # fmt: skip
    base = (
        select(AudioFile, LibraryRoot.name, Track.id, Track.title, model.error)
        .join(model, model.audio_file_id == AudioFile.id)
        .join(Track, Track.primary_audio_file_id == AudioFile.id)
        .join(LibraryRoot, LibraryRoot.id == AudioFile.library_root_id)
        .where(*condition)
    )
    total = db.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = db.execute(base.order_by(LibraryRoot.name, AudioFile.relative_path).limit(limit)).all()
    return int(total), [{"problem": problem, "track_id": str(tid), "title": name_of, "library": root,
                         "path": a.relative_path, "detail": error} for a, root, tid, name_of, error in rows]  # fmt: skip


NOTIFY = (
    Option("none", "Don't notify"),
    Option("me", "Notify me"),
    Option("admins", "Notify administrators"),
)


def _check_notify(config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
    if config.get("notify") == "admins" and scope != "system":
        return [("notify", "Only system workflows notify administrators.")]
    return []


def _send(ctx: RunContext, config: dict[str, Any], heading: str, body: str) -> int:
    from sonara.services import notifications

    choice = config.get("notify") or "none"
    data = {"kind": "flow", "workflow_id": str(ctx.workflow.id), "execution_id": str(ctx.execution.id)}
    if choice == "me":
        return ctx.notify(heading, body)
    if choice == "admins" and ctx.is_system:
        return notifications.notify_permission(ctx.db, "system.manage", "flow", heading, body, data=data,
                                               group_key=f"flow-report:{ctx.workflow.id}")  # fmt: skip
    return 0


@node
class LibraryReport(NodeType):
    type = "action.system.library_report"
    category = "action"
    group = "System"
    label = "Generate library report"
    description = "Counts, missing and unreadable files, failed analyses, open duplicates and storage, as the " \
                  "step's output (shown on the run page); optionally sent as a notification."  # fmt: skip
    icon = "clipboard-list"
    fields = (
        Field("samples", "Files listed per problem", "number", default=20, min=0, max=200, expressions=False),
        Field("notify", "Send it", "select", default="none", options=NOTIFY, expressions=False),
    )
    produces = (
        Produced("summary", "text", "Summary"), Produced("counts", "object", "Counts"),
        Produced("counts.tracks", "number", "Tracks"), Produced("counts.missing_files", "number", "Missing files"),
        Produced("counts.unreadable_files", "number", "Unreadable files"),
        Produced("duplicates.open", "number", "Open duplicate groups"), Produced("libraries", "list", "Libraries"),
        Produced("storage", "list", "Storage"), Produced("problems", "list", "Problem files"),
        Produced("sent", "number", "People notified"),
    )  # fmt: skip
    permission = "system.view"
    idempotent = True  # reads, plus notifications written in the step's own transaction
    emits = ("notification.created",)

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        return _check_notify(config, scope)

    def report(self, ctx: RunContext, config: dict[str, Any]) -> dict[str, Any]:
        from sonara.models import AudioFeatures, AudioFile, AudioFingerprint, LibraryRoot
        from sonara.services import health
        from sonara.services.analysis import service as analysis
        from sonara.services.library import browse, duplicates

        samples = config.get("samples")
        db, limit = ctx.db, 20 if samples is None else int(samples)
        stats = browse.library_stats(db)
        tiers = duplicates.tier_counts(db, status="open")
        roots: dict[str, dict[str, Any]] = {}
        for root_id, name, status, count, size in db.execute(
            select(LibraryRoot.id, LibraryRoot.name, AudioFile.status, func.count(), func.sum(AudioFile.size_bytes))
            .join(AudioFile, AudioFile.library_root_id == LibraryRoot.id)
            .group_by(LibraryRoot.id, LibraryRoot.name, AudioFile.status)
        ).all():  # fmt: skip
            row = roots.setdefault(str(root_id), {"id": str(root_id), "name": name, "files": 0, "missing": 0,
                                                  "unreadable": 0, "size_bytes": 0})  # fmt: skip
            row["files"] += int(count)
            if status in ("missing", "unreadable"):
                row[status] += int(count)
            if status == "present":
                row["size_bytes"] += int(size or 0)
        analysis_failed, analysis_rows = _failures(db, AudioFeatures, "analysis_failed", limit)
        fingerprint_failed, fingerprint_rows = _failures(db, AudioFingerprint, "fingerprint_failed", limit)
        storage: list[dict[str, Any]] = [{"label": s.label, "path": s.path, "total_bytes": s.total_bytes, "free_bytes": s.free_bytes,
                    "used_bytes": s.used_bytes} for s in health.storage_usage()]  # fmt: skip
        counts = {"tracks": stats.tracks, "albums": stats.albums, "artists": stats.artists,
                  "duration_ms": stats.duration_ms, "size_bytes": stats.size_bytes,
                  "missing_files": stats.missing_files, "unreadable_files": stats.unreadable_files,
                  "analysis_failed": analysis_failed, "fingerprint_failed": fingerprint_failed}  # fmt: skip
        open_groups = tiers["1"] + tiers["2"] + tiers["3"]
        problems = [*_files(db, "missing", limit), *_files(db, "unreadable", limit), *analysis_rows,
                    *fingerprint_rows] if limit else []  # fmt: skip
        tight = [s for s in storage if s["free_bytes"] is not None and s["total_bytes"]
                 and s["free_bytes"] / s["total_bytes"] < 0.1]  # fmt: skip
        summary = (
            f"{stats.tracks} tracks, {stats.albums} albums and {stats.artists} artists ({_size(stats.size_bytes)}). "
            f"{stats.missing_files} missing and {stats.unreadable_files} unreadable files, {analysis_failed} failed "
            f"analyses, {open_groups} open duplicate groups."
            + "".join(f" {s['label']}: {_size(s['free_bytes'])} free." for s in tight)
        )
        return {"summary": summary, "counts": counts,
                "duplicates": {"open": open_groups, "related": tiers["4"], "by_tier": tiers},
                "analysis": analysis.counts(db), "fingerprints": analysis.fingerprint_counts(db),
                "libraries": sorted(roots.values(), key=lambda r: r["name"]), "storage": storage,
                "problems": problems, "generated_at": ctx.now.isoformat()}  # fmt: skip

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        sent = {"me": " and notify you", "admins": " and notify the administrators"}.get(
            str(config.get("notify")), ""
        )
        return f"Generate the library report{sent}"

    def simulate(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        """The real report (it only reads); the notification isn't sent."""
        out = self.report(ctx, config)
        return NodeResult(output={**out, "sent": 0, "simulated": True, "would": self.describe(ctx, config)},
                          simulated=True)  # fmt: skip

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        out = self.report(ctx, config)
        out["sent"] = _send(ctx, config, "Library report", out["summary"])
        return NodeResult(output=out)


MODES = (Option("library", "The whole library"), Option("track", "One track"))


@node
class VerifyIntegrity(NodeType):
    type = "action.system.verify_integrity"
    category = "action"
    group = "System"
    label = "Verify audio integrity"
    description = "Lists files the scanner couldn't read or find and files whose analysis or fingerprint failed. " \
                  "For one track it also checks the file on disk and can decode it now."  # fmt: skip
    icon = "shield-check"
    fields = (
        Field("mode", "Check", "select", default="library", options=MODES, expressions=False),
        Field("track_id", "Track", "track", default="{{trigger.track.id}}", show_if={"field": "mode", "equals": "track"}),
        Field("decode", "Decode it now", "boolean", default=False, expressions=False,
              show_if={"field": "mode", "equals": "track"},
              help="Runs the audio analysis (a full FFmpeg decode). Needs metadata.edit; takes a while for long files."),
        Field("limit", "Files listed per problem", "number", default=50, min=1, max=500, expressions=False,
              show_if={"field": "mode", "equals": "library"}),
    )  # fmt: skip
    produces = (
        Produced("ok", "boolean", "No problems"), Produced("problems", "list", "Problems"),
        Produced("counts", "object", "Counts (library)"), Produced("track_id", "text", "Track (one track)"),
        Produced("decoded", "boolean", "Decoded"),
    )  # fmt: skip
    permission = "library.scan"
    idempotent = True  # reads; a decode stores the analysis in the step's own transaction
    emits = ("track.analysis_completed",)
    lease_s = 1800

    def _library(self, ctx: RunContext, config: dict[str, Any]) -> dict[str, Any]:
        from sonara.models import AudioFeatures, AudioFingerprint
        from sonara.services.library import browse

        limit = int(config.get("limit") or 50)
        stats = browse.library_stats(ctx.db)
        analysis_failed, analysis_rows = _failures(ctx.db, AudioFeatures, "analysis_failed", limit)
        fingerprint_failed, fingerprint_rows = _failures(
            ctx.db, AudioFingerprint, "fingerprint_failed", limit
        )
        counts = {"unreadable": stats.unreadable_files, "missing": stats.missing_files,
                  "analysis_failed": analysis_failed, "fingerprint_failed": fingerprint_failed}  # fmt: skip
        problems = [*_files(ctx.db, "unreadable", limit), *_files(ctx.db, "missing", limit), *analysis_rows,
                    *fingerprint_rows]  # fmt: skip
        return {"ok": not any(counts.values()), "counts": counts, "problems": problems, "decoded": False}

    def _track(self, ctx: RunContext, config: dict[str, Any], *, decode: bool) -> dict[str, Any]:
        from sonara.models import AudioFeatures, AudioFile, AudioFingerprint
        from sonara.services.analysis import decode as decoder
        from sonara.services.analysis import service as analysis

        found = track(ctx, config.get("track_id"))
        problems: list[dict[str, Any]] = []

        def problem(kind: str, detail: str | None) -> None:
            problems.append({"problem": kind, "detail": detail})

        audio = ctx.db.get(AudioFile, found.primary_audio_file_id) if found.primary_audio_file_id else None
        decoded = False
        if audio is None:
            problem("no_file", "The track has no audio file.")
        else:
            if audio.status != "present":
                problem(audio.status, audio.status_detail)
            from sonara.services.storage import media
            from sonara.services.storage.base import StorageError

            if media.is_remote_root(audio.library_root):  # Phase 31: ask the storage, never download
                state = media.availability(ctx.db, audio)
                if state == "archived":
                    problem(
                        "unreachable", "The file is in archive storage; restore it before it can be read."
                    )
                elif state == "unavailable":
                    problem("unreachable", "The file's storage can't be reached right now.")
                else:
                    try:
                        info = media.object_info(ctx.db, audio.library_root, audio.relative_path)
                        if info is None:
                            problem("missing_on_disk", "The file isn't in its storage any more.")
                        elif info.size != audio.size_bytes:
                            problem("changed", "The file's size differs from the last scan.")
                    except StorageError as exc:
                        problem("unreachable", exc.message[:300])
            else:
                try:
                    path = analysis.audio_path(audio)
                    if not path.is_file():
                        problem("missing_on_disk", "The file isn't on disk any more.")
                    elif path.stat().st_size != audio.size_bytes:
                        problem("changed", "The file's size differs from the last scan.")
                except (decoder.DecodeError, OSError) as exc:
                    problem("unreachable", str(exc)[:300])
            for row, kind in ((ctx.db.get(AudioFeatures, audio.id), "analysis_failed"),
                              (ctx.db.get(AudioFingerprint, audio.id), "fingerprint_failed")):  # fmt: skip
                if row is not None and row.status == "failed" and row.file_size == audio.size_bytes:
                    problem(kind, row.error)
            if decode and not any(
                p["problem"] in ("missing_on_disk", "unreachable", "no_file") for p in problems
            ):
                ctx.require("metadata.edit")
                try:
                    with service_errors():
                        features = analysis.analyze_track_now(ctx.db, found)
                except decoder.FFmpegMissing as exc:
                    raise StepError("unavailable", f"Can't decode: {exc}", retry=False) from exc
                decoded = True
                if features.status == "failed":
                    problem("decode_failed", features.error)
                problems = [
                    p for p in problems if p["problem"] != "analysis_failed" or features.status == "failed"
                ]
        return {"ok": not problems, "track_id": str(found.id), "title": found.title, "problems": problems,
                "decoded": decoded,
                "file": {"library": audio.library_root.name, "path": audio.relative_path, "status": audio.status}
                if audio is not None else None}  # fmt: skip

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        if config.get("mode") == "track":
            what = quote(title(ctx, config.get("track_id")))
            return f"Check {what}'s file" + (" and decode it" if config.get("decode") else "")
        return "List unreadable, missing and failed files in the library"

    def simulate(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        """Runs the read-only checks for real; a decode (which stores an analysis) is only described."""
        out = (
            self._library(ctx, config)
            if config.get("mode") != "track"
            else self._track(ctx, config, decode=False)
        )
        return NodeResult(
            output={**out, "simulated": True, "would": self.describe(ctx, config)}, simulated=True
        )

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        if config.get("mode") == "track":
            return NodeResult(output=self._track(ctx, config, decode=bool(config.get("decode"))))
        return NodeResult(output=self._library(ctx, config))


RETENTION = (
    Option("rotate", "Rotate with the scheduled backups"),
    Option("keep", "Keep until deleted"),
)


@node
class TriggerBackup(NodeType):
    type = "action.system.backup"
    category = "action"
    group = "System"
    label = "Trigger backup"
    description = "Starts a backup of the database, secret key and artwork, as the Backups page does. Music isn't " \
                  "included. Only one backup runs at a time."  # fmt: skip
    icon = "archive"
    fields = (
        Field("retention", "Keep", "select", default="rotate", options=RETENTION, expressions=False,
              help="Rotated backups count as scheduled ones and are pruned with them (Settings → Backups → keep)."),
    )  # fmt: skip
    produces = (Produced("backup_id", "text", "Backup"), Produced("status", "text", "Status"),
                Produced("already_running", "boolean", "One was already running"))  # fmt: skip
    permission = "system.manage"
    scopes = ("system",)
    idempotent = (
        True  # the backup record is written in the step's own transaction; the work starts after commit
    )
    emits = ("backup.completed",)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        keep = (
            "kept until deleted"
            if config.get("retention") == "keep"
            else "rotated with the scheduled backups"
        )
        return f"Start a backup ({keep})"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.models import BackupRecord
        from sonara.services import audit, backup
        from sonara.worker import dispatch

        running = ctx.db.scalar(select(BackupRecord).where(BackupRecord.status.in_(("queued", "running")))
                                .order_by(BackupRecord.created_at.desc()).limit(1))  # fmt: skip
        if running is not None:
            return NodeResult(output={"backup_id": str(running.id), "status": running.status,
                                      "already_running": True})  # fmt: skip
        kind = "manual" if config.get("retention") == "keep" else "scheduled"
        record = backup.queue(ctx.db, kind=kind, actor_id=None)
        audit.record(ctx.db, "backup.create", target_type="backup", target_id=record.id,
                     details={"workflow_id": str(ctx.workflow.id), "execution_id": str(ctx.execution.id)})  # fmt: skip
        dispatch.enqueue_after_commit(ctx.db, "maintenance.backup", queue="default", record_id=str(record.id))
        return NodeResult(
            output={"backup_id": str(record.id), "status": record.status, "already_running": False}
        )


@node
class RefreshIntegration(NodeType):
    type = "action.system.refresh_integration"
    category = "action"
    group = "System"
    label = "Refresh integration"
    description = "Checks a music service's health again (as Settings → Integrations → Check does) and returns " \
                  "whether it works."  # fmt: skip
    icon = "refresh-cw"
    emits = ("integration.unavailable",)
    fields = (
        Field("provider", "Service", "text", required=True, placeholder="musicbrainz",
              help="The service's id: musicbrainz, listenbrainz, deezer, spotify, youtube, jamendo, "
                   "internet_archive, soundcloud, tidal, apple_music, feeds, or a module's (mod_…)."),
        Field("fail_if_unhealthy", "Fail when it doesn't work", "boolean", default=False, expressions=False,
              help="Off: the step succeeds with ok = false. On: it fails (follow the error output)."),
    )  # fmt: skip
    produces = (Produced("ok", "boolean", "Works"), Produced("provider", "text", "Service"),
                Produced("name", "text", "Name"), Produced("error", "text", "Problem"),
                Produced("health", "object", "Request health"))  # fmt: skip
    permission = "system.manage"
    idempotent = False  # contacts the service
    lease_s = 120

    def _provider_id(self, config: dict[str, Any]) -> str:
        provider_id = expr.to_text(config.get("provider")).strip()[:64]
        if not provider_id:
            raise StepError("config_invalid", "Choose a service.", retry=False)
        return provider_id

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Check {quote(self._provider_id(config))} again"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.providers.catalog import registry
        from sonara.services import providers

        provider_id = self._provider_id(config)
        try:
            result = providers.check(ctx.db, provider_id)
        except providers.ProviderProblem as exc:
            raise StepError(f"integration_{exc.code}", exc.message,
                            retry=exc.code not in ("disabled", "unknown_provider", "unsupported")) from exc  # fmt: skip
        found = registry.get(provider_id)
        ok = bool(result.get("ok"))
        error = result.get("error") or (None if ok else "It doesn't answer as expected.")
        if not ok and config.get("fail_if_unhealthy"):
            raise StepError("integration_unavailable", f"{found.name if found else provider_id}: {error}")
        return NodeResult(output={"ok": ok, "provider": provider_id, "name": found.name if found else provider_id,
                                  "error": error, "health": result.get("health") or {}})  # fmt: skip


SUBJECTS = (
    Option("track", "This track (Sonara's recommendations and mixes)"),
    Option("artist", "The track's artist (Discover)"),
    Option("genre", "The track's main genre (Discover)"),
    Option("artist_name", "An artist by name (Discover)"),
    Option("genre_name", "A genre by name (Discover)"),
)
FEEDBACK = (Option("less", "Less like this"), Option("more", "More like this"), Option("hide", "Hide"))


@node
class DiscoveryFeedback(NodeType):
    type = "action.system.discovery_feedback"
    category = "action"
    group = "System"
    label = "Discovery feedback"
    description = "Less (or more) like this: hides a track from Sonara's own recommendations and mixes, or tunes " \
                  "Discover for an artist or genre, like the More/Less like this buttons."  # fmt: skip
    icon = "thumbs-down"
    emits = ("track.disliked",)  # "hide" and "less" on a track are a dislike
    fields = (
        Field("subject", "About", "select", default="track", options=SUBJECTS, expressions=False),
        Field("feedback", "Feedback", "select", default="less", options=FEEDBACK, expressions=False,
              help="For a track, less and hide both stop it being recommended."),
        Field("track_id", "Track", "track", default="{{trigger.track.id}}"),
        Field("name", "Artist or genre name", "template", help="For “by name” only."),
        AS_USER,
    )  # fmt: skip
    produces = (Produced("subject", "text", "About"), Produced("key", "text", "Track id, artist or genre"),
                Produced("feedback", "text", "Feedback"))  # fmt: skip
    permission = "library.stream"
    idempotent = True  # stored in the step's own transaction

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        problems = check_person(config, scope)
        if config.get("subject", "track") == "track" and config.get("feedback") == "more":
            problems.append(("feedback", "A track can only be recommended less (or hidden)."))
        if config.get("subject") in ("artist_name", "genre_name") and not config.get("name"):
            problems.append(("name", "Enter the artist or genre."))
        return problems

    def _target(self, ctx: RunContext, config: dict[str, Any]) -> tuple[str, str, str | None]:
        """``(subject, key, label)``: a track id, or an artist or genre name for the Discover feedback."""
        subject = str(config.get("subject") or "track")
        if subject in ("artist_name", "genre_name"):
            name = expr.to_text(config.get("name")).strip()[:300]
            if not name:
                raise StepError("config_invalid", "Enter the artist or genre.", retry=False)
            return subject.removesuffix("_name"), name, name
        found = track(ctx, config.get("track_id"))
        if subject == "track":
            return "track", str(found.id), found.title
        if subject == "artist":
            names = [a.name for a in found.primary_artists] or [a.name for a in found.display_artists]
            if not names:
                raise StepError("not_found", "The track has no artist.", retry=False)
            return "artist", names[0], names[0]
        genre = (ctx.entity("track", found.id) or {}).get("genre")
        if not genre:
            raise StepError("not_found", "The track has no genre.", retry=False)
        return "genre", str(genre), str(genre)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        feedback = str(config.get("feedback") or "less")
        try:
            subject, _, label = self._target(ctx, config)
        except StepError:
            subject, label = str(config.get("subject") or "track"), None
        what = quote(label) if label else "it"
        if subject == "track":
            return f"Stop recommending {what}"
        verb = {"more": "Show more like", "less": "Show less like", "hide": "Hide"}.get(feedback, "Tune")
        return f"{verb} the {subject} {what} in Discover"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.discovery import recommend
        from sonara.services.external_discovery import engine

        user = person(ctx, config, permission="library.stream")
        subject, key, label = self._target(ctx, config)
        feedback = str(config.get("feedback") or "less")
        if subject == "track":
            if feedback == "more":
                raise StepError(
                    "config_invalid", "A track can only be recommended less (or hidden).", retry=False
                )
            track_id = as_uuid(key)
            assert track_id is not None
            with service_errors():
                recommend.hide(ctx.db, user, "track", track_id)  # what POST /recommendations/hidden does
            feedback = "hide"
        else:
            with service_errors():
                engine.feedback(ctx.db, user, subject=subject, key=key, action=feedback, label=label)
        return NodeResult(output={"subject": subject, "key": key, "feedback": feedback})
