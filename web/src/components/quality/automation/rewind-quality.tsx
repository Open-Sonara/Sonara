"use client";

import { AudioWaveform } from "lucide-react";
import Link from "next/link";
import type { RewindReport } from "@/lib/api/types";
import { type QualityInsightCard, qualityInsightsOf, qualityInsightText } from "@/lib/quality/automation";

/**
 * "Sound quality" (§52.41): a Rewind's quality insights, apart from the listening story. Library cards are about the
 * shared library (verified upgrades, restorations, the quality trend); the listening card covers only plays that
 * recorded what was delivered, and the section says when a period has none or only some.
 */
export function RewindQualityInsights({ report }: { report: RewindReport }) {
  const insights = qualityInsightsOf(report);
  if (!insights) return null;
  const items = insights.cards
    .map((card) => ({ card, text: qualityInsightText(card) }))
    .filter((x): x is { card: QualityInsightCard; text: NonNullable<ReturnType<typeof qualityInsightText>> } => x.text !== null);
  const listeningNote = insights.listening.reason;
  if (items.length === 0 && !(insights.listening.total_plays > 0 && listeningNote)) return null;
  return (
    <section aria-labelledby="rewind-quality" className="grid min-w-0 gap-3" data-testid="rewind-quality-insights">
      <div className="grid gap-1">
        <h2 id="rewind-quality" className="flex items-center gap-2 text-lg font-semibold tracking-tight">
          <AudioWaveform className="size-5 text-muted-foreground" aria-hidden /> Sound quality
        </h2>
        <p className="text-sm text-muted-foreground">
          The library’s quality changes and the quality of what you played. Share cards leave them out unless you add them.{" "}
          <Link href="/rewind#rewind-settings-title" className="underline underline-offset-2">
            Choose which to show
          </Link>
          .
        </p>
      </div>
      {items.length > 0 && (
        <ul className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-3">
          {items.map(({ card, text }) => (
            <li key={card.type} className="grid min-w-0 gap-1 rounded-2xl border bg-card p-4" data-testid={`rewind-quality-card-${card.type}`}>
              <span className="text-sm text-muted-foreground">{text.title}</span>
              <span className="text-xl font-semibold break-words">{text.value}</span>
              {text.detail && <span className="text-sm text-muted-foreground break-words">{text.detail}</span>}
            </li>
          ))}
        </ul>
      )}
      {insights.listening.total_plays > 0 && listeningNote && (
        <p className="text-sm text-muted-foreground" data-testid="rewind-quality-listening-note">
          {listeningNote}
        </p>
      )}
    </section>
  );
}
