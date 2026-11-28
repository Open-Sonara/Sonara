"use client";

import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, CalendarDays, Clock, Download, Flame, Gift, Share2, Sparkles, TrendingDown, TrendingUp } from "lucide-react";
import Link from "next/link";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { toast } from "sonner";
import { TrackRow } from "@/components/library/track-list";
import { Artwork } from "@/components/player/artwork";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { statisticsApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import type { Wrapped } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { playTracks } from "@/lib/library/play";
import { CARD_HEIGHT, CARD_WIDTH, canvasToBlob, cardFileName, cardStrings, composeCard, drawCard } from "@/lib/stats/share-card";
import {
  browserTimeZone,
  diversityLabel,
  formatCount,
  formatDay,
  formatHourRange,
  formatListening,
  monthName,
  percentChange,
  weekdayName,
} from "@/lib/stats/stats";
import { formatDate } from "@/lib/utils/format";
import { BarChart } from "./bar-chart";
import { RankedRow, chartData, playsAndTime, useStatPlayers } from "./stat-parts";

function Slide({ children, className, label, testId }: { children: ReactNode; className?: string; label: string; testId?: string }) {
  return (
    <section aria-label={label} className={`grid min-w-0 content-start gap-4 rounded-3xl border bg-card p-6 md:p-8 ${className ?? ""}`} data-testid={testId}>
      {children}
    </section>
  );
}

function Kicker({ icon: Icon, children }: { icon: typeof Clock; children: ReactNode }) {
  return (
    <p className="flex items-center gap-2 text-xs font-semibold uppercase tracking-[0.12em] text-muted-foreground">
      <Icon className="size-4" aria-hidden /> {children}
    </p>
  );
}

function ShareCard({ wrapped, periodTitle, periodKey, isYear }: { wrapped: Wrapped; periodTitle: string; periodKey: string; isYear: boolean }) {
  const user = useCurrentUser();
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [withName, setWithName] = useState(false);
  const [ready, setReady] = useState(false);
  const content = useMemo(
    () => composeCard(wrapped, { periodTitle, isYear, displayName: withName ? user.display_name || user.username : null }),
    [wrapped, periodTitle, isYear, withName, user.display_name, user.username],
  );
  const canShareFiles = typeof navigator !== "undefined" && typeof navigator.canShare === "function";

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    let cancelled = false;
    setReady(false);
    const styles = getComputedStyle(document.documentElement);
    const accent = styles.getPropertyValue("--brand").trim() || "#ff7a45";
    const fontFamily = getComputedStyle(document.body).fontFamily;
    void drawCard(canvas, content, { accent, fontFamily }).then(() => {
      if (!cancelled) setReady(true);
    });
    return () => {
      cancelled = true;
    };
  }, [content]);

  const file = async (): Promise<File | null> => {
    const canvas = canvasRef.current;
    const blob = canvas ? await canvasToBlob(canvas) : null;
    return blob ? new File([blob], cardFileName(periodKey), { type: "image/png" }) : null;
  };

  const download = async () => {
    const f = await file();
    if (!f) {
      toast.error("Couldn’t create the image.");
      return;
    }
    const url = URL.createObjectURL(f);
    const a = document.createElement("a");
    a.href = url;
    a.download = f.name;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10_000);
  };

  const share = async () => {
    const f = await file();
    if (!f) return;
    if (!navigator.canShare?.({ files: [f] })) {
      toast.info("This browser can’t share images directly. Download the card instead.");
      return;
    }
    try {
      await navigator.share({ files: [f], title: `My ${periodTitle} in music` });
    } catch (error) {
      if (error instanceof DOMException && error.name === "AbortError") return;
      toast.error("Sharing didn’t work. Download the card instead.");
    }
  };

  return (
    <Slide label="Share card" testId="wrapped-share">
      <Kicker icon={Share2}>Share</Kicker>
      <div className="grid min-w-0 gap-6 md:grid-cols-[minmax(0,20rem)_minmax(0,1fr)] md:items-start">
        <canvas
          ref={canvasRef}
          width={CARD_WIDTH}
          height={CARD_HEIGHT}
          className="aspect-[4/5] w-full max-w-80 rounded-2xl border shadow-lg"
          role="img"
          aria-label={cardStrings(content).join(". ")}
          data-testid="wrapped-card"
          data-ready={ready || undefined}
        />
        <div className="grid min-w-0 content-start gap-4">
          <p className="text-sm text-muted-foreground text-pretty">
            The card shows your own numbers, the names of your top artist and tracks, and artwork. It never includes this server’s address or anyone else.
          </p>
          <div className="flex items-center justify-between gap-3 rounded-xl border p-3">
            <Label htmlFor="wrapped-name" className="grid gap-0.5">
              <span className="text-sm font-medium">Show my name</span>
              <span className="text-xs font-normal text-muted-foreground">{user.display_name || user.username}</span>
            </Label>
            <Switch id="wrapped-name" checked={withName} onCheckedChange={setWithName} />
          </div>
          <div className="flex flex-wrap gap-2">
            <Button onClick={() => void download()} disabled={!ready} data-testid="wrapped-download">
              <Download aria-hidden /> Download image
            </Button>
            {canShareFiles && (
              <Button variant="outline" onClick={() => void share()} disabled={!ready}>
                <Share2 aria-hidden /> Share…
              </Button>
            )}
          </div>
        </div>
      </div>
    </Slide>
  );
}

