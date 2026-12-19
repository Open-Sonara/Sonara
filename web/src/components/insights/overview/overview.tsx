"use client";

/**
 * Sonara Insights (Phase 43): the overview (58.5). It took the place of the Statistics page: how long somebody listened and
 * how that went over the period, the other numbers in three lists, what they played most, what was new, and the last plays.
 */
import { useQuery } from "@tanstack/react-query";
import { ChartNoAxesColumn } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useMemo } from "react";
import { ModuleSlot } from "@/components/modules/slots";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState } from "@/components/ui/states";
import { rewindApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import { insightsPageBuilt } from "@/lib/insights/nav";
import { keepPeriod } from "@/lib/insights/period";
import type { InsightsResult, Span } from "@/lib/insights/types";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import { listeningApi, listeningKeys, type PageAsk } from "@/lib/insights/w1/api";
import { grouped } from "@/lib/insights/w1/overview";
import type { ListeningFigure, OverviewAnswer } from "@/lib/insights/w1/types";
import { askOf, useOverview, usePage } from "@/lib/insights/w1/use-page";
import { days, listed } from "@/lib/insights/w1/words";
import { daysText } from "@/lib/insights/w4/periods";
import { formatCount, formatDay, formatHourRange } from "@/lib/stats/stats";
import { Answered, type Asked, SmallPrint, useBehind, warningTexts } from "../listening/common";
import { Later } from "../listening/later";
import { NoHistory } from "../parts";
import { InsightsToolbar } from "../toolbar";
import { useInsightsView } from "../use-view";
import { MostSkipped, NewArtistsList, SongsAcrossVersions, TopAlbums, TopArtists, TopGenres, TopTracks, useNewArtists } from "./lists";
import { Figures, Lead } from "./numbers";
import { OverTime } from "./over-time";
import { RecentPlays } from "./recent";

/** "19 November to 18 December 2026, compared with 20 October to 18 November 2026 (the first 18 days of each …)". */
export function comparedText(period: Span, comparison: InsightsResult["comparison"]): string {
  const own = daysText(period.from, period.to);
  if (!comparison) return `${own}.`;
  const then = comparison.period;
  const part = comparison.same_part ? ` Both up to the same day (${days(then.days)}), because this period isn’t over.` : "";
  return `${own}, compared with ${daysText(then.from, then.to)}.${part}`;
}

/** This year's Rewind, or last year's while there is nothing from this one. */
function RewindLink({ zone, today }: { zone: string; today: string }) {
  const periods = useQuery({ queryKey: [...queryKeys.rewindPeriods, zone], queryFn: () => rewindApi.periods(zone), staleTime: 5 * 60_000 });
  const year = Number(today.slice(0, 4));
  const there = [year, year - 1].find((y) => periods.data?.years.some((found) => found.year === y));
  if (!there) return null;
  return (
    <Button asChild variant="outline" size="sm">
      <Link href={`/rewind/${there}`}>Your {there} Rewind</Link>
    </Button>
  );
}

export function InsightsOverview() {
  const status = useInsightsStatus().data;
  const view = useInsightsView("listening", { compares: true });
  const params = useSearchParams();
  const ask = askOf(view);
  const overview = useOverview(ask);
  const behind = useBehind();
  const none = status !== undefined && status.history.first_day === null;
  return (
    <div className="@container grid min-w-0 grid-cols-1 gap-8" data-testid="insights-overview">
      <ModuleSlot slot="stats.top" />
      {status && none ? (
        <NoHistory status={status} />
      ) : (
        <>
          <div className="grid min-w-0 grid-cols-1 gap-4">
            <InsightsToolbar view={view} labels={overview.data?.labels} />
            <div className="flex min-w-0 flex-wrap items-center justify-between gap-x-4 gap-y-2">
              <div className="grid min-w-0 gap-0.5">
                <h2 className="text-lg font-semibold tracking-tight text-balance" data-testid="insights-period-name">
                  {overview.data?.period.label ?? " "}
                </h2>
                <p className="text-xs text-pretty text-muted-foreground" data-testid="insights-compared">
                  {overview.data ? `${comparedText(overview.data.period, overview.data.comparison)} Only you can see these numbers.` : " "}
                </p>
              </div>
              <div className="flex flex-wrap gap-2">
                {insightsPageBuilt("compare") && (
                  <Button asChild variant="outline" size="sm">
                    <Link href={`/insights/compare${keepPeriod(params)}`}>Compare periods</Link>
                  </Button>
                )}
                {insightsPageBuilt("achievements") && (
                  <Button asChild variant="outline" size="sm">
                    <Link href="/insights/achievements">Achievements</Link>
                  </Button>
                )}
                {status && <RewindLink zone={status.timezone} today={status.today} />}
              </div>
            </div>
          </div>
          <Answered answer={overview} title="your numbers" placeholder={<Waiting />}>
            {(data) => <Page data={data} ask={ask} onAsk={behind.ask} onOpen={behind.open} today={status?.today ?? data.period.to} clearFilter={view.filter ? () => view.setFilter(null) : null} showAll={() => view.setPeriod({ preset: "lifetime" })} />}
          </Answered>
          {status?.history.first_day && <p className="text-xs text-muted-foreground">Your history starts {formatDay(status.history.first_day)}.</p>}
        </>
      )}
      <ModuleSlot slot="stats.bottom" />
      {behind.sheets}
    </div>
  );
}

/** As tall as what comes, so the page doesn't move when it's there. */
function Waiting() {
  return (
    <div className="grid gap-8">
      <Skeleton className="h-144 rounded-2xl @xl:h-128 @4xl:h-88" />
      <div className="grid gap-8 @xl:grid-cols-2 @4xl:grid-cols-3">
        {[0, 1, 2].map((i) => (
          <Skeleton key={i} className="h-96 rounded-2xl" />
        ))}
      </div>
    </div>
  );
}

interface PageProps {
  data: OverviewAnswer;
  ask: PageAsk | null;
  onAsk: (asked: Asked) => void;
  onOpen: ReturnType<typeof useBehind>["open"];
  today: string;
  clearFilter: (() => void) | null;
  showAll: () => void;
}

const blank = { previous_about: null, coverage: null, note: null, question: null, basis: "measured", percent: null, change: null } as const;

/** Two numbers the overview's own answer doesn't have: new artists, and the hour with the most listening. */
function useMore(ask: PageAsk | null): ListeningFigure[] {
  const artists = useNewArtists(ask);
  const asked = ask && { period: ask.period, filters: ask.filters };
  const hours = usePage(listeningKeys.heatmap("hour", "listened_ms", asked), asked && ((signal) => listeningApi.heatmap("hour", "listened_ms", asked, signal)));
  return useMemo(() => {
    const out: ListeningFigure[] = [];
    if (artists.data && !ask?.filters) out.push({ ...blank, key: "new_artists", label: "New artists", unit: "count", definition: "discovery", about: null, entity: null, ...artists.data.totals.new_artists });
    const best = hours.data?.busiest.find((r) => r.keys.hour?.id !== null && r.keys.hour !== undefined);
    const heard = best?.values.listened_ms?.value;
    if (best && typeof heard === "number" && heard > 0)
      out.push({ ...blank, key: "top_hour", label: "Hour you listen most", unit: "ms", definition: null, entity: null, value: heard, about: { ...best.keys.hour, label: formatHourRange(Number(best.keys.hour.id), "en-US") }, question: hours.data?.answer ? { dataset: "listening", metrics: ["listened_ms", "plays"], dimensions: ["hour"], period: ask?.period, filters: ask?.filters } : null });
    return out;
  }, [artists.data, hours.data, ask]);
}

function Page({ data, ask, onAsk, onOpen, today, clearFilter, showAll }: PageProps) {
  const more = useMore(ask);
  const { lead, groups, left } = useMemo(() => grouped([...data.figures, ...more]), [data.figures, more]);
  const of = (key: string) => data.figures.find((f) => f.key === key)?.value;
  if (!of("starts") && !of("plays") && !of("listened_ms"))
    return (
      <EmptyState
        icon={ChartNoAxesColumn}
        title="No listening in this period"
        description={clearFilter ? "Nothing you played in these days matches the filter." : "Choose a longer period to see older listening."}
        action={
          <div className="flex flex-wrap justify-center gap-2">
            {clearFilter && (
              <Button variant="outline" onClick={clearFilter}>
                Remove the filter
              </Button>
            )}
            <Button variant="outline" onClick={showAll}>
              Show all time
            </Button>
          </div>
        }
      />
    );
  return (
    <div className="grid min-w-0 grid-cols-1 gap-10">
      <div className="grid min-w-0 gap-6 rounded-2xl border bg-card p-4 md:p-6 @4xl:grid-cols-[minmax(0,19rem)_minmax(0,1fr)] @4xl:gap-8">
        <Lead figures={lead} onAsk={onAsk} />
        <OverTime ask={ask} step={data.steps} onOpen={onOpen} />
      </div>
      <div className="grid min-w-0 gap-4">
        <div className="grid min-w-0 gap-x-10 gap-y-8 @xl:grid-cols-2 @4xl:grid-cols-3">
          {groups.map((g, i) => (
            <Figures key={g.key} group={g} days={data.period.days} onAsk={onAsk} wide={i === 2} />
          ))}
        </div>
        <SmallPrint notes={[...warningTexts(data.warnings), ...left.map((l) => `${listed(l.labels)}: ${l.note}`)]} />
      </div>
      {ask && (
        <>
          <TopTracks ask={ask} />
          <Later height={640}>
            <div className="grid min-w-0 gap-x-8 gap-y-10 @2xl:grid-cols-2">
              <TopArtists ask={ask} />
              <TopAlbums ask={ask} />
              <TopGenres ask={ask} />
              {!ask.filters && <NewArtistsList ask={ask} />}
            </div>
          </Later>
          <RecentPlays today={today} />
          <Later height={480}>
            <MostSkipped ask={ask} />
          </Later>
          {!ask.filters && (
            <Later height={120}>
              <SongsAcrossVersions ask={ask} />
            </Later>
          )}
          {ask.filters && <p className="text-xs text-muted-foreground">New artists and songs across versions are about all your listening, so they aren’t shown with a filter.</p>}
        </>
      )}
      <p className="sr-only" role="status">
        {`${data.period.label}: ${formatCount(Number(of("plays") ?? 0))} plays.`}
      </p>
    </div>
  );
}
