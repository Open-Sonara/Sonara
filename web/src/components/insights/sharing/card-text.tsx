"use client";

/**
 * Sonara Insights (Phase 43), W5: what a card says, as text: for a statistic on a profile, and beside a card's picture for
 * everybody who can't see it. The pictures are in the answer as `data:` addresses, so nothing else is loaded.
 */
import { useId, type ReactNode } from "react";
import type { CardContent, CardEntry, CardPictures } from "@/lib/insights/w5/types";
import { cn } from "@/lib/utils";
import { OutsideChart } from "./outside-chart";

function Cover({ entry, pictures, className }: { entry: CardEntry; pictures: CardPictures; className: string }) {
  const src = entry.picture ? pictures[entry.picture] : undefined;
  // eslint-disable-next-line @next/next/no-img-element -- a data: address, there is nothing to load or resize
  return src ? <img src={src} alt="" className={cn("shrink-0 rounded-md object-cover", className)} /> : null;
}

/** A ranking: places, names, values, and how much each is of the first. */
function Entries({ entries, pictures, label }: { entries: CardEntry[]; pictures: CardPictures; label: string }) {
  return (
    <ol className="grid gap-2.5" aria-label={label}>
      {entries.map((entry, at) => (
        <li key={at} className="flex min-w-0 items-center gap-3">
          <span className="w-5 shrink-0 text-right text-sm text-muted-foreground tabular-nums" aria-hidden>
            {at + 1}
          </span>
          <Cover entry={entry} pictures={pictures} className="size-10" />
          <div className="grid min-w-0 flex-1 gap-1">
            <div className="flex min-w-0 flex-wrap items-baseline justify-between gap-x-3">
              <p className="min-w-0 text-sm font-medium break-words" dir="auto">
                {entry.title}
                {entry.detail && <span className="block text-xs font-normal text-muted-foreground">{entry.detail}</span>}
              </p>
              <span className="text-xs text-muted-foreground tabular-nums">{entry.value}</span>
            </div>
            {entry.part !== null && (
              <div className="h-1 overflow-hidden rounded-full bg-muted" aria-hidden>
                <div className="h-full rounded-full bg-primary" style={{ width: `${Math.max(2, Math.min(1, entry.part) * 100)}%` }} />
              </div>
            )}
          </div>
        </li>
      ))}
    </ol>
  );
}

/** `heading`: the level of the card's heading; null when something around it says it already. */
export function CardText({ content, pictures, heading = 3, className, after }: { content: CardContent; pictures: CardPictures; heading?: 2 | 3 | 4 | null; className?: string; after?: ReactNode }) {
  const id = useId();
  const Heading = `h${heading ?? 3}` as "h3";
  const { lead, number, chart } = content;
  return (
    <section className={cn("grid min-w-0 content-start gap-4", className)} aria-labelledby={heading ? id : undefined} data-testid="card-text">
      {heading && (
        <div className="grid gap-0.5">
          <Heading id={id} className="text-base font-semibold break-words">
            {content.heading}
          </Heading>
          {content.period && <p className="text-sm text-muted-foreground">{content.period}</p>}
        </div>
      )}
      {lead && (
        <div className="flex min-w-0 items-center gap-4">
          <Cover entry={lead} pictures={pictures} className="size-20" />
          <div className="min-w-0">
            <p className="text-lg leading-snug font-semibold break-words" dir="auto">
              {lead.title}
            </p>
            {lead.detail && (
              <p className="text-sm break-words text-muted-foreground" dir="auto">
                {lead.detail}
              </p>
            )}
            {lead.value && <p className="text-sm tabular-nums">{lead.value}</p>}
          </div>
        </div>
      )}
      {number && (
        <p className="grid">
          <span className="text-3xl leading-tight font-semibold tracking-tight break-words tabular-nums">{number.value}</span>
          <span className="text-sm text-muted-foreground">{number.label}</span>
        </p>
      )}
      {content.entries.length > 0 && <Entries entries={content.entries} pictures={pictures} label={content.heading} />}
      {content.facts.length > 0 && (
        <dl className="flex flex-wrap gap-x-8 gap-y-3">
          {content.facts.map((fact, at) => (
            <div key={at} className="flex min-w-0 flex-col-reverse">
              <dt className="text-xs text-muted-foreground">{fact.label}</dt>
              <dd className="text-sm font-medium break-words tabular-nums">{fact.value}</dd>
            </div>
          ))}
        </dl>
      )}
      {chart && <OutsideChart chart={chart} title={chart.title || content.heading} headingLevel={null} bare />}
      {content.notes.length > 0 && (
        <ul className="grid gap-1 text-xs text-muted-foreground">
          {content.notes.map((note) => (
            <li key={note}>{note}</li>
          ))}
        </ul>
      )}
      {after}
    </section>
  );
}

/** One sentence for a picture's `alt`: what the card is about and its first facts. The rest is in `CardText` beside it. */
export function cardAlt(content: CardContent): string {
  const said = content.lead ? [content.lead.title, content.lead.detail, content.lead.value] : content.number ? [`${content.number.value} ${content.number.label}`] : content.entries.slice(0, 3).map((e) => e.title);
  return [`${content.heading}${content.period ? `, ${content.period}` : ""}`, said.filter(Boolean).join(", ")].filter(Boolean).join(": ");
}
