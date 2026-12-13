"use client";

/**
 * Sonara Time Machine (Phase 41), W3: listening eras on one strip from the first known listen to the last. Each era is
 * a link to its page (Tab moves through them in time order); pointing at or focusing one names it below the strip.
 * Kept eras are solid, proposed ones striped, so the difference never rests on colour alone. Eras that overlap go on
 * separate lanes. The list under the strip says the same in text.
 */
import Link from "next/link";
import { useId, useState } from "react";
import { ERA_STATUS_LABELS, eraColor, eraSpan, stripLayout, type Era } from "@/lib/timemachine/eras";
import type { LocalDay } from "@/lib/timemachine/types";

const LANE = 40;
const GAP = 6;

function yearTicks(first: LocalDay, last: LocalDay): { year: number; left: number }[] {
  const a = Number(first.slice(0, 4));
  const b = Number(last.slice(0, 4));
  const t0 = Date.parse(`${first}T00:00:00Z`);
  const t1 = Date.parse(`${last}T00:00:00Z`) + 86_400_000;
  const years = b - a;
  const step = years > 24 ? 5 : years > 12 ? 2 : 1;
  const ticks: { year: number; left: number }[] = [];
  for (let y = a + 1; y <= b; y++) {
    if (y % step !== 0) continue;
    const at = Date.parse(`${y}-01-01T00:00:00Z`);
    ticks.push({ year: y, left: (at - t0) / Math.max(1, t1 - t0) });
  }
  return ticks;
}

export function EraStrip({ eras, first, last }: { eras: Era[]; first: LocalDay; last: LocalDay }) {
  const captionId = useId();
  const [active, setActive] = useState<Era | null>(null);
  if (eras.length === 0) return null;
  const layout = stripLayout(eras, first, last);
  const lanes = Math.max(1, ...layout.map((l) => l.lane + 1));
  const ticks = yearTicks(first, last);
  return (
    <figure className="grid min-w-0 gap-2" aria-labelledby={captionId} data-testid="timemachine-era-strip">
      <figcaption id={captionId} className="text-sm text-muted-foreground">
        Your listening eras from {first.slice(0, 4)} to {last.slice(0, 4)}. Solid: kept. Striped: proposed.
      </figcaption>
      <div className="relative rounded-lg bg-muted" style={{ height: lanes * LANE + (lanes - 1) * GAP }} onMouseLeave={() => setActive(null)}>
        {layout.map(({ era, left, width, lane }) => {
          const color = eraColor(era.id);
          const proposed = era.status === "proposed";
          return (
            <Link
              key={era.id}
              href={`/time-machine/eras/${era.id}`}
              aria-label={`${era.title}, ${eraSpan(era)}, ${ERA_STATUS_LABELS[era.status].toLowerCase()}`}
              className="absolute rounded-[4px] border-2 outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
              style={{
                left: `${left * 100}%`,
                width: `max(6px, calc(${width * 100}% - 2px))`,
                top: lane * (LANE + GAP),
                height: LANE,
                borderColor: color,
                background: proposed ? `repeating-linear-gradient(135deg, ${color} 0 5px, transparent 5px 10px)` : color,
              }}
              onMouseEnter={() => setActive(era)}
              onFocus={() => setActive(era)}
              onBlur={() => setActive(null)}
              data-testid="timemachine-era-segment"
            />
          );
        })}
      </div>
      <div className="relative h-5 text-xs text-muted-foreground tabular-nums" aria-hidden>
        <span className="absolute left-0">{first.slice(0, 4)}</span>
        {ticks
          .filter((t) => t.left > 0.06 && t.left < 0.94)
          .map((t) => (
            <span key={t.year} className="absolute -translate-x-1/2" style={{ left: `${t.left * 100}%` }}>
              {t.year}
            </span>
          ))}
        <span className="absolute right-0">{last.slice(0, 4)}</span>
      </div>
      <p className="min-h-5 text-sm" aria-live="polite">
        {active ? (
          <>
            <span className="font-medium">{active.title}</span> <span className="text-muted-foreground">· {eraSpan(active)} · {ERA_STATUS_LABELS[active.status]}</span>
          </>
        ) : (
          <span className="text-muted-foreground">Point at or focus an era to see its name.</span>
        )}
      </p>
    </figure>
  );
}