function PeriodLinks({ year, month, tz }: { year: number; month: number | null; tz: string }) {
  const periods = useQuery({ queryKey: queryKeys.wrappedPeriods(tz), queryFn: () => statisticsApi.wrappedPeriods(tz), staleTime: 5 * 60_000 });
  const years = periods.data?.items ?? [];
  const current = years.find((y) => y.year === year);
  if (years.length === 0) return null;
  const chip = (href: string, label: string, active: boolean) => (
    <Link
      key={href}
      href={href}
      aria-current={active ? "page" : undefined}
      className="rounded-full border px-3 py-1 text-xs font-medium outline-none transition-colors hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring aria-[current=page]:border-brand aria-[current=page]:bg-brand/10"
    >
      {label}
    </Link>
  );
  return (
    <nav aria-label="Other periods" className="grid gap-2">
      <div className="flex flex-wrap gap-1.5">{years.map((y) => chip(`/wrapped/${y.year}`, String(y.year), y.year === year && month === null))}</div>
      {current && current.months.some((m) => m.plays > 0) && (
        <div className="flex flex-wrap gap-1.5">
          {current.months.filter((m) => m.plays > 0).map((m) => chip(`/wrapped/${year}/${m.month}`, monthName(m.month).slice(0, 3), m.month === month))}
        </div>
      )}
    </nav>
  );
}

