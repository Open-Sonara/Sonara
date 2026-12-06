"""Quality profile translation (builder MC; decisions §12, spec §54.29): ``QualityProfileRecord`` s → Sonara Quality
profiles via the portable importer (system scope for ``migration.manage``: MX30), ``needs_review``, safe replacement
and verified backups on, destructive replacement never inferred; incompatible rules → review items. Quality analysis of
imported media is requested in bounded batches after the job. MC registers ``quality_profiles``.

What a record's ``raw`` may be:

* a Sonara portable quality profile (``"format": "sonara.quality_profile"``, from a Sonara bundle): imported as is
  (with the migration's safe defaults);
* a Lidarr quality profile (``items`` lowest quality first, groups allowed, ``cutoff``, ``upgradeAllowed``,
  ``formatItems``): translated into tiers. Allowed qualities at or above the cutoff become the **preferred** tier; the
  allowed ones below it (Lidarr upgrades them) a **temporary** fallback, and when upgrades are off everything allowed
  is preferred; qualities not allowed become a **rejected** tier. FLAC/ALAC (16-bit) and their 24-bit variants keep
  their bit depth, ``MP3-320``-style qualities become a bitrate floor per codec (the lowest allowed in the tier).
  What Sonara can't express is never approximated: VBR presets, Vorbis quality levels, "Unknown" and custom format
  scores become ``unsupported_quality_rule`` review items quoting the source's rule.

Format labels never establish verified quality (MX46): nothing here writes analysis results or quality statuses, and
a translated rule never claims verification; Sonara Quality's analysis decides. Every migrated profile starts with
upgrade monitoring off, approval required for improvements, replacement with a backup (never without one) and protected
backups, until a person reviews it.
"""

from __future__ import annotations

import re
import uuid
from typing import Any

from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, SonaraError
from sonara.core.timeutil import utcnow
from sonara.models import AudioFile, MigrationJob, MigrationJournalEntry, QualityProfile, User
from sonara.services.migrate import mappings, reviews
from sonara.services.migrate.engine import BatchResult, PreviewContext, StageContext

MAX_BATCH = 1000
MAX_FILES_PER_CALL = 50_000  # files queued per request (more: ask again, it continues where it stopped)
LOSSLESS = {"flac": "flac", "alac": "alac", "wav": "pcm", "ape": "ape", "wavpack": "wavpack", "wv": "wavpack",
            "aiff": "pcm", "dsd": "dsd"}  # fmt: skip
LOSSY = {"mp3": "mp3", "aac": "aac", "wma": "wma", "opus": "opus", "vorbis": "vorbis", "ogg": "vorbis"}
_BITRATE = re.compile(r"^(mp3|aac|opus|wma)[\s-]+0*(\d{1,4})(?:\s*kbps)?$")
_VBR = re.compile(r"(?:^|[\s-])vbr(?:[\s-]|$)|-v\d$")
_VORBIS_Q = re.compile(r"^(?:ogg\s+)?vorbis\s+q\d+$")
REVIEW_ACTIONS = ["confirm", "dismiss", "defer"]


# --- translation --------------------------------------------------------------------------------------------------


def _quality(name: str) -> tuple[str, int | None, int | None] | str:
    """(codec family, bitrate floor, bit depth) for a Lidarr quality name, or why Sonara can't express it."""
    key = name.strip().lower()
    if key in ("unknown", ""):
        return (
            "files of unknown quality: Sonara judges files by their measured audio, so no rule matches them"
        )
    if _VBR.search(key):
        return ("a VBR preset without a fixed bitrate: Sonara compares bitrates, so give this codec a minimum bitrate "
                "instead")  # fmt: skip
    if _VORBIS_Q.match(key):
        return "a Vorbis quality level: give Vorbis a minimum bitrate instead"
    depth = 24 if "24bit" in key.replace(" ", "") or "24-bit" in key else None
    base = key.replace("24bit", "").replace("24-bit", "").replace(" ", "")
    if base in LOSSLESS:
        family = LOSSLESS[base]
        return family, None, (depth or (16 if family in ("flac", "alac") else None))
    found = _BITRATE.match(key)
    if found:
        kbps = int(found.group(2))
        return LOSSY[found.group(1)], (kbps if 8 <= kbps <= 2000 else None), None
    if base in LOSSY:
        return LOSSY[base], None, None
    return f"a quality Sonara doesn't know ({name.strip()[:60]})"


