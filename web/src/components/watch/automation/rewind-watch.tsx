"use client";

/**
 * Sonara Watch (Phase 37), WP: a Rewind's Watch insights (§53.42): what Watch discovered, what was acquired and what
 * you then listened to, kept in three groups that are never mixed. Only from verified timestamps and your own
 * listening; only you see them, and share cards leave them out.
 */
import { Radar } from "lucide-react";
import Link from "next/link";
import type { RewindReport } from "@/lib/api/types";
import { type WatchInsight, type WatchInsightSection, watchInsightSections, watchInsightText, WATCH_SECTION_LABELS } from "@/lib/watch/automation";

export function RewindWatchInsights({ report }: { report: RewindReport }) {
  const sections = watchInsightSections((report as RewindReport & { watch_insights?: unknown }).watch_insights);
  const groups = (Object.keys(sections) as WatchInsightSection[])
    .map((section) => ({
      section,
      items: sections[section]
        .map((card) => ({ card, text: watchInsightText(card) }))
        .filter((x): x is { card: WatchInsight; text: NonNullable<ReturnType<typeof watchInsightText>> } => x.text !== null),
    }))
    .filter((g) => g.items.length > 0);
  if (groups.length === 0) return null;
  return (
    <section aria-labelledby="rewind-watch" className="grid min-w-0 gap-3" data-testid="rewind-watch-insights">
      <div className="grid gap-1">
        <h2 id="rewind-watch" className="flex items-center gap-2 text-lg font-semibold tracking-tight">
          <Radar className="size-5 text-muted-foreground" aria-hidden /> What Sonara Watch found for you
        </h2>
        <p className="text-sm text-muted-foreground">
          From what you follow and monitor. Only you see these; share cards leave them out.{" "}
          <Link href="/rewind#rewind-settings-title" className="underline underline-offset-2">
            Choose which to show
          </Link>
          .
        </p>
      </div>
      {groups.map(({ section, items }) => (
        <div key={section} className="grid gap-2" data-testid={`rewind-watch-${section}`}>
          <h3 className="text-sm font-semibold text-muted-foreground">{WATCH_SECTION_LABELS[section]}</h3>
          <ul className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-3">
            {items.map(({ card, text }) => (
              <li key={card.type} className="grid min-w-0 gap-1 rounded-2xl border bg-card p-4" data-testid={`rewind-insight-card-${card.type}`}>
                <span className="text-sm text-muted-foreground">{text.title}</span>
                <span className="text-xl font-semibold break-words">{text.value}</span>
                {text.detail && <span className="text-sm text-muted-foreground break-words">{text.detail}</span>}
              </li>
            ))}
          </ul>
        </div>
      ))}
    </section>
  );
}