/** A year or month in review, built only from /statistics/wrapped. */
export function WrappedView({ year, month }: { year: number; month: number | null }) {
  const tz = useMemo(() => browserTimeZone(), []);
  const play = useStatPlayers();
  const wrapped = useQuery({ queryKey: queryKeys.wrapped(year, month, tz), queryFn: () => statisticsApi.wrapped(year, month ?? undefined, tz) });
  const isYear = month === null;
  const periodTitle = month === null ? String(year) : `${monthName(month)} ${year}`;
  const periodKey = isYear ? String(year) : `${year}-${String(month).padStart(2, "0")}`;
  const previousLabel = month === null ? String(year - 1) : month === 1 ? `December ${year - 1}` : monthName(month - 1);

  const header = (
    <div className="grid gap-3">
      <Link href={`/stats?period=${periodKey}`} className="flex w-fit items-center gap-1.5 rounded-sm text-sm text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring">
        <ArrowLeft className="size-4" aria-hidden /> Statistics for {periodTitle}
      </Link>
      <h1 className="text-3xl font-semibold tracking-[-0.03em] md:text-5xl">
        <span className="text-brand-text">Wrapped</span> {periodTitle}
      </h1>
      <PeriodLinks year={year} month={month} tz={tz} />
    </div>
  );

  if (wrapped.isPending) {
    return (
      <div className="grid gap-6 pt-6">
        {header}
        <Skeleton className="h-64 rounded-3xl" />
        <Skeleton className="h-64 rounded-3xl" />
      </div>
    );
  }
  if (wrapped.isError) {
    return (
      <div className="grid gap-6 pt-6">
        {header}
        <ErrorState error={wrapped.error} title="Couldn’t load your Wrapped" onRetry={() => void wrapped.refetch()} />
      </div>
    );
  }
  const w = wrapped.data;
  if (!w.available) {
    return (
      <div className="grid gap-6 pt-6">
        {header}
        <EmptyState icon={Gift} title={`Nothing to show for ${periodTitle}`} description="There are no plays in this period. Wrapped is built from your listening history." />
      </div>
    );
  }
  const change = percentChange(w.listening_ms, w.previous_listening_ms);
  const topArtist = w.top_artists[0];
  const tracks = w.top_tracks.map((t) => t.track);

  return (
    <div className="grid min-w-0 gap-6 pt-6" data-testid="wrapped">
      {header}

      <Slide label="Minutes" className="bg-[radial-gradient(ellipse_at_top_right,color-mix(in_oklab,var(--brand)_22%,transparent),transparent_60%)]" testId="wrapped-minutes">
        <Kicker icon={Clock}>Time listening</Kicker>
        <p className="text-6xl font-semibold tracking-tight tabular-nums md:text-8xl">{formatCount(w.minutes)}</p>
        <p className="text-lg text-muted-foreground">minutes of music, {formatCount(w.plays)} plays across {formatCount(w.tracks)} tracks and {formatCount(w.artists)} artists.</p>
        {change !== null && w.previous_listening_ms !== null && (
          <p className="flex items-center gap-2 text-sm">
            {change >= 0 ? <TrendingUp className="size-4" aria-hidden /> : <TrendingDown className="size-4" aria-hidden />}
            {change === 0
              ? `The same as ${previousLabel}.`
              : `${Math.abs(change)}% ${change > 0 ? "more" : "less"} than ${previousLabel} (${formatListening(w.previous_listening_ms)}).`}
          </p>
        )}
      </Slide>

      {topArtist && (
        <Slide label="Top artist" testId="wrapped-top-artist">
          <Kicker icon={Sparkles}>Your top artist</Kicker>
          <div className="flex min-w-0 flex-wrap items-center gap-6">
            <Artwork src={topArtist.artist.artwork_url} size={256} className="size-32 shrink-0 md:size-40" rounded="rounded-full" sizes="160px" />
            <div className="grid min-w-0 gap-1">
              <Link href={`/artists/${topArtist.artist.id}`} className="truncate rounded-sm text-3xl font-semibold tracking-tight outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring md:text-4xl">
                {topArtist.artist.name}
              </Link>
              <p className="text-muted-foreground">{playsAndTime(topArtist.plays, topArtist.listening_ms)}</p>
            </div>
          </div>
          {w.top_artists.length > 1 && (
            <ol className="grid gap-0.5" aria-label="Top artists">
              {w.top_artists.map((a, i) => (
                <RankedRow key={a.artist.id} rank={i + 1} href={`/artists/${a.artist.id}`} title={a.artist.name} meta={playsAndTime(a.plays, a.listening_ms)} artwork={a.artist.artwork_url} round onPlay={() => play.artist(a.artist.id)} />
              ))}
            </ol>
          )}
        </Slide>
      )}

      <div className="grid min-w-0 gap-6 lg:grid-cols-2">
        <Slide label="Top tracks" testId="wrapped-top-tracks">
          <Kicker icon={Sparkles}>Top tracks</Kicker>
          <div role="list" aria-label="Top tracks" className="grid min-w-0 gap-0.5">
            {w.top_tracks.map((t, i) => (
              <TrackRow key={t.track.id} track={t.track} number={i + 1} showArtwork onPlay={() => playTracks(tracks, i, { context: null })} />
            ))}
          </div>
        </Slide>
        <div className="grid min-w-0 content-start gap-6">
          {w.top_albums.length > 0 && (
            <Slide label="Top albums">
              <Kicker icon={Sparkles}>Top albums</Kicker>
              <ol className="grid gap-0.5" aria-label="Top albums">
                {w.top_albums.map((a, i) => (
                  <RankedRow key={a.album.id} rank={i + 1} href={`/albums/${a.album.id}`} title={a.album.title} subtitle={a.album.artist} meta={playsAndTime(a.plays, a.listening_ms)} artwork={a.album.artwork_url} onPlay={() => play.album(a.album.id)} />
                ))}
              </ol>
            </Slide>
          )}
          {w.top_genres.length > 0 && (
            <Slide label="Top genres">
              <Kicker icon={Sparkles}>Top genres</Kicker>
              <p className="text-sm text-muted-foreground">
                {diversityLabel(w.genre_diversity, w.genre_count)} · {formatCount(w.genre_count)} genre{w.genre_count === 1 ? "" : "s"} in all
              </p>
              <ol className="grid gap-2" aria-label="Top genres">
                {w.top_genres.map((g, i) => (
                  <li key={g.genre.id} className="grid gap-1">
                    <div className="flex items-center justify-between gap-3 text-sm">
                      <Link href={`/genres/${g.genre.id}`} className="truncate rounded-sm font-medium outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">
                        {i + 1}. {g.genre.name}
                      </Link>
                      <span className="shrink-0 text-xs tabular-nums text-muted-foreground">{Math.round(g.share * 100)}%</span>
                    </div>
                    <div className="h-1.5 rounded-full bg-muted" aria-hidden>
                      <div className="h-full rounded-full bg-chart" style={{ width: `${Math.max(2, g.share * 100)}%` }} />
                    </div>
                  </li>
                ))}
              </ol>
            </Slide>
          )}
        </div>
      </div>

      <div className="grid min-w-0 gap-6 md:grid-cols-2">
        <Slide label="When you listen" testId="wrapped-when">
          <Kicker icon={CalendarDays}>When you listen</Kicker>
          <dl className="grid gap-3">
            {w.top_hour !== null && (
              <div>
                <dt className="text-xs text-muted-foreground">Favourite hour</dt>
                <dd className="text-2xl font-semibold">{formatHourRange(w.top_hour, "en-US")}</dd>
              </div>
            )}
            {w.top_weekday !== null && (
              <div>
                <dt className="text-xs text-muted-foreground">Favourite day</dt>
                <dd className="text-2xl font-semibold">{weekdayName(w.top_weekday)}s</dd>
              </div>
            )}
            {w.busiest_day && (
              <div>
                <dt className="text-xs text-muted-foreground">Busiest day</dt>
                <dd className="text-2xl font-semibold">{formatDay(w.busiest_day.key)}</dd>
                <dd className="text-sm text-muted-foreground">{playsAndTime(w.busiest_day.plays, w.busiest_day.listening_ms)}</dd>
              </div>
            )}
            <div>
              <dt className="text-xs text-muted-foreground">Active days</dt>
              <dd className="text-2xl font-semibold">{formatCount(w.active_days)}</dd>
            </div>
          </dl>
        </Slide>
        <Slide label="Streak and discoveries" testId="wrapped-streak">
          <Kicker icon={Flame}>Streak and discoveries</Kicker>
          <dl className="grid gap-3">
            <div>
              <dt className="text-xs text-muted-foreground">Longest streak</dt>
              <dd className="text-2xl font-semibold">
                {w.longest_streak.days} day{w.longest_streak.days === 1 ? "" : "s"}
              </dd>
              {w.longest_streak.start && w.longest_streak.end && (
                <dd className="text-sm text-muted-foreground">
                  {formatDay(w.longest_streak.start)} – {formatDay(w.longest_streak.end)}
                </dd>
              )}
            </div>
            <div>
              <dt className="text-xs text-muted-foreground">New artists</dt>
              <dd className="text-2xl font-semibold">{formatCount(w.new_artists)}</dd>
              <dd className="text-sm text-muted-foreground">played for the first time ever</dd>
            </div>
            {w.first_play && (
              <div>
                <dt className="text-xs text-muted-foreground">First play of {periodTitle}</dt>
                <dd className="text-base font-semibold">
                  {w.first_play.track ? `${w.first_play.track.title} — ${w.first_play.track.artists.map((a) => a.name).join(", ")}` : "A track that’s no longer in the library"}
                </dd>
                <dd className="text-sm text-muted-foreground">{formatDate(w.first_play.played_at)}</dd>
              </div>
            )}
          </dl>
        </Slide>
      </div>

      {isYear && w.months.length > 0 && (
        <BarChart
          title={`${year}, month by month`}
          description="Listening time each month."
          data={chartData({ period: w.period, bucket: "month", items: w.months }, "month")}
          labelEvery={1}
          testId="wrapped-months"
        />
      )}

      <ShareCard wrapped={w} periodTitle={periodTitle} periodKey={periodKey} isYear={isYear} />
    </div>
  );
}

