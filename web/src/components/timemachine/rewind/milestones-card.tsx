"use client";

/**
 * Sonara Time Machine (Phase 41), W2: Rewind's "Milestones" card (the stored milestones inside a report's period), for
 * Rewind's own pages and Historical Rewind. Not part of the story's slides: shown below it. A report has at most one,
 * `{ type: "milestones", title, items, first_artists, first_genres, note }`; each item is a milestone as the
 * milestones list gives it, linked to the library artist, album or track it names.
 */
import Link from "next/link";
import type { RewindReport } from "@/lib/api/types";
import { countLabel } from "@/lib/timemachine/format";
import {
  milestoneDetail,
  milestoneHeading,
  milestoneHref,
  milestoneSource,
  milestoneWhen,
  type MilestonesCard as MilestonesCardData,
} from "@/lib/timemachine/milestones";
import { timeMachinePageBuilt } from "@/lib/timemachine/nav";

/** The report's milestones card, when it has one. */
export function milestonesCard(report: Pick<RewindReport, "cards"> | null | undefined): MilestonesCardData | null {
  const card = (report?.cards ?? []).find((c) => (c as { type?: string }).type === "milestones");
  return card ? (card as unknown as MilestonesCardData) : null;
}

export function MilestonesCard({ report }: { report: Pick<RewindReport, "cards"> }) {
  const card = milestonesCard(report);
  const items = card?.items ?? [];
  if (!card || (items.length === 0 && !card.first_artists && !card.first_genres)) return null;
  const journeys = timeMachinePageBuilt("artists");
  const extra = [
    card.first_artists ? `${countLabel(card.first_artists, "artist")} first listened to` : null,
    card.first_genres ? `${countLabel(card.first_genres, "genre")} first listened to` : null,
  ].filter(Boolean);
  return (
    <section className="grid min-w-0 gap-3 rounded-2xl border bg-card p-4" aria-labelledby="rewind-milestones-title" data-testid="rewind-milestones">
      <h3 id="rewind-milestones-title" className="text-base font-semibold tracking-tight">
        {card.title || "Milestones"}
      </h3>
      {items.length > 0 && (
        <ul className="grid gap-2">
          {items.map((m) => {
            const href = milestoneHref(m, journeys);
            return (
              <li key={m.id} className="grid gap-0.5 text-sm">
                <span className="font-medium">
                  {href ? (
                    <Link href={href} className="underline-offset-4 hover:underline">
                      {milestoneHeading(m)}
                    </Link>
                  ) : (
                    milestoneHeading(m)
                  )}
                </span>
                <span className="text-xs text-muted-foreground">{[milestoneWhen(m), milestoneDetail(m), milestoneSource(m)].filter(Boolean).join(" · ")}</span>
              </li>
            );
          })}
        </ul>
      )}
      {extra.length > 0 && <p className="text-sm">{extra.join(" · ")}.</p>}
      <p className="text-xs text-muted-foreground">
        {card.note || "Milestones are based on the listening history Sonara knows about."}
        {timeMachinePageBuilt("firstListens") && (
          <>
            {" "}
            <Link href="/time-machine/first-listens" className="underline underline-offset-4">
              All your milestones
            </Link>
          </>
        )}
      </p>
    </section>
  );
}
