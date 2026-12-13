"use client";

/**
 * Sonara Time Machine (Phase 41): how much of a period Sonara knows, wherever data is shown. Takes a coverage object
 * as the API sends it (a period's `coverage`, a snapshot's `coverage`, a comparison side's) and/or an answer's
 * `warnings`, and says it in plain words: the state (covered, partly covered, imported totals only, no listening
 * history, left out), how many days are covered, the sources, and each warning with the API's message (paused
 * history, imported history left out, unknown durations…). `compact` is one line with the details behind a
 * disclosure; `expanded` shows everything.
 */
import { ToneBadge, type Tone } from "@/components/ui/tone-badge";
import { COVERAGE_STATE_LABELS, COVERAGE_STATE_TEXT, coveredDaysText, isCoverageState, listText, mergeWarnings } from "@/lib/timemachine/coverage";
import { countLabel } from "@/lib/timemachine/format";
import type { CoverageState, TimeMachineWarning } from "@/lib/timemachine/types";
import { cn } from "@/lib/utils";

/** Any coverage the API sends: every field optional, so a period's, a snapshot's or a comparison side's fits. */
export interface CoverageLike {
  state?: CoverageState | string | null;
  warnings?: readonly TimeMachineWarning[] | null;
  covered_days?: number | null;
  days?: number | null;
  sources?: readonly { key: string; name: string | null; plays: number }[] | null;
}

export interface CoverageNoteProps {
  coverage?: CoverageLike | null;
  /** More warnings (the answer's own `warnings`); each code is shown once. */
  warnings?: readonly TimeMachineWarning[] | null;
  variant?: "compact" | "expanded";
  /** The period's name, said before the state in the expanded form ("Summer 2019"). */
  label?: string;
  className?: string;
  testId?: string;
}

const TONES: Record<CoverageState, Tone> = {
  sufficient: "good",
  partial: "warning",
  aggregate_only: "warning",
  none: "neutral",
  excluded: "neutral",
};

function sourcesText(sources: CoverageLike["sources"]): string | null {
  const named = (sources ?? []).filter((s) => s.plays > 0);
  if (named.length === 0) return null;
  return `From ${listText(named.map((s) => `${s.name ?? "an import that was removed"} (${countLabel(s.plays, "play")})`))}.`;
}

export function CoverageNote({ coverage, warnings, variant = "compact", label, className, testId = "timemachine-coverage-note" }: CoverageNoteProps) {
  const raw = coverage?.state;
  const state = isCoverageState(raw) ? raw : null;
  const all = mergeWarnings(coverage?.warnings, warnings);
  if (!state && all.length === 0) return null;
  const days = coveredDaysText(coverage?.covered_days, coverage?.days);
  const sources = sourcesText(coverage?.sources);
  const chip = state && (
    <ToneBadge tone={TONES[state]} className="shrink-0">
      {COVERAGE_STATE_LABELS[state]}
    </ToneBadge>
  );
  const warningList = all.length > 0 && (
    <ul className="grid list-disc gap-1 pl-5" aria-label="What may be incomplete">
      {all.map((w) => (
        <li key={w.code} data-code={w.code}>
          {w.message}
        </li>
      ))}
    </ul>
  );

  if (variant === "expanded") {
    return (
      <div className={cn("grid gap-1.5 rounded-xl border bg-muted/30 p-3 text-sm", className)} data-testid={testId} data-state={state ?? undefined}>
        {state && (
          <p className="flex flex-wrap items-center gap-x-2 gap-y-1">
            {chip}
            <span>
              {label && <span className="font-medium">{label}: </span>}
              {COVERAGE_STATE_TEXT[state]}
            </span>
          </p>
        )}
        {(days || sources) && <p className="text-muted-foreground">{[days, sources].filter(Boolean).join(" ")}</p>}
        {warningList && <div className="text-muted-foreground">{warningList}</div>}
      </div>
    );
  }

  // Compact: the state, and (when there's more to say) a disclosure with the sentence, the days and the warnings.
  const more = all.length > 0 || (state !== null && state !== "sufficient") || days !== null;
  return (
    <div className={cn("flex min-w-0 flex-wrap items-start gap-x-2 gap-y-1 text-xs", className)} data-testid={testId} data-state={state ?? undefined}>
      {chip}
      {more && (
        <details className="min-w-0 text-muted-foreground">
          <summary className="inline-flex min-h-6 cursor-pointer items-center rounded-sm underline-offset-4 outline-none hover:text-foreground hover:underline focus-visible:ring-2 focus-visible:ring-ring">
            {all.length > 0 ? `${countLabel(all.length, "note")} about this data` : "About this data"}
          </summary>
          <div className="mt-1 grid gap-1">
            {state && <p>{COVERAGE_STATE_TEXT[state]}</p>}
            {(days || sources) && <p>{[days, sources].filter(Boolean).join(" ")}</p>}
            {warningList}
          </div>
        </details>
      )}
    </div>
  );
}
