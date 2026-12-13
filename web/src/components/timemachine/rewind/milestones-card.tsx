"use client";

/**
 * Sonara Time Machine (Phase 41), W2: Rewind's "Milestones" card (the stored milestones inside a report's period), for
 * Rewind's own pages and Historical Rewind. Not part of the story's slides: shown below it. Reports stored before
 * 1.13.0's integration may carry the older card shape (`{ items: [{ id, kind, label, date, precision }], count }`);
 * both are read.
 */
import Link from "next/link";
import type { RewindReport } from "@/lib/api/types";
import { countLabel, formatDay } from "@/lib/timemachine/format";
import { milestoneDetail, milestoneHeading, milestoneSource, milestoneWhen, type Milestone } from "@/lib/timemachine/milestones";
import { timeMachinePageBuilt } from "@/lib/timemachine/nav";

interface OldEntry {
  id: string;
  kind: string;
  label: string | null;
  date: string;
  precision: string;
}

type Entry = Milestone | OldEntry;

interface AnyMilestonesCard {
  type: "milestones";
  title?: string;
  items?: Entry[];
  first_artists?: number;
  first_genres?: number;
  note?: string;
  count?: number;
}

/** The report's milestones card, when it has one. */
export function milestonesCard(report: Pick<RewindReport, "cards"> | null | undefined): AnyMilestonesCard | null {
  const card = (report?.cards ?? []).find((c) => (c as { type?: string }).type === "milestones");
  return card ? (card as unknown as AnyMilestonesCard) : null;
}

function isNew(entry: Entry): entry is Milestone {
  return "day" in entry && typeof (entry as Milestone).day === "string";
}

export function MilestonesCard({ report }: { report: Pick<RewindReport, "cards"> }) {
  const card = milestonesCard(report);
  const items = card?.items ?? [];
  if (!card || (items.length === 0 && !card.first_artists && !card.first_genres)) return null;
  const extra = [card.first_artists ? countLabel(card.first_artists, "artist") + " first listened to" : null, card.first_genres ? countLabel(card.first_genres, "genre") + " first listened to" : null].filter(Boolean);
  return (
    <section className="grid min-w-0 gap-3 rounded-2xl border bg-card p-4" aria-labelledby="rewind-milestones-title" data-testid="rewind-milestones">
      <h3 id="rewind-milestones-title" className="text-base font-semibold tracking-tight">
        {card.title || "Milestones"}
      </h3>
      {items.length > 0 && (
        <ul className="grid gap-2">
          {items.map((m) =>
            isNew(m) ? (
              <li key={m.id} className="grid gap-0.5 text-sm">
                <span className="font-medium">{milestoneHeading(m)}</span>
                <span className="text-xs text-muted-foreground">{[milestoneWhen(m), milestoneDetail(m), milestoneSource(m)].filter(Boolean).join(" · ")}</span>
              </li>
            ) : (
              <li key={m.id} className="grid gap-0.5 text-sm">
                <span className="font-medium">{m.label || m.kind.replace(/_/g, " ")}</span>
                <span className="text-xs text-muted-foreground">{formatDay(m.date.slice(0, 10), "long")}</span>
              </li>
            ),
          )}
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