def _entries(raw: dict[str, Any]) -> list[dict[str, Any]]:
    """Lidarr's items flattened, lowest first: ``{rank, name, allowed, ids}`` (a group's members share its rank)."""
    out: list[dict[str, Any]] = []
    for rank, item in enumerate(raw.get("items") or []):
        if not isinstance(item, dict):
            continue
        allowed = bool(item.get("allowed"))
        members = item.get("items") or []
        if members:
            for member in members:
                quality = (member or {}).get("quality") or {}
                out.append({"rank": rank, "name": str(quality.get("name") or member.get("name") or ""),
                            "allowed": allowed and bool(member.get("allowed", True)),
                            "ids": {item.get("id"), quality.get("id")}})  # fmt: skip
        else:
            quality = item.get("quality") or {}
            out.append({"rank": rank, "name": str(quality.get("name") or item.get("name") or ""),
                        "allowed": allowed, "ids": {item.get("id"), quality.get("id")}})  # fmt: skip
    return out


def _rules(
    mapped: list[tuple[str, int | None, int | None]], *, floors_too: bool = True
) -> list[dict[str, Any]]:
    """Sonara rules for a tier's qualities: lossless by bit depth, lossy with a floor per codec (not for a rejected
    tier: tiers are tried in order, so what the better tiers don't take lands there whatever its bitrate)."""
    from sonara.services.quality import tiers

    by_depth: dict[str, set[int | None]] = {}
    floors: dict[str, int | None] = {}
    for family, bitrate, depth in mapped:
        if family in tiers.LOSSLESS_FAMILIES:
            by_depth.setdefault(family, set()).add(depth)
        else:
            current = floors.get(family, bitrate)
            floors[family] = None if current is None or bitrate is None else min(current, bitrate)
    groups: dict[int | None, list[str]] = {}
    for family, depths in by_depth.items():
        depth = depths.pop() if len(depths) == 1 else None  # 16- and 24-bit allowed: any depth
        groups.setdefault(depth, []).append(family)
    rules: list[dict[str, Any]] = []
    for depth, families in sorted(groups.items(), key=lambda kv: -(kv[0] or 99)):
        rule: dict[str, Any] = {"codecs": families, "lossless": True}
        if depth == 16:
            rule["max_bit_depth"] = 16
        elif depth == 24:
            rule["min_bit_depth"] = 24
        rules.append(rule)
    if floors:
        rule = {"codecs": list(floors), "lossless": False}
        limits = {codec: floor for codec, floor in floors.items() if floor is not None}
        if limits and floors_too:
            rule["min_bitrate_kbps"] = limits
        rules.append(rule)
    return rules


