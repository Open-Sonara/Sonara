"use client";

/**
 * Sonara Time Machine (Phase 41), W3: a short ranked list of shares of plays (top artists, genres, release decades):
 * each row says its name and percentage in text, with a thin bar beside it for the eye. The bars are decoration; the
 * text is the data, so screen readers and the table-minded read the same list.
 */
import { cn } from "@/lib/utils";

export interface ShareBarItem {
  key: string;
  label: string;
  share: number;
  /** A second line ("42 plays"). */
  detail?: string | null;
}

function percentText(share: number): string {
  const p = share * 100;
  if (p > 0 && p < 1) return "<1%";
  return `${Math.round(p)}%`;
}

export function ShareBars({ items, label, className, testId }: { items: ShareBarItem[]; label: string; className?: string; testId?: string }) {
  if (items.length === 0) return null;
  const max = Math.max(...items.map((i) => i.share), 0.0001);
  return (
    <ol className={cn("grid gap-2", className)} aria-label={label} data-testid={testId}>
      {items.map((item) => (
        <li key={item.key} className="grid min-w-0 gap-1">
          <div className="flex min-w-0 items-baseline justify-between gap-3 text-sm">
            <span className="min-w-0 truncate">{item.label}</span>
            <span className="shrink-0 tabular-nums text-muted-foreground">{percentText(item.share)}</span>
          </div>
          <div className="h-1.5 rounded-full bg-muted" aria-hidden>
            <div className="h-1.5 rounded-full bg-chart" style={{ width: `${Math.max(2, (item.share / max) * 100)}%` }} />
          </div>
          {item.detail && <span className="text-xs text-muted-foreground">{item.detail}</span>}
        </li>
      ))}
    </ol>
  );
}
