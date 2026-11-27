"use client";

import { Loader2 } from "lucide-react";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import type { ImportEntry, ImportEntryStatus, ImportState, PlaylistImport } from "@/lib/api/types";
import {
  ENTRY_STATUS_LABELS,
  IMPORT_STATE_LABELS,
  explainFactors,
  scoreTone,
  type MatchThresholds,
  type Tone,
} from "@/lib/imports/match-explain";
import { cn } from "@/lib/utils";

const PILL = "inline-flex shrink-0 items-center gap-1.5 rounded-full border px-2 py-0.5 text-xs font-medium";

export function ImportStateBadge({ state }: { state: ImportState }) {
  const tone =
    state === "ready" ? "border-brand/40 text-brand-text"
    : state === "applied" ? "border-success/40 text-success"
    : state === "failed" ? "border-destructive/40 text-destructive"
    : "border-border text-muted-foreground";
  return (
    <span className={cn(PILL, tone)} data-testid="import-state">
      {(state === "queued" || state === "matching") && <Loader2 className="size-3 animate-spin" aria-hidden />}
      {IMPORT_STATE_LABELS[state] ?? state}
    </span>
  );
}

const STATUS_TONE: Record<ImportEntryStatus, string> = {
  matched: "border-success/40 text-success",
  review: "border-warning/50 text-warning",
  unmatched: "border-border text-muted-foreground",
  rejected: "border-border text-muted-foreground line-through",
  skipped: "border-border text-muted-foreground",
  pending: "border-border text-muted-foreground",
};

export function EntryStatusBadge({ status }: { status: ImportEntryStatus }) {
  return <span className={cn(PILL, STATUS_TONE[status])}>{ENTRY_STATUS_LABELS[status] ?? status}</span>;
}

const TONE_DOT: Record<Tone, string> = {
  good: "bg-success",
  warn: "bg-warning",
  bad: "bg-destructive",
  neutral: "bg-muted-foreground/50",
};

const SCORE_STYLE = {
  high: "bg-success/15 text-success border-success/30",
  medium: "bg-warning/15 text-warning border-warning/30",
  low: "bg-destructive/10 text-destructive border-destructive/30",
  none: "bg-muted text-muted-foreground border-border",
} as const;

/** Match score with a popover explaining the evidence behind it. */
export function ScoreBadge({
  score,
  factors,
  entry,
  thresholds,
  label,
}: {
  score: number | null;
  factors: ImportEntry["factors"];
  entry: Pick<ImportEntry, "album" | "duration_ms">;
  thresholds?: MatchThresholds;
  label?: string;
}) {
  const tone = scoreTone(score, thresholds);
  const explanations = explainFactors(factors ?? {}, { hasAlbum: Boolean(entry.album), hasDuration: Boolean(entry.duration_ms) });
  if (score === null && explanations.length === 0) {
    return <span className={cn(PILL, SCORE_STYLE.none, "font-mono")} aria-label="No score">—</span>;
  }
  return (
    <Popover>
      <PopoverTrigger
        className={cn(PILL, SCORE_STYLE[tone], "font-mono outline-none focus-visible:ring-2 focus-visible:ring-ring")}
        aria-label={`Match score ${score ?? "unknown"}${label ? ` for ${label}` : ""}. Show why.`}
        data-testid="score-badge"
      >
        {score ?? "—"}
      </PopoverTrigger>
      <PopoverContent className="w-72" align="end">
        <div className="grid gap-2">
          <p className="text-sm font-medium">Why this score{score !== null ? ` (${score})` : ""}</p>
          {explanations.length === 0 ? (
            <p className="text-xs text-muted-foreground">No comparable details were available.</p>
          ) : (
            <ul className="grid gap-1.5">
              {explanations.map((e, i) => (
                <li key={`${e.id}-${i}`} className="flex items-start gap-2 text-xs">
                  <span className={cn("mt-1 size-2 shrink-0 rounded-full", TONE_DOT[e.tone])} aria-hidden />
                  <span>
                    <span className="font-medium">{e.label}: </span>
                    <span className="text-muted-foreground">{e.detail}</span>
                  </span>
                </li>
              ))}
            </ul>
          )}
          <p className="border-t pt-2 text-[0.7rem] text-muted-foreground">
            Scores at or above {thresholds?.auto ?? 95} link automatically (exact titles or shared identifiers only); from{" "}
            {thresholds?.review ?? 80} they’re suggested for review.
          </p>
        </div>
      </PopoverContent>
    </Popover>
  );
}

/** Matched / review / unmatched / skipped proportions. */
export function MatchBar({ item, className }: { item: Pick<PlaylistImport, "total" | "matched" | "review" | "unmatched" | "skipped">; className?: string }) {
  const total = Math.max(1, item.total);
  const parts = [
    { value: item.matched, cls: "bg-success" },
    { value: item.review, cls: "bg-warning" },
    { value: item.unmatched, cls: "bg-muted-foreground/40" },
    { value: item.skipped, cls: "bg-border" },
  ];
  return (
    <div className={`flex h-1.5 overflow-hidden rounded-full bg-muted ${className ?? ""}`} aria-hidden>
      {parts.map((p, i) => (p.value > 0 ? <div key={i} className={p.cls} style={{ width: `${(p.value / total) * 100}%` }} /> : null))}
    </div>
  );
}