def translate_lidarr(raw: dict[str, Any], upgrade_allowed: bool | None = None
                     ) -> tuple[dict[str, Any] | None, list[dict[str, str]], list[str]]:  # fmt: skip
    """(settings or None, the rules Sonara can't express, notes) for a Lidarr quality profile."""
    entries = _entries(raw)
    problems: list[dict[str, str]] = []
    notes: list[str] = []
    upgrades = bool(raw.get("upgradeAllowed")) if upgrade_allowed is None else bool(upgrade_allowed)
    cutoff = raw.get("cutoff")
    cutoff_rank = next((e["rank"] for e in entries if cutoff is not None and cutoff in e["ids"]), None)
    tiers_out: dict[str, list[tuple[str, int | None, int | None]]] = {
        "preferred": [],
        "temporary": [],
        "rejected": [],
    }
    for entry in entries:
        found = _quality(entry["name"])
        if isinstance(found, str):
            if entry["allowed"]:
                problems.append({"rule": f"Allowed quality “{entry['name'] or 'Unknown'}”", "reason": found})
            continue
        if not entry["allowed"]:
            tiers_out["rejected"].append(found)
        elif upgrades and cutoff_rank is not None and entry["rank"] < cutoff_rank:
            tiers_out["temporary"].append(found)
        else:
            tiers_out["preferred"].append(found)
    scores = [f for f in raw.get("formatItems") or [] if isinstance(f, dict) and f.get("score")]
    if scores or raw.get("minFormatScore") or raw.get("cutoffFormatScore"):
        names = ", ".join(f"{f.get('name') or f.get('format')} ({f.get('score')})" for f in scores[:10])
        problems.append({"rule": "Custom format scores" + (f": {names}" if names else "")
                                 + f"; minimum {raw.get('minFormatScore') or 0}, cutoff "
                                   f"{raw.get('cutoffFormatScore') or 0}",
                         "reason": "Sonara judges quality by measured audio, not by release names or format scores; "
                                   "nothing was translated from them."})  # fmt: skip
    if not tiers_out["preferred"] and tiers_out["temporary"]:
        tiers_out["preferred"], tiers_out["temporary"] = tiers_out["temporary"], []
    if not tiers_out["preferred"]:
        return (
            None,
            problems or [{"rule": "The profile", "reason": "It allows no quality Sonara can express."}],
            notes,
        )
    labels = {"preferred": "Preferred", "temporary": "Accepted until upgraded", "rejected": "Not allowed"}
    tier_list = [{"key": key, "label": labels[key], "kind": key,
                  "rules": _rules(found, floors_too=key != "rejected")[:8]}
                 for key, found in tiers_out.items() if found]  # fmt: skip
    settings: dict[str, Any] = {
        "tiers": tier_list,
        "fallback": {"mode": "temporary" if tiers_out["temporary"] else "strict"},
        "monitoring": {"enabled": False, "policy": "until_preferred", "target_tier": "preferred"},
        "improvement": {"require_approval": True, "integrity": True, "compatibility": True},
        "replacement": "replace_with_backup",
        "retention": {"protection": "protected"},
    }
    if tiers_out["temporary"]:
        settings["fallback"]["minimum_tier"] = "temporary"
    if upgrades:
        notes.append("Upgrades were on in the source: Sonara's upgrade monitoring stays off until you review the "
                     "profile.")  # fmt: skip
    else:
        notes.append("Upgrades were off in the source: everything it allowed is preferred.")
    return settings, problems, notes


