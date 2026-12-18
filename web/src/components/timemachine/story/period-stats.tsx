"use client";

/**
 * Sonara Time Machine (Phase 41), W3: a period's statistics (`GET /timemachine/periods/statistics`, or an era's own):
 * how much of it Sonara knows, plays, listening time, days with listening, recordings, artists, first known listens,
 * the busiest day, top artists and genres, and the most played recordings as a list that plays.
 */
import { CoverageNote } from "@/components/timemachine/shared/coverage-note";
import { ItemActions } from "@/components/timemachine/shared/item-actions";
import { ItemList } from "@/components/timemachine/shared/item-list";
import { busiestDetail, countLabel, formatDay, formatListening } from "@/lib/timemachine/format";
import type { PeriodStatistics } from "@/lib/timemachine/types";
import { ShareBars } from "./share-bars";

export function PeriodStats({ statistics, name, contextId, testId = "timemachine-period-stats" }: { statistics: PeriodStatistics; name: string; contextId: string; testId?: string }) {
  const t = statistics.totals;
  const facts: { label: string; value: string }[] = [
    { label: "Plays", value: t.plays.toLocaleString("en-US") },
    { label: "Listening time", value: formatListening(t.listened_ms) },
    { label: "Days with listening", value: t.active_days.toLocaleString("en-US") },
    { label: "Recordings", value: t.recordings.toLocaleString("en-US") },
    { label: "Artists", value: t.artists.toLocaleString("en-US") },
    { label: "First known listens", value: statistics.discoveries.toLocaleString("en-US") },
  ];
  if (statistics.busiest_day) facts.push({ label: "Busiest day", value: `${formatDay(statistics.busiest_day.day, "long")} (${busiestDetail(statistics.busiest_day)})` });
  if (t.unknown_duration > 0) facts.push({ label: "Plays without a known length", value: t.unknown_duration.toLocaleString("en-US") });
  const artists = statistics.top.artists.filter((a) => a.name).slice(0, 8);
  const genres = statistics.top.genres.filter((g) => g.name).slice(0, 8);
  const recordings = statistics.top.recordings;
  return (
    <div className="grid min-w-0 gap-5" data-testid={testId}>
      <CoverageNote coverage={statistics.coverage} warnings={statistics.warnings} variant="expanded" label={name} />
      {t.plays === 0 ? (
        <p className="text-sm text-muted-foreground">There are no counted plays in this period.</p>
      ) : (
        <dl className="grid grid-cols-1 gap-x-6 gap-y-3 text-sm min-[420px]:grid-cols-2 lg:grid-cols-4">
          {facts.map((f) => (
            <div key={f.label} className="grid gap-0.5">
              <dt className="text-muted-foreground">{f.label}</dt>
              <dd className="font-semibold tabular-nums">{f.value}</dd>
            </div>
          ))}
        </dl>
      )}
      {(artists.length > 0 || genres.length > 0) && (
        <div className="grid gap-5 md:grid-cols-2">
          {artists.length > 0 && (
            <section className="grid content-start gap-2" aria-labelledby={`${testId}-artists`}>
              <h3 id={`${testId}-artists`} className="text-sm font-semibold">
                Top artists
              </h3>
              <ShareBars label="Top artists by share of plays" items={artists.map((a) => ({ key: a.id, label: a.name ?? "", share: a.share, detail: countLabel(a.plays, "play") }))} />
            </section>
          )}
          {genres.length > 0 && (
            <section className="grid content-start gap-2" aria-labelledby={`${testId}-genres`}>
              <h3 id={`${testId}-genres`} className="text-sm font-semibold">
                Top genres
              </h3>
              <ShareBars label="Top genres by share of plays" items={genres.map((g) => ({ key: g.id, label: g.name ?? "", share: g.share, detail: countLabel(g.plays, "play") }))} />
            </section>
          )}
        </div>
      )}
      {recordings.length > 0 && (
        <section className="grid min-w-0 gap-2" aria-labelledby={`${testId}-recordings`}>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 id={`${testId}-recordings`} className="text-sm font-semibold">
              Most played
            </h3>
            <ItemActions items={recordings} label={`Most played in ${name}`} contextId={contextId} playlistName={`Most played in ${name}`} />
          </div>
          <ItemList items={recordings} label={`Most played in ${name}`} contextId={contextId} period={name} hidden={statistics.hidden} />
        </section>
      )}
    </div>
  );
}
