/**
 * Sonara Time Machine (Phase 41): the frame every Overview panel uses (a titled section), so the panels of the three
 * web areas look alike. W1 owns the Overview's look and may restyle it here; W2 and W3 use it as it is.
 *
 * Time Machine looks back, so its panels are quieter than the rest of Sonara: a muted surface instead of a card, a
 * hairline border, no shadow, and a small accent rule beside the title. Only theme tokens are used, so every theme
 * (and its contrast) carries over.
 */
import type { ReactNode } from "react";
import { cn } from "@/lib/utils";

export function Panel({ title, action, children, testId, className }: { title: string; action?: ReactNode; children: ReactNode; testId: string; className?: string }) {
  const id = `${testId}-title`;
  return (
    <section aria-labelledby={id} className={cn("grid min-w-0 gap-3 rounded-2xl border border-border/70 bg-muted/30 p-4 sm:p-5", className)} data-testid={testId}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 id={id} className="flex items-center gap-2 text-base font-semibold tracking-tight">
          <span aria-hidden className="h-4 w-1 shrink-0 rounded-full bg-chart/60" />
          {title}
        </h3>
        {action}
      </div>
      {children}
    </section>
  );
}
