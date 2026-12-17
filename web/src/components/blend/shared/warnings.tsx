/**
 * Sonara Blend (Phase 42): the API's warnings (`{ code, message }`, `registry.WARNINGS` on the server) as short notes, in
 * the API's words, each code once however many answers carry it (a playlist's, its list's and a job's together).
 */
import { Info } from "lucide-react";
import type { BlendWarning } from "@/lib/blend/types";
import { cn } from "@/lib/utils";

/** The warnings of several answers, each code once, in the order first given; `omit` leaves codes out. */
export function uniqueWarnings(warnings: ReadonlyArray<BlendWarning | null | undefined>, omit: readonly string[] = []): BlendWarning[] {
  const seen = new Set<string>(omit);
  const out: BlendWarning[] = [];
  for (const warning of warnings) {
    if (!warning?.message || seen.has(warning.code)) continue;
    seen.add(warning.code);
    out.push(warning);
  }
  return out;
}

export interface BlendWarningsProps {
  /** Every warning that applies (concatenate the answers' lists); repeated codes are shown once. */
  warnings: ReadonlyArray<BlendWarning | null | undefined>;
  /** Codes said elsewhere on the page (e.g. `restricted_hidden` next to a list that counts hidden tracks). */
  omit?: readonly string[];
  /** The list's accessible name (default "Notes"). */
  label?: string;
  className?: string;
}

export function BlendWarnings({ warnings, omit, label = "Notes", className }: BlendWarningsProps) {
  const shown = uniqueWarnings(warnings, omit);
  if (shown.length === 0) return null;
  return (
    <ul aria-label={label} className={cn("grid gap-1.5", className)} data-testid="blend-warnings">
      {shown.map((w) => (
        <li key={w.code} className="flex items-start gap-2 text-sm text-muted-foreground text-pretty" data-code={w.code}>
          <Info className="mt-0.5 size-4 shrink-0" aria-hidden /> {w.message}
        </li>
      ))}
    </ul>
  );
}
