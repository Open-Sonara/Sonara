"use client";

/**
 * Phase 38: what a period's statistics or Rewind are made of — imported plays, plays without a duration, plays known
 * only to the day, imported play counts without dates, sources left out — from the `coverage` the server sends.
 * Renders nothing when the numbers hold native plays only and nothing is missing.
 */
import { Info } from "lucide-react";
import type { StatsCoverage } from "@/lib/api/types";
import { coverageNotes } from "@/lib/migration/history";
import { cn } from "@/lib/utils";

export function CoverageNote({ coverage, className }: { coverage: StatsCoverage | null | undefined; className?: string }) {
  const notes = coverageNotes(coverage);
  if (!coverage || notes.length === 0) return null;
  return (
    <div role="note" className={cn("flex items-start gap-2.5 rounded-xl bg-muted/60 p-3 text-sm text-muted-foreground", className)} data-testid="stats-coverage">
      <Info className="mt-0.5 size-4 shrink-0" aria-hidden />
      <div className="grid gap-1">
        <p className="font-medium text-foreground">{coverage.incomplete ? "These numbers are incomplete" : "What these numbers include"}</p>
        <ul className="grid gap-0.5">
          {notes.map((note) => (
            <li key={note}>{note}</li>
          ))}
        </ul>
      </div>
    </div>
  );
}
