"use client";

/**
 * Sonara Time Machine (Phase 41), W1: the statistics of the period selected on the Timeline
 * (`GET /timemachine/periods/statistics`): how much of it the listening history covers, plays, listening time, active
 * days, the busiest day, first known listens, the most played recordings (play, shuffle, queue, save), artists and
 * albums, and links to what Time Machine can make of it (a soundtrack, On This Day, sessions, eras, a Rewind) where
 * those pages are built.
 */
import { useQuery } from "@tanstack/react-query";
import { ZoomIn } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import { CoverageNote } from "@/components/timemachine/shared/coverage-note";
import { ItemActions } from "@/components/timemachine/shared/item-actions";
import { ItemList } from "@/components/timemachine/shared/item-list";
import { Button } from "@/components/ui/button";
import { ErrorState, ListSkeleton } from "@/components/ui/states";
import { retryUnlessDisabled, timeMachineApi, timeMachineKeys } from "@/lib/timemachine/api";
import { busiestDetail, countLabel, formatDay, formatListening } from "@/lib/timemachine/format";
import { timeMachinePageBuilt } from "@/lib/timemachine/nav";
import { dateWords } from "@/lib/timemachine/on-this-day";
import { onThisDayDate, type TimelinePlace } from "@/lib/timemachine/timeline";
import type { LocalDay, PeriodStatistics, RankedEntity } from "@/lib/timemachine/types";

function Stat({ label, value, detail }: { label: string; value: ReactNode; detail?: ReactNode }) {
  return (
    <div className="grid min-w-0 content-start gap-0.5">
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="text-lg font-semibold tabular-nums">{value}</dd>
      {detail && <dd className="text-xs text-muted-foreground">{detail}</dd>}
    </div>
  );
}

function Ranked({ title, items, href }: { title: string; items: RankedEntity[]; href: (id: string) => string }) {
  if (items.length === 0) return null;
  return (
    <section className="grid content-start gap-1.5" aria-label={title}>
      <h4 className="text-sm font-medium">{title}</h4>
      <ol className="grid gap-1 text-sm">
        {items.map((e, i) => (
          <li key={e.id} className="flex min-w-0 items-baseline gap-2">
            <span className="w-5 shrink-0 text-right text-xs text-muted-foreground tabular-nums">{i + 1}</span>
            <Link href={href(e.id)} className="min-w-0 truncate font-medium underline-offset-4 hover:underline focus-visible:underline">
              {e.name ?? "Unknown"}
            </Link>
            <span className="shrink-0 text-xs text-muted-foreground tabular-nums">{countLabel(e.plays, "play")}</span>
          </li>
        ))}
      </ol>
    </section>
  );
}

/** Links to the experiences built for a period. */
export function ExperienceLinks({ spec, today, extra }: { spec: string; today: LocalDay; extra?: ReactNode }) {
  const links: { href: string; label: string; testId: string }[] = [];
  const encoded = encodeURIComponent(spec);
  if (timeMachinePageBuilt("soundtracks")) links.push({ href: `/time-machine/soundtracks/new?period=${encoded}`, label: "Make a soundtrack of it", testId: "timeline-link-soundtrack" });
  if (spec.startsWith("day:")) {
    const day = spec.slice(4);
    if (timeMachinePageBuilt("onThisDay")) links.push({ href: `/time-machine/on-this-day?date=${onThisDayDate(day, today)}`, label: `On This Day for ${dateWords(day)}`, testId: "timeline-link-otd" });
    if (timeMachinePageBuilt("sessions")) links.push({ href: `/time-machine/sessions?from=${day}&to=${day}`, label: "Listening sessions that day", testId: "timeline-link-sessions" });
  }
  if (timeMachinePageBuilt("eras")) links.push({ href: `/time-machine/eras?period=${encoded}`, label: "Listening eras", testId: "timeline-link-eras" });
  if (timeMachinePageBuilt("rewind")) links.push({ href: `/time-machine/rewind?period=${encoded}`, label: "Historical Rewind", testId: "timeline-link-rewind" });
  if (links.length === 0 && !extra) return null;
  return (
    <div className="flex flex-wrap gap-2">
      {extra}
      {links.map((l) => (
        <Button key={l.href} asChild variant="outline" size="sm">
          <Link href={l.href} data-testid={l.testId}>
            {l.label}
          </Link>
        </Button>
      ))}
    </div>
  );
}

