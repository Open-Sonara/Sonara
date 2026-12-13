/**
 * Sonara Time Machine (Phase 41): the frame every Overview panel uses (a titled section), so the panels of the three
 * web areas look alike. W1 owns the Overview's look and may restyle it here; W2 and W3 use it as it is.
 */
import type { ReactNode } from "react";
import { cn } from "@/lib/utils";

export function Panel({ title, action, children, testId, className }: { title: string; action?: ReactNode; children: ReactNode; testId: string; className?: string }) {
  const id = `${testId}-title`;
  return (
    <section aria-labelledby={id} className={cn("grid min-w-0 gap-3 rounded-2xl border bg-card p-4", className)} data-testid={testId}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 id={id} className="text-base font-semibold tracking-tight">
          {title}
        </h3>
        {action}
      </div>
      {children}
    </section>
  );
}
