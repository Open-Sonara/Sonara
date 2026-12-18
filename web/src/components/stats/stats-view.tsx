"use client";

import { useQuery } from "@tanstack/react-query";
import { BarChart3, Gift, History } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useMemo } from "react";
import { PageHeader } from "@/components/layout/page-header";
import { TrackRow } from "@/components/library/track-list";
import { CoverageNote } from "@/components/stats/coverage-note";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { rewindApi, statisticsApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import type { HistoryBucket, StatsOverview } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { formatDate } from "@/lib/utils/format";
import { Select, SelectContent, SelectGroup, SelectItem, SelectLabel, SelectTrigger, SelectValue } from "@/components/ui/select";
import { playTracks } from "@/lib/library/play";
import {
  BUCKET_TITLES,
  DEFAULT_PERIOD,
  RANGE_OPTIONS,
  browserTimeZone,
  diversityLabel,
  formatCount,
  formatHourRange,
  formatListening,
  formatStreakDates,
  monthName,
  parsePeriodKey,
  periodKey,
  periodLabel,
  periodParams,
  trendBuckets,
  type PeriodChoice,
} from "@/lib/stats/stats";
import { CompositionStats } from "@/components/versions/version-pages";
import { BarChart } from "./bar-chart";
import { RankedRow, StatSection, StatTile, chartData, playsAndTime, useStatPlayers } from "./stat-parts";
import { ModuleSlot } from "@/components/modules/slots";

function usePeriod() {
  const params = useSearchParams();
  const router = useRouter();
  const choice = parsePeriodKey(params.get("period")) ?? DEFAULT_PERIOD;
  const set = (next: PeriodChoice) => router.replace(`/stats?period=${periodKey(next)}`, { scroll: false });
  return [choice, set] as const;
}

function PeriodPicker({ choice, onChange, tz }: { choice: PeriodChoice; onChange: (c: PeriodChoice) => void; tz: string }) {
  const periods = useQuery({ queryKey: [...queryKeys.rewindPeriods, tz], queryFn: () => rewindApi.periods(tz), staleTime: 5 * 60_000 });
  const years = periods.data?.years ?? [];
  const value = periodKey(choice);
  const listed = (key: string) => RANGE_OPTIONS.some((o) => o.range === key) || years.some((y) => String(y.year) === key || y.months.some((m) => `${y.year}-${String(m.month).padStart(2, "0")}` === key));
  return (
    <Select value={value} onValueChange={(key) => { const next = parsePeriodKey(key); if (next) onChange(next); }}>
      <SelectTrigger className="h-9 w-48" aria-label="Period" data-testid="stats-period">
        <SelectValue />
      </SelectTrigger>
      <SelectContent className="max-h-80">
        <SelectGroup>
          <SelectLabel>Recent</SelectLabel>
          {RANGE_OPTIONS.map((o) => (
            <SelectItem key={o.range} value={o.range}>
              {o.label}
            </SelectItem>
          ))}
        </SelectGroup>
        {years.map((y) => (
          <SelectGroup key={y.year}>
            <SelectLabel>{y.year}</SelectLabel>
            <SelectItem value={String(y.year)}>All of {y.year}</SelectItem>
            {y.months
              .filter((m) => m.plays > 0)
              .map((m) => (
                <SelectItem key={m.month} value={`${y.year}-${String(m.month).padStart(2, "0")}`}>
                  {monthName(m.month)} {y.year}
                </SelectItem>
              ))}
          </SelectGroup>
        ))}
        {/* A period from the URL with no plays yet stays selectable. */}
        {!listed(value) && <SelectItem value={value}>{periodLabel(choice)}</SelectItem>}
      </SelectContent>
    </Select>
  );
}

function Overview({ data }: { data: StatsOverview }) {
  return (
    <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-5" data-testid="stats-overview">
      <StatTile label="Listening time" value={formatListening(data.listening_ms)} testId="stat-listening" />
      <StatTile label="Plays" value={formatCount(data.plays)} detail={`${formatCount(data.tracks)} tracks${data.unmatched_tracks ? ` (${formatCount(data.unmatched_tracks)} not in the library)` : ""} · ${formatCount(data.artists)} artists`} testId="stat-plays" />
      <StatTile label="Daily average" value={formatListening(data.daily_average_ms)} detail={`over ${formatCount(data.period.days)} days`} />
      <StatTile label="Active days" value={formatCount(data.active_days)} detail={`of ${formatCount(data.period.days)}`} />
      <StatTile label="Top hour" value={data.top_hour === null ? "—" : formatHourRange(data.top_hour, "en-US")} />
      <StatTile label="Current streak" value={`${formatCount(data.current_streak.days)} day${data.current_streak.days === 1 ? "" : "s"}`} detail={data.current_streak.days ? formatStreakDates(data.current_streak) : "Listen today to start one"} />
      <StatTile label="Longest streak" value={`${formatCount(data.longest_streak.days)} day${data.longest_streak.days === 1 ? "" : "s"}`} detail={data.longest_streak.days ? formatStreakDates(data.longest_streak) : "In this period"} />
      <StatTile label="New artists" value={formatCount(data.new_artists)} detail="First played in this period" />
      <StatTile
        label="Genre diversity"
        value={diversityLabel(data.genre_diversity, data.genre_count)}
        detail={data.genre_count ? `${formatCount(data.genre_count)} genre${data.genre_count === 1 ? "" : "s"}` : undefined}
        testId="stat-diversity"
      />
      <StatTile label="Skips" value={formatCount(data.skips)} detail={`${formatCount(data.completed)} played to the end`} />
    </div>
  );
}

function HistoryChart({ bucket, params, keyPart, description }: { bucket: HistoryBucket; params: ReturnType<typeof periodParams>; keyPart: string; description?: string }) {
  const history = useQuery({ queryKey: queryKeys.stats("history", keyPart, bucket), queryFn: () => statisticsApi.history(params, bucket) });
  if (history.isPending) return <Skeleton className="h-64 rounded-2xl" />;
  if (history.isError) return <ErrorState error={history.error} title={`Couldn’t load “${BUCKET_TITLES[bucket]}”`} onRetry={() => void history.refetch()} />;
  return <BarChart title={BUCKET_TITLES[bucket]} description={description} data={chartData(history.data, bucket)} testId={`chart-${bucket}`} />;
}

function Lists({ params, keyPart }: { params: ReturnType<typeof periodParams>; keyPart: string }) {
  const play = useStatPlayers();
  const tracks = useQuery({ queryKey: queryKeys.stats("tracks", keyPart, "plays"), queryFn: () => statisticsApi.tracks(params, "plays", 20) });
  const skipped = useQuery({ queryKey: queryKeys.stats("tracks", keyPart, "skips"), queryFn: () => statisticsApi.tracks(params, "skips", 10) });
  const artists = useQuery({ queryKey: queryKeys.stats("artists", keyPart), queryFn: () => statisticsApi.artists(params, 10) });
  const albums = useQuery({ queryKey: queryKeys.stats("albums", keyPart), queryFn: () => statisticsApi.albums(params, 10) });
  const genres = useQuery({ queryKey: queryKeys.stats("genres", keyPart), queryFn: () => statisticsApi.genres(params, 10) });
  const discoveries = useQuery({ queryKey: queryKeys.stats("discoveries", keyPart), queryFn: () => statisticsApi.discoveries(params, 10) });
  const loading = <Skeleton className="h-48 rounded-2xl" />;
  const none = (what: string) => <p className="rounded-2xl border bg-card px-4 py-6 text-center text-sm text-muted-foreground">No {what} in this period.</p>;
  const topTracks = tracks.data?.items ?? [];
  const skippedItems = (skipped.data?.items ?? []).filter((i) => i.skips > 0);
  return (
    <div className="grid min-w-0 gap-8 lg:grid-cols-2">
      <StatSection title="Top tracks" testId="top-tracks">
        {tracks.isPending ? loading : topTracks.length === 0 ? none("plays") : (
          <div role="list" aria-label="Top tracks" className="grid min-w-0 gap-0.5 rounded-2xl border bg-card p-2">
            {topTracks.map((item, i) => (
              <TrackRow
                key={item.track.id}
                track={item.track}
                number={i + 1}
                showArtwork
                onPlay={() => playTracks(topTracks.map((t) => t.track), i, { context: null })}
                trailingMeta={<span className="hidden w-32 text-right text-xs tabular-nums text-muted-foreground xl:inline">{playsAndTime(item.plays, item.listening_ms)}</span>}
              />
            ))}
          </div>
        )}
      </StatSection>
      <div className="grid min-w-0 content-start gap-8">
        <StatSection title="Top artists" testId="top-artists">
          {artists.isPending ? loading : (artists.data?.items.length ?? 0) === 0 ? none("artists") : (
            <ol className="grid gap-0.5 rounded-2xl border bg-card p-2" aria-label="Top artists">
              {artists.data!.items.map((item, i) => (
                <RankedRow
                  key={item.artist.id}
                  rank={i + 1}
                  href={`/artists/${item.artist.id}`}
                  title={item.artist.name}
                  subtitle={`${formatCount(item.tracks)} track${item.tracks === 1 ? "" : "s"}`}
                  meta={playsAndTime(item.plays, item.listening_ms)}
                  artwork={item.artist.artwork_url}
                  round
                  onPlay={() => play.artist(item.artist.id)}
                  playLabel={`Play ${item.artist.name}`}
                />
              ))}
            </ol>
          )}
        </StatSection>
        <StatSection title="Top albums" testId="top-albums">
          {albums.isPending ? loading : (albums.data?.items.length ?? 0) === 0 ? none("albums") : (
            <ol className="grid gap-0.5 rounded-2xl border bg-card p-2" aria-label="Top albums">
              {albums.data!.items.map((item, i) => (
                <RankedRow
                  key={item.album.id}
                  rank={i + 1}
                  href={`/albums/${item.album.id}`}
                  title={item.album.title}
                  subtitle={item.album.artist}
                  meta={playsAndTime(item.plays, item.listening_ms)}
                  artwork={item.album.artwork_url}
                  onPlay={() => play.album(item.album.id)}
                />
              ))}
            </ol>
          )}
        </StatSection>
      </div>
      <StatSection title="Top genres" testId="top-genres">
        {genres.isPending ? loading : (genres.data?.items.length ?? 0) === 0 ? none("genres (tracks need genre tags)") : (
          <ol className="grid gap-0.5 rounded-2xl border bg-card p-2" aria-label="Top genres">
            {genres.data!.items.map((item, i) => (
              <li key={item.genre.id} className="grid gap-1 rounded-lg px-2 py-1.5">
                <div className="flex min-w-0 items-center gap-3">
                  <span className="w-5 shrink-0 text-right font-mono text-xs tabular-nums text-muted-foreground">{i + 1}</span>
                  <Link href={`/genres/${item.genre.id}`} className="min-w-0 flex-1 truncate rounded-sm text-sm font-medium outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">
                    {item.genre.name}
                  </Link>
                  <span className="shrink-0 text-xs tabular-nums text-muted-foreground">
                    {Math.round(item.share * 100)}% · {formatCount(item.plays)} play{item.plays === 1 ? "" : "s"}
                  </span>
                  <button
                    type="button"
                    className="shrink-0 rounded-md px-2 py-1 text-xs font-medium text-muted-foreground outline-none hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
                    onClick={() => void play.genre(item.genre.id)}
                    aria-label={`Shuffle ${item.genre.name}`}
                  >
                    Shuffle
                  </button>
                </div>
                <div className="ml-8 h-1.5 rounded-full bg-muted" aria-hidden>
                  <div className="h-full rounded-full bg-chart" style={{ width: `${Math.max(2, item.share * 100)}%` }} />
                </div>
              </li>
            ))}
          </ol>
        )}
      </StatSection>
      <div className="grid min-w-0 content-start gap-8">
        <StatSection title="Recently discovered artists" description="Artists you played for the first time in this period." testId="discoveries">
          {discoveries.isPending ? loading : (discoveries.data?.items.length ?? 0) === 0 ? none("new artists") : (
            <ol className="grid gap-0.5 rounded-2xl border bg-card p-2" aria-label="Recently discovered artists">
              {discoveries.data!.items.map((item, i) => (
                <RankedRow
                  key={item.artist.id}
                  rank={i + 1}
                  href={`/artists/${item.artist.id}`}
                  title={item.artist.name}
                  subtitle={`First played ${formatDate(item.first_played_at)}`}
                  meta={`${formatCount(item.plays)} play${item.plays === 1 ? "" : "s"}`}
                  artwork={item.artist.artwork_url}
                  round
                  onPlay={() => play.artist(item.artist.id)}
                />
              ))}
            </ol>
          )}
        </StatSection>
        <StatSection title="Most skipped" description="Tracks you skip most often in this period." testId="most-skipped">
          {skipped.isPending ? loading : skippedItems.length === 0 ? none("skips") : (
            <div role="list" aria-label="Most skipped" className="grid min-w-0 gap-0.5 rounded-2xl border bg-card p-2">
              {skippedItems.map((item, i) => (
                <TrackRow
                  key={item.track.id}
                  track={item.track}
                  number={i + 1}
                  onPlay={() => playTracks([item.track], 0, { context: null })}
                  trailingMeta={<span className="hidden w-20 text-right text-xs tabular-nums text-muted-foreground xl:inline">{formatCount(item.skips)} skip{item.skips === 1 ? "" : "s"}</span>}
                />
              ))}
            </div>
          )}
        </StatSection>
      </div>
    </div>
  );
}

/** /stats: the listener's own statistics for a period. */
export function StatsView() {
  const user = useCurrentUser();
  const [choice, setChoice] = usePeriod();
  const tz = useMemo(() => browserTimeZone(), []);
  const params = periodParams(choice, tz);
  const keyPart = `${periodKey(choice)}|${tz}`;
  const overview = useQuery({ queryKey: queryKeys.stats("overview", keyPart), queryFn: () => statisticsApi.overview(params) });
  const thisYear = new Date().getFullYear();
  const periods = useQuery({ queryKey: [...queryKeys.rewindPeriods, tz], queryFn: () => rewindApi.periods(tz), staleTime: 5 * 60_000 });
  const rewindYear = periods.data?.years.find((y) => y.year === thisYear)?.year ?? periods.data?.years.find((y) => y.year === thisYear - 1)?.year ?? null;
  const historyOff = overview.data ? !overview.data.history_enabled : !user.history_enabled;

  return (
    <div className="grid min-w-0 gap-6 pt-4">
      <PageHeader
        title="Listening statistics"
        description={`${periodLabel(choice)}. Only you can see these.`}
        actions={
          <div className="flex flex-wrap items-end gap-2">
            <PeriodPicker choice={choice} onChange={setChoice} tz={tz} />
            {rewindYear && (
              <Button asChild variant="outline" className="h-9">
                <Link href={`/rewind/${rewindYear}`}>
                  <Gift aria-hidden /> Your {rewindYear} Rewind
                </Link>
              </Button>
            )}
          </div>
        }
      />
      <ModuleSlot slot="stats.top" />
      {historyOff && (
        <div className="flex flex-wrap items-center gap-3 rounded-xl border bg-card p-3 text-sm" role="status" data-testid="history-off">
          <History className="size-4 shrink-0 text-muted-foreground" aria-hidden />
          <p className="min-w-0 flex-1 text-muted-foreground">
            <span className="font-medium text-foreground">History collection is off,</span> so new plays aren’t recorded and these numbers won’t change.
          </p>
          <Button asChild size="sm" variant="outline">
            <Link href="/settings/privacy">Privacy settings</Link>
          </Button>
        </div>
      )}
      {overview.isPending ? (
        <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-5">
          {Array.from({ length: 10 }, (_, i) => (
            <Skeleton key={i} className="h-24 rounded-2xl" />
          ))}
        </div>
      ) : overview.isError ? (
        <ErrorState error={overview.error} title="Couldn’t load your statistics" onRetry={() => void overview.refetch()} />
      ) : overview.data.plays === 0 && overview.data.listening_ms === 0 ? (
        <EmptyState
          icon={BarChart3}
          title="No listening in this period"
          description={historyOff ? "Turn history collection on to start building statistics." : "Play some music and your statistics appear here. Pick a longer period to see older listening."}
        />
      ) : (
        <>
          <Overview data={overview.data} />
          <CoverageNote coverage={overview.data.coverage} />
          <div className="grid min-w-0 gap-4 lg:grid-cols-2">
            <HistoryChart bucket="hour" params={params} keyPart={keyPart} description={`Listening time by hour of the day, in ${overview.data.period.tz.replace(/_/g, " ")} time.`} />
            <HistoryChart bucket="weekday" params={params} keyPart={keyPart} description="Listening time by day of the week." />
            {trendBuckets(choice).map((bucket) => (
              <div key={bucket} className="lg:col-span-2">
                <HistoryChart bucket={bucket} params={params} keyPart={keyPart} />
              </div>
            ))}
          </div>
          <Lists params={params} keyPart={keyPart} />
          <CompositionStats params={{ ...params }} />
          {overview.data.first_played_at && (
            <p className="text-xs text-muted-foreground">Your history starts {formatDate(overview.data.first_played_at)}.</p>
          )}
        </>
      )}
      <ModuleSlot slot="stats.bottom" />
    </div>
  );
}
