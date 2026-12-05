"use client";

/**
 * Sonara Quality (Phase 36), QX: one quality history entry (§52.33) as the Upgrade History page and a recording's
 * Quality section show it: what happened, to which recording (its name survives its deletion), the quality before
 * and after, who or what did it, and whether it was verified.
 */
import Link from "next/link";
import { type Tone, ToneBadge } from "@/components/ui/tone-badge";
import { actionLabel, actorLabel, describeChange, type HistoryEntry, type HistoryOutcome, originLabel, OUTCOME_LABELS } from "@/lib/quality/experience";

const GOOD = new Set(["asset_replaced", "asset_attached", "rollback_completed", "backup_verified", "integrity_verified", "upgrade_approved", "fallback_approved", "analysis_completed"]);
const BAD = new Set(["upgrade_failed", "rollback_failed", "backup_failed", "integrity_failed", "analysis_failed"]);

export function entryTone(entry: Pick<HistoryEntry, "action" | "outcome">): Tone {
  if (entry.outcome === "failed" || BAD.has(entry.action)) return "bad";
  if (entry.outcome === "ok" && GOOD.has(entry.action)) return "good";
  return "neutral";
}

function when(iso: string): string {
  return new Date(iso).toLocaleString("en-US", { dateStyle: "medium", timeStyle: "short" });
}

function plain(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value.replace(/_/g, " ") : null;
}

export function HistoryEntryItem({ entry, showRecording = true }: { entry: HistoryEntry; showRecording?: boolean }) {
  const recording = [entry.track_title, entry.artist_name].filter(Boolean).join(" — ");
  const change = describeChange(entry);
  const origin = originLabel(entry.origin);
  const reason = plain(entry.details.reason) ?? plain(entry.details.failure);
  return (
    <li className="grid min-w-0 gap-1 px-4 py-3" data-testid="quality-history-entry" data-action={entry.action}>
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <ToneBadge tone={entryTone(entry)}>{actionLabel(entry.action)}</ToneBadge>
        {entry.outcome !== "ok" && <ToneBadge tone={entry.outcome === "failed" ? "bad" : "neutral"}>{OUTCOME_LABELS[entry.outcome as HistoryOutcome] ?? entry.outcome}</ToneBadge>}
        {entry.verified && <ToneBadge tone="good">Verified</ToneBadge>}
        <time dateTime={entry.created_at} className="text-xs text-muted-foreground">
          {when(entry.created_at)}
        </time>
        {entry.count > 1 && <span className="text-xs text-muted-foreground">{entry.count.toLocaleString("en-US")} recordings</span>}
      </div>
      {showRecording && recording && (
        <p className="min-w-0 break-words">
          {entry.track_id ? (
            <Link href={`/tracks/${entry.track_id}`} className="underline underline-offset-4">
              {recording}
            </Link>
          ) : (
            <>
              {recording} <span className="text-sm text-muted-foreground">(no longer in the library)</span>
            </>
          )}
        </p>
      )}
      {change && <p className="text-sm break-words">{change}</p>}
      <p className="text-sm text-muted-foreground">
        {actorLabel(entry.actor)}
        {origin ? `, through ${origin}` : ""}
        {reason ? ` · ${reason}` : ""}
      </p>
    </li>
  );
}