def _safe(settings: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """The migration's safe defaults on any imported profile: no automatic upgrades or replacements without a person,
    backups kept and protected."""
    out = dict(settings)
    changed: list[dict[str, str]] = []
    improvement = dict(out.get("improvement") or {})
    if not improvement.get("require_approval"):
        improvement["require_approval"] = True
        changed.append({"field": "improvement.require_approval",
                        "message": "Improvements wait for approval until you review the profile."})  # fmt: skip
    out["improvement"] = improvement
    if out.get("replacement") in (None, "replace_without_backup"):
        out["replacement"] = "replace_with_backup"
        changed.append({"field": "replacement", "message": "Replaced files are kept as backups."})
    retention = dict(out.get("retention") or {})
    if retention.get("protection") != "protected":
        retention["protection"] = "protected"
        changed.append(
            {"field": "retention.protection", "message": "Backups are protected until you review it."}
        )
    out["retention"] = retention
    monitoring = dict(out.get("monitoring") or {})
    if monitoring.get("enabled"):
        monitoring["enabled"] = False
        changed.append(
            {"field": "monitoring.enabled", "message": "Upgrade monitoring is off until you review it."}
        )
    out["monitoring"] = monitoring
    return out, changed


# --- the writer ---------------------------------------------------------------------------------------------------


def _scope(user: User) -> str:
    return (
        "system"
        if user.has_permission("quality.manage") or user.has_permission("migration.manage")
        else "personal"
    )


def write_profiles(ctx: StageContext, records: list[Any]) -> BatchResult:
    """Import the source's quality profiles for review (see the module docstring)."""
    from sonara.services.quality import profiles

    result = BatchResult()
    db = ctx.db
    user = db.get(User, ctx.job.owner_id) if ctx.job.owner_id else None
    if user is None or not user.is_active:
        for record in records:
            result.fail(
                str(record.source_id), "The migration's owner no longer exists.", "QualityProfileRecord"
            )
        return result
    known = mappings.get_many(db, ctx.source.id, "quality_profile", [str(r.source_id) for r in records])
    for record in records:
        key = str(record.source_id)[:500]
        mapping = known.get(key)
        if mappings.skipped(mapping):
            result.skipped += 1
            continue
        if (
            mapping is not None
            and mapping.dest_id is not None
            and db.get(QualityProfile, mapping.dest_id) is not None
        ):
            result.matched += 1
            continue
        raw = dict(record.raw or {})
        problems: list[dict[str, str]] = []
        notes: list[str] = []
        try:
            with db.begin_nested():
                if raw.get("format") == profiles.FORMAT:
                    content = raw
                else:
                    settings, problems, notes = translate_lidarr(raw, record.upgrade_allowed)
                    if settings is None:
                        for problem in problems:
                            _rule_review(ctx, user, record, problem, None)
                        result.review += len(problems)
                        mappings.upsert(db, ctx.source.id, "quality_profile", key, state="review", method="metadata",
                                        details={"name": record.name[:200]}, job_id=ctx.job.id)  # fmt: skip
                        continue
                    content = {"format": profiles.FORMAT, "version": profiles.FORMAT_VERSION,
                               "name": record.name[:100] or "Imported profile",
                               "description": f"Imported from {ctx.source.name}. Review it before relying on it: "
                                              "upgrades and replacements wait for a person until then.",
                               "settings": settings}  # fmt: skip
                profile, review = profiles.import_portable(db, user, content, origin="migration",
                                                           name=record.name[:100] or None, scope=_scope(user))  # fmt: skip
                safe, changed = _safe(profile.settings or {})
                if changed:
                    profile.settings = profiles.validate_settings(safe)
                    db.flush()
                ctx.journal("created", "quality_profiles", profile.id)
                mapping_id = mappings.upsert(db, ctx.source.id, "quality_profile", key, dest_type="quality_profile",
                                             dest_id=profile.id, state="review" if problems else "verified",
                                             method="manual", source_hash=mappings.source_hash(record),
                                             details={"name": record.name[:200], "notes": notes,
                                                      "turned_off": [*review.get("turned_off", []), *changed]},
                                             job_id=ctx.job.id).id  # fmt: skip
                for problem in problems:
                    _rule_review(ctx, user, record, problem, profile, mapping_id)
                result.review += len(problems)
                result.imported += 1
        except SonaraError as exc:
            result.fail(key, exc.message, "QualityProfileRecord")
    return result


def _rule_review(ctx: StageContext, user: User, record: Any, problem: dict[str, str],
                 profile: QualityProfile | None, mapping_id: uuid.UUID | None = None) -> None:  # fmt: skip
    rule = problem["rule"][:300]
    reviews.add(ctx.db, job=ctx.job, source_id=ctx.source.id, owner_id=user.id, kind="unsupported_quality_rule",
                source_key=f"{record.source_id}:{rule}"[:500], category=ctx.category,
                payload={"profile": record.name[:200], "profile_id": profile.id if profile is not None else None,
                         "rule": rule, "reason": problem["reason"][:500],
                         "message": f"{record.name[:100]}: {rule} — {problem['reason']}"[:900]},
                actions=REVIEW_ACTIONS, mapping_id=mapping_id)  # fmt: skip


def estimate(pctx: PreviewContext) -> Any:
    est = pctx.adapter.estimate(pctx.adapter_ctx, pctx.category, pctx.options)
    if est.records:
        est.warnings.append("Quality profiles are imported for review: upgrade monitoring stays off, improvements "
                            "wait for approval and replaced files are kept as backups. Rules Sonara can't express "
                            "go to the review queue.")  # fmt: skip
    return est


# --- quality analysis of imported media ---------------------------------------------------------------------------


def _scope_clause(db: Session, job: MigrationJob) -> Any:
    """Audio files the job brought in: in the library folders it adopted or linked, or journaled one by one."""
    roots = list(db.scalars(select(MigrationJournalEntry.target_id).where(
        MigrationJournalEntry.job_id == job.id, MigrationJournalEntry.target_table == "library_roots",
        MigrationJournalEntry.op.in_(("created", "linked")), MigrationJournalEntry.revert_state.is_(None))))  # fmt: skip
    files = select(MigrationJournalEntry.target_id).where(
        MigrationJournalEntry.job_id == job.id, MigrationJournalEntry.target_table == "audio_files",
        MigrationJournalEntry.op.in_(("created", "linked", "replaced")),
        MigrationJournalEntry.revert_state.is_(None))  # fmt: skip
    root_ids = []
    for value in roots:
        try:
            root_ids.append(uuid.UUID(str(value)))
        except ValueError:
            continue
    clauses = [cast(AudioFile.id, String).in_(files)]
    if root_ids:
        clauses.append(AudioFile.library_root_id.in_(root_ids))
    return or_(*clauses)


def request_analysis(db: Session, job: MigrationJob, by: User, *, batch: int = 500) -> int:
    """Queue Quality analysis of the job's imported media in bounded batches; returns how many were requested.

    One ``analyze_scan`` quality job per ``batch`` files (at most 1,000: never one job listing every file, MX16),
    through Quality's own queue and limits, files without a current analysis first. At most
    :data:`MAX_FILES_PER_CALL` per call; asking again continues after the last file queued (kept on the job)."""
    from sonara.models import AudioAnalysisResult
    from sonara.services.migrate import engine
    from sonara.services.quality import analysis, decoding

    engine.can_control(by, job)
    if not by.has_permission("quality.use"):
        raise Forbidden(
            "Requesting quality analysis needs quality.use.", details={"missing": ["quality.use"]}
        )
    if job.kind not in ("import", "sync") or job.approved_at is None:
        raise Conflict("Only an approved import or sync has imported media.", details={"reason": "no_media"})
    if not decoding.available():
        raise decoding.FFmpegMissing()
    size = max(1, min(int(batch), MAX_BATCH))
    state = dict((job.intent or {}).get("quality_analysis") or {})
    after = state.get("after")
    query = select(AudioFile.id).where(AudioFile.status == "present", _scope_clause(db, job),
                                       ~select(AudioAnalysisResult.audio_file_id)
                                       .where(AudioAnalysisResult.audio_file_id == AudioFile.id).exists())  # fmt: skip
    requested = 0
    last: uuid.UUID | None = None
    while requested < MAX_FILES_PER_CALL:
        stmt = query
        if after:
            stmt = stmt.where(AudioFile.id > uuid.UUID(str(after)))
        ids = list(db.scalars(stmt.order_by(AudioFile.id).limit(size)))
        if not ids:
            break
        analysis.request(db, by, ids, origin=None)
        requested += len(ids)
        last = ids[-1]
        after = str(last)
    total = int(db.scalar(select(func.count()).select_from(AudioFile).where(AudioFile.status == "present",
                                                                            _scope_clause(db, job))) or 0)  # fmt: skip
    state.update({"after": after, "requested": int(state.get("requested") or 0) + requested,
                  "last_requested_at": utcnow().isoformat(), "files": total})  # fmt: skip
    job.intent = {**(job.intent or {}), "quality_analysis": state}
    db.flush()
    return requested


def _register() -> None:
    from sonara.services.migrate import engine

    engine.register_category("quality_profiles", estimate=estimate, apply=write_profiles, batch_size=50)


_register()


__all__ = ["MAX_BATCH", "request_analysis", "translate_lidarr", "write_profiles"]
