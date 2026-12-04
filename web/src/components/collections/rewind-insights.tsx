"use client";

import { LibraryBig } from "lucide-react";
import Link from "next/link";
import type { RewindReport } from "@/lib/api/types";
import { insightText, type CollectionInsight } from "@/lib/collections/insights";

/** A Rewind report's collection insights (Phase 35), or none (older reports and people who don't use Collections). */
export function collectionInsights(report: RewindReport): CollectionInsight[] {
  const raw = (report as RewindReport & { collection_insights?: unknown }).collection_insights;
  return Array.isArray(raw) ? (raw as CollectionInsight[]).filter((c) => c && typeof c.type === "string") : [];
}

/**
 * "What you collected": a Rewind's collection insights, apart from the listening story (§51.38). They count what you
 * completed collecting, never what you listened to, and only you see them.
 */
export function RewindCollectionInsights({ report }: { report: RewindReport }) {
  const items = collectionInsights(report)
    .map((card) => ({ card, text: insightText(card) }))
    .filter((x): x is { card: CollectionInsight; text: NonNullable<ReturnType<typeof insightText>> } => x.text !== null);
  if (items.length === 0) return null;
  return (
    <section aria-labelledby="rewind-collected" className="grid min-w-0 gap-3" data-testid="rewind-collection-insights">
      <div className="grid gap-1">
        <h2 id="rewind-collected" className="flex items-center gap-2 text-lg font-semibold tracking-tight">
          <LibraryBig className="size-5 text-muted-foreground" aria-hidden /> What you collected
        </h2>
        <p className="text-sm text-muted-foreground">
          From your collections, not your listening. Only you see these; share cards leave them out unless you add them.{" "}
          <Link href="/rewind#rewind-settings-title" className="underline underline-offset-2">
            Choose which to show
          </Link>
          .
        </p>
      </div>
      <ul className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-3">
        {items.map(({ card, text }) => (
          <li key={card.type} className="grid min-w-0 gap-1 rounded-2xl border bg-card p-4" data-testid={`rewind-insight-card-${card.type}`}>
            <span className="text-sm text-muted-foreground">{text.title}</span>
            <span className="text-xl font-semibold break-words">{text.value}</span>
            {text.detail && <span className="text-sm text-muted-foreground break-words">{text.detail}</span>}
          </li>
        ))}
      </ul>
    </section>
  );
}