function Body({ stats, spec, today, opens, onOpen }: { stats: PeriodStatistics; spec: string; today: LocalDay; opens: { place: TimelinePlace; label: string }[]; onOpen: (place: TimelinePlace) => void }) {
  const t = stats.totals;
  const label = stats.period.label;
  const top = stats.top.recordings;
  return (
    <>
      <CoverageNote coverage={stats.coverage} warnings={stats.warnings} variant="expanded" label={label} />
      {t.plays > 0 && (
        <dl className="grid grid-cols-2 gap-x-6 gap-y-3 sm:grid-cols-4" data-testid="timeline-stats-totals">
          <Stat label="Plays" value={t.plays.toLocaleString("en-US")} />
          <Stat label="Listening time" value={formatListening(t.listened_ms)} detail={t.unknown_duration > 0 ? `${countLabel(t.unknown_duration, "play")} without a known length` : undefined} />
          <Stat label="Days with plays" value={t.active_days.toLocaleString("en-US")} />
          <Stat label="Recordings" value={t.recordings.toLocaleString("en-US")} detail={stats.discoveries > 0 ? `${stats.discoveries.toLocaleString("en-US")} first known listens` : undefined} />
          <Stat label="Artists" value={t.artists.toLocaleString("en-US")} />
          <Stat label="Albums" value={t.albums.toLocaleString("en-US")} />
          {stats.busiest_day && <Stat label="Busiest day" value={formatDay(stats.busiest_day.day)} detail={busiestDetail(stats.busiest_day)} />}
          {t.unmatched_plays > 0 && <Stat label="Plays not matched to your library" value={t.unmatched_plays.toLocaleString("en-US")} />}
        </dl>
      )}
      <ExperienceLinks
        spec={spec}
        today={today}
        extra={opens.map((o) => (
          <Button key={o.label} variant="secondary" size="sm" onClick={() => onOpen(o.place)} data-testid="timeline-zoom-in">
            <ZoomIn aria-hidden /> {o.label}
          </Button>
        ))}
      />
      {top.length > 0 && (
        <section className="grid gap-2" aria-label={`Most played in ${label}`}>
          <h4 className="text-sm font-medium">Most played</h4>
          <ItemActions items={top} label={`Most played in ${label}`} contextId={`timeline:${spec}`} />
          <ItemList items={top} label={`Most played in ${label}`} contextId={`timeline:${spec}`} period={label} numbering="index" hidden={stats.hidden} testId="timeline-top-recordings" />
        </section>
      )}
      <div className="grid gap-4 sm:grid-cols-2">
        <Ranked title="Most played artists" items={stats.top.artists} href={(id) => `/artists/${id}`} />
        <Ranked title="Most played albums" items={stats.top.albums} href={(id) => `/albums/${id}`} />
      </div>
    </>
  );
}

export function PeriodStats({ spec, today, opens, onOpen }: { spec: string; today: LocalDay; opens: { place: TimelinePlace; label: string }[]; onOpen: (place: TimelinePlace) => void }) {
  const query = useQuery({ queryKey: timeMachineKeys.statistics(spec), queryFn: () => timeMachineApi.statistics(spec, 10), retry: retryUnlessDisabled });
  return (
    <section aria-labelledby="timeline-stats-title" className="grid min-w-0 gap-4 rounded-2xl border border-border/70 bg-muted/30 p-4 sm:p-5" data-testid="timeline-stats" aria-busy={query.isFetching}>
      <h3 id="timeline-stats-title" className="text-base font-semibold tracking-tight">
        {query.data?.period.label ?? "Statistics"}
      </h3>
      {query.isPending && <ListSkeleton rows={3} />}
      {query.isError && <ErrorState error={query.error} title="Couldn’t load the statistics" onRetry={() => void query.refetch()} />}
      {query.data && <Body stats={query.data} spec={spec} today={today} opens={opens} onOpen={onOpen} />}
    </section>
  );
}