/** /wrapped: the years and months that have plays. */
export function WrappedIndex() {
  const tz = useMemo(() => browserTimeZone(), []);
  const periods = useQuery({ queryKey: queryKeys.wrappedPeriods(tz), queryFn: () => statisticsApi.wrappedPeriods(tz) });
  return (
    <div className="grid min-w-0 gap-6 pt-6">
      <h1 className="text-3xl font-semibold tracking-[-0.03em] md:text-5xl">
        <span className="text-brand-text">Wrapped</span>
      </h1>
      <p className="max-w-2xl text-muted-foreground">Your year or month in music, from your own listening history. Pick a period.</p>
      {periods.isPending ? (
        <Skeleton className="h-40 rounded-3xl" />
      ) : periods.isError ? (
        <ErrorState error={periods.error} title="Couldn’t load your listening periods" onRetry={() => void periods.refetch()} />
      ) : periods.data.items.length === 0 ? (
        <EmptyState icon={Gift} title="Nothing to wrap yet" description="Wrapped is built from your listening history. Play some music and come back." />
      ) : (
        <ul className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3" aria-label="Years">
          {periods.data.items.map((y) => (
            <li key={y.year} className="grid gap-3 rounded-3xl border bg-card p-5">
              <Link href={`/wrapped/${y.year}`} className="rounded-sm text-3xl font-semibold tracking-tight outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">
                {y.year}
              </Link>
              <p className="text-sm text-muted-foreground">{formatCount(y.plays)} plays</p>
              <div className="flex flex-wrap gap-1.5">
                {y.months
                  .filter((m) => m.plays > 0)
                  .map((m) => (
                    <Link key={m.month} href={`/wrapped/${y.year}/${m.month}`} className="rounded-full border px-2.5 py-1 text-xs outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring">
                      {monthName(m.month).slice(0, 3)}
                    </Link>
                  ))}
              </div>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
