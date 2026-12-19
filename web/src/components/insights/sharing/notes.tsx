"use client";

/** Sonara Insights (Phase 43), W5: beside every preview: why something can't be shared, what isn't part of it, and what is in none of its numbers. All of it in the server's sentences. */
import { CircleAlert, EyeOff } from "lucide-react";
import type { LeftOut } from "@/lib/insights/w5/types";

export function Problems({ problems }: { problems: readonly string[] }) {
  if (problems.length === 0) return null;
  return (
    <ul className="grid gap-1.5 rounded-lg border border-destructive/30 bg-destructive/5 p-3 text-sm" aria-label="Why it can’t be shared" data-testid="sharing-problems">
      {problems.map((p) => (
        <li key={p} className="flex items-start gap-2">
          <CircleAlert className="mt-0.5 size-4 shrink-0 text-destructive" aria-hidden />
          <span className="text-pretty">{p}</span>
        </li>
      ))}
    </ul>
  );
}

/** The parts that aren't shared, with the reason of each. */
export function NotPart({ items }: { items: readonly LeftOut[] }) {
  if (items.length === 0) return null;
  return (
    <div className="grid gap-1.5 rounded-lg border p-3 text-sm" data-testid="sharing-left-out">
      <p className="font-medium">{items.length === 1 ? "One part isn’t shared" : `${items.length} parts aren’t shared`}</p>
      <ul className="grid gap-1">
        {items.map((item, at) => (
          <li key={`${item.widget}-${item.code}-${at}`} className="text-pretty">
            <span className="font-medium" dir="auto">
              {item.title || "A part without a title"}
            </span>
            <span className="text-muted-foreground">: {item.message}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** What is in none of the numbers others see: the reason they can differ from one's own pages. */
export function InNoNumber({ hidden }: { hidden: readonly string[] }) {
  if (hidden.length === 0) return null;
  return (
    <details className="text-sm" data-testid="sharing-hidden">
      <summary className="w-fit cursor-pointer rounded-sm text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring">
        <EyeOff className="mr-1.5 inline size-4 align-[-0.2em]" aria-hidden />
        What is in none of these numbers
      </summary>
      <ul className="mt-2 grid list-disc gap-1 pl-6 text-muted-foreground">
        {hidden.map((h) => (
          <li key={h}>{h}</li>
        ))}
      </ul>
      <p className="mt-2 text-xs text-pretty text-muted-foreground">So these numbers can be smaller than those on your own pages. Others aren’t told that something is left out.</p>
    </details>
  );
}
