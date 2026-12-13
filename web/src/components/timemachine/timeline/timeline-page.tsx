"use client";

/**
 * Sonara Time Machine (Phase 41), W1: the Timeline (`/time-machine/timeline`, §56.23). Zoom from all years (months per
 * year) to a year (days per month), a month (a calendar), a day (hours), or any dates; each view reads one bounded
 * answer from `GET /timemachine/timeline`, the previous view staying on screen while the next loads. The heatmap is a
 * keyboard grid (`./heat-grid.tsx`) with a legend and a table of the same data. Overlays (listening eras, life chapters)
 * and markers (milestones, memories, playlists made and changed, recovery points for people with `vault.use`) can each
 * be turned off. Selecting a cell shows its statistics and links into the experiences built for it. The place and the
 * selection live in the address (`?view=&at=&from=&to=&period=`), so Back and links work.
 */
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { ChevronLeft, ChevronRight, Hourglass } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useId, useMemo, useRef, useState } from "react";
import { CoverageNote } from "@/components/timemachine/shared/coverage-note";
import { TimeMachineOff } from "@/components/timemachine/time-machine-shell";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { disabledReason, retryUnlessDisabled, timeMachineApi, timeMachineKeys } from "@/lib/timemachine/api";
import { chapterColor } from "@/lib/timemachine/chapters";
import { countLabel } from "@/lib/timemachine/format";
import { useReducedMotion } from "@/lib/timemachine/motion";
import {
  calendarGrid,
  daysBetween,
  dayGrid,
  defaultMarkerSources,
  type Grid,
  type GridCell,
  gridCells,
  hourGrid,
  isLocalDay,
  MARKER_SOURCES,
  markersParam,
  markerText,
  MAX_DAY_RANGE,
  MAX_YEARS,
  monthGrid,
  monthWords,
  parsePlace,
  placeForSpec,
  placeQuery,
  placeRequest,
  placeSpec,
  placeStart,
  placeTitle,
  placeTrail,
  splitMarkers,
  stepPlace,
  type TimelinePlace,
} from "@/lib/timemachine/timeline";
import type { BucketState, LocalDay, Timeline, TimelineMarker } from "@/lib/timemachine/types";
import { GridLegend, GridTable, HeatGrid } from "./heat-grid";
import { PeriodStats } from "./period-stats";

const HREF = "/time-machine/timeline";

function buildGrid(place: TimelinePlace, timeline: Timeline, today: LocalDay, weekStarts: "monday" | "sunday"): { grid: Grid; corner: string } {
  const label = `Listening, ${placeTitle(place)}`;
  if (place.view === "day" && place.at) return { grid: hourGrid(timeline, place.at, label), corner: "Hours" };
  if (place.view === "month" && place.at) return { grid: calendarGrid(timeline, place.at, today, weekStarts, label), corner: "Week" };
  if (timeline.zoom === "year") return { grid: monthGrid(timeline, today, label), corner: "Year" };
  return { grid: dayGrid(timeline, today, label), corner: "Month" };
}

/** What a selected cell can open: a finer view, and in the years view its year. */
function opensFor(cell: GridCell | null, place: TimelinePlace): { place: TimelinePlace; label: string }[] {
  if (!cell?.opens) return [];
  const out: { place: TimelinePlace; label: string }[] = [];
  const target = cell.opens;
  const name = target.view === "month" ? monthWords(target.at ?? "") : target.view === "day" ? cell.name : (target.at ?? "");
  out.push({ place: target, label: `Open ${name}` });
  if (place.view === "years" && target.view === "month" && target.at) out.push({ place: { view: "year", at: target.at.slice(0, 4), from: null, to: null }, label: `Open ${target.at.slice(0, 4)}` });
  return out;
}

function MarkerToggles({ sources, onChange, canVault }: { sources: string[]; onChange: (next: string[]) => void; canVault: boolean }) {
  const id = useId();
  const offered = MARKER_SOURCES.filter((s) => !s.permission || canVault);
  return (
    <fieldset className="grid gap-2" data-testid="timeline-markers">
      <legend className="text-sm font-medium">Show on the timeline</legend>
      <div className="flex flex-wrap gap-x-5 gap-y-2">
        {offered.map((s) => {
          const checked = sources.includes(s.source);
          return (
            <div key={s.source} className="flex min-h-6 items-center gap-2">
              <Checkbox id={`${id}-${s.source}`} checked={checked} onCheckedChange={(v) => onChange(v === true ? [...sources, s.source] : sources.filter((x) => x !== s.source))} />
              <Label htmlFor={`${id}-${s.source}`} className="text-sm font-normal">
                {s.label}
              </Label>
            </div>
          );
        })}
      </div>
    </fieldset>
  );
}

function RangeForm({ place, today, onShow }: { place: TimelinePlace; today: LocalDay; onShow: (from: LocalDay, to: LocalDay) => void }) {
  const [from, setFrom] = useState(place.view === "range" ? (place.from ?? "") : "");
  const [to, setTo] = useState(place.view === "range" ? (place.to ?? "") : "");
  const [error, setError] = useState<string | null>(null);
  return (
    <form
      className="flex flex-wrap items-end gap-3"
      aria-label="Any dates"
      noValidate
      onSubmit={(e) => {
        e.preventDefault();
        if (!isLocalDay(from) || !isLocalDay(to)) return setError("Choose both days.");
        if (to < from) return setError("The last day is before the first.");
        if (to > today) return setError("Choose days up to today.");
        if (Number(to.slice(0, 4)) - Number(from.slice(0, 4)) >= MAX_YEARS) return setError(`Choose at most ${MAX_YEARS} years.`);
        setError(null);
        onShow(from, to);
      }}
    >
      <FormField label="From" className="w-40">
        {(control) => <Input {...control} type="date" value={from} max={today} onChange={(e) => setFrom(e.target.value)} data-testid="timeline-range-from" />}
      </FormField>
      <FormField label="To" className="w-40" error={error}>
        {(control) => <Input {...control} type="date" value={to} max={today} onChange={(e) => setTo(e.target.value)} data-testid="timeline-range-to" />}
      </FormField>
      <Button type="submit" variant="outline" data-testid="timeline-range-show">
        Show these dates
      </Button>
      <p className="basis-full text-xs text-muted-foreground">Up to two years shows days; longer ranges show months.</p>
    </form>
  );
}

function MarkerList({ markers, grid, onPick }: { markers: TimelineMarker[]; grid: Grid; onPick: (cell: GridCell) => void }) {
  if (markers.length === 0) return null;
  const cells = gridCells(grid);
  const sorted = [...markers].sort((a, b) => a.day.localeCompare(b.day));
  const { overlays, points } = splitMarkers(sorted);
  const row = (m: TimelineMarker, i: number) => {
    const cell = cells.find((c) => c.start <= m.day && c.end >= m.day && c.spec === c.key);
    return (
      <li key={`${m.kind}-${m.id ?? i}-${m.day}`} className="flex flex-wrap items-baseline gap-x-2">
        {m.kind === "chapter" && m.id && <span aria-hidden className="inline-block size-2.5 shrink-0 self-center rounded-full" style={{ background: chapterColor(m.id) }} />}
        {cell ? (
          <button type="button" className="text-left underline-offset-4 hover:underline focus-visible:underline focus-visible:outline-none" onClick={() => onPick(cell)}>
            {markerText(m)}
          </button>
        ) : (
          <span>{markerText(m)}</span>
        )}
      </li>
    );
  };
  return (
    <section aria-labelledby="timeline-markers-title" className="grid gap-2" data-testid="timeline-marker-list">
      <h3 id="timeline-markers-title" className="text-sm font-semibold">
        In this view
      </h3>
      <ul className="grid gap-1 text-sm">
        {overlays.map(row)}
        {points.map(row)}
      </ul>
    </section>
  );
}

export function TimelinePage() {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const user = useCurrentUser();
  const canVault = hasPermission(user, "vault.use");
  const reduced = useReducedMotion();
  const helpId = useId();
  const place = useMemo(() => parsePlace(params), [params]);
  const selected = params.get("period");
  const [sources, setSources] = useState<string[]>(() => defaultMarkerSources(canVault));
  const focusAfter = useRef(false);

  const periods = useQuery({ queryKey: timeMachineKeys.periods, queryFn: timeMachineApi.periods, retry: retryUnlessDisabled });
  const prefs = useQuery({ queryKey: timeMachineKeys.preferences, queryFn: timeMachineApi.preferences, retry: retryUnlessDisabled });
  const today = periods.data?.today ?? null;
  const request = today ? placeRequest(place, today, periods.data?.first_day ?? null) : null;
  const markers = markersParam(sources);
  // The answer carries the place it was read for, so the previous view stays whole while the next one loads.
  const timeline = useQuery({
    queryKey: [...timeMachineKeys.timeline, place.view, request?.zoom, request?.start, request?.end, markers.join(",")],
    queryFn: async () => ({ place, data: await timeMachineApi.timeline({ ...request!, markers }) }),
    enabled: request !== null && Boolean(periods.data?.first_day),
    placeholderData: keepPreviousData,
    retry: retryUnlessDisabled,
  });
  const weekStarts = prefs.data?.week_starts ?? "monday";
  const shown = useMemo(() => (timeline.data && today ? buildGrid(timeline.data.place, timeline.data.data, today, weekStarts) : null), [timeline.data, today, weekStarts]);

  const go = (next: TimelinePlace, period: string | null = null, keyboard = false) => {
    focusAfter.current = keyboard;
    router.push(`${pathname}${placeQuery(next, period)}`, { scroll: false });
  };
  const select = (cell: GridCell) => router.replace(`${pathname}${placeQuery(place, cell.spec === cell.key ? cell.spec : null)}`, { scroll: false });

  const error = periods.error ?? timeline.error;
  const reason = disabledReason(error);
  if (reason) return <TimeMachineOff reason={reason} />;
  if (periods.isError) return <ErrorState error={periods.error} title="Couldn’t load the timeline" onRetry={() => void periods.refetch()} />;
  if (periods.isPending || !today) return <ListSkeleton rows={5} />;
  if (!periods.data.first_day) {
    return <EmptyState icon={Hourglass} title="Nothing to look back on yet" description="The timeline fills in as you listen. Play some music, or import your listening history in the Migration center." />;
  }

  const trail = placeTrail(place);
  const prev = stepPlace(place, -1);
  const next = stepPlace(place, 1);
  const nextStart = next ? placeStart(next) : null;
  const selectedCell = shown && selected ? (gridCells(shown.grid).find((c) => c.key === selected) ?? null) : null;
  const statsSpec = selected && placeForSpec(selected) ? selected : place.view === "day" ? placeSpec(place) : selected ?? placeSpec(place);
  const states = shown ? Array.from(new Set(gridCells(shown.grid).map((c) => c.state))) : ([] as BucketState[]);
  const answer = timeline.isPlaceholderData ? null : (timeline.data?.data ?? null);
  const dayPrecision = place.view === "day" ? (answer?.day_precision ?? []).reduce((n, d) => n + d.plays, 0) : 0;
  const longRange = place.view === "range" && place.from && place.to && daysBetween(place.from, place.to) > MAX_DAY_RANGE;

  return (
    <div className="grid min-w-0 gap-5" data-testid="timeline-page">
      <div className="grid gap-1">
        <h2 className="text-lg font-semibold tracking-tight">Timeline</h2>
        <p className="text-sm text-muted-foreground">Your listening through the years. Select a cell to see what you played then; open it to zoom in.</p>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-3">
        <nav aria-label="Timeline zoom">
          <ol className="flex flex-wrap items-center gap-1 text-sm">
            {trail.map((t, i) => {
              const last = i === trail.length - 1;
              return (
                <li key={i} className="flex items-center gap-1">
                  {i > 0 && <ChevronRight aria-hidden className="size-3.5 text-muted-foreground" />}
                  {last ? (
                    <span aria-current="page" className="font-semibold">
                      {t.label}
                    </span>
                  ) : (
                    <Link href={`${HREF}${placeQuery(t.place)}`} className="rounded px-1 text-muted-foreground underline-offset-4 hover:text-foreground hover:underline focus-visible:outline-2 focus-visible:outline-ring" data-testid="timeline-crumb">
                      {t.label}
                    </Link>
                  )}
                </li>
              );
            })}
          </ol>
        </nav>
        {prev && next && (
          <div className="flex gap-1">
            <Button variant="outline" size="sm" onClick={() => go(prev)} data-testid="timeline-prev">
              <ChevronLeft aria-hidden /> Earlier
            </Button>
            <Button variant="outline" size="sm" onClick={() => go(next)} disabled={nextStart !== null && nextStart > today} data-testid="timeline-next">
              Later <ChevronRight aria-hidden />
            </Button>
          </div>
        )}
      </div>

      <section aria-labelledby="timeline-view-title" className="grid min-w-0 gap-3 rounded-2xl border border-border/70 bg-muted/20 p-4 sm:p-5" aria-busy={timeline.isFetching}>
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h3 id="timeline-view-title" className="text-base font-semibold tracking-tight">
            {placeTitle(place)}
          </h3>
          {timeline.isFetching && (
            <p className="text-xs text-muted-foreground" role="status">
              Loading…
            </p>
          )}
        </div>
        <p id={helpId} className="text-xs text-muted-foreground">
          Arrow keys move between cells. Enter selects a cell; Enter again opens it.
        </p>
        {timeline.isError && !reason && <ErrorState error={timeline.error} title="Couldn’t load this part of the timeline" onRetry={() => void timeline.refetch()} />}
        {!shown && timeline.isPending && <ListSkeleton rows={4} />}
        {shown && (
          <HeatGrid
            key={shown.grid.label}
            grid={shown.grid}
            corner={shown.corner}
            selected={selected}
            onSelect={select}
            onOpen={(p) => go(p, null, true)}
            reducedMotion={reduced}
            takeFocus={() => {
              const take = focusAfter.current;
              focusAfter.current = false;
              return take;
            }}
            describedBy={helpId}
            compact={shown.corner === "Month"}
          />
        )}
        {shown && <GridLegend states={states} showMarkers={sources.length > 0} />}
        {longRange && <p className="text-xs text-muted-foreground">These dates span more than two years, so the timeline shows months. The first and last months may hold days outside them.</p>}
        {dayPrecision > 0 && <p className="text-xs text-muted-foreground">{countLabel(dayPrecision, "play")} that day {dayPrecision === 1 ? "is" : "are"} known only to the day, so {dayPrecision === 1 ? "it isn’t" : "they aren’t"} in any hour.</p>}
        {answer && answer.warnings.length > 0 && <CoverageNote warnings={answer.warnings} />}
        {shown && (
          <details className="rounded-xl" data-testid="timeline-table-toggle">
            <summary className="cursor-pointer text-sm font-medium outline-none focus-visible:ring-2 focus-visible:ring-ring">Show as a table</summary>
            <div className="mt-2">
              <GridTable grid={shown.grid} />
            </div>
          </details>
        )}
      </section>

      <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_16rem]">
        <div className="grid min-w-0 content-start gap-4">
          {statsSpec ? (
            <PeriodStats key={statsSpec} spec={statsSpec} today={today} opens={opensFor(selectedCell, place)} onOpen={(p) => go(p, null, true)} />
          ) : (
            <p className="rounded-2xl border border-dashed p-4 text-sm text-muted-foreground" data-testid="timeline-select-hint">
              Select a month to see what you played then, or open a year.
            </p>
          )}
        </div>
        <div className="grid content-start gap-4">
          <MarkerToggles sources={sources} onChange={setSources} canVault={canVault} />
          {shown && timeline.data && <MarkerList markers={timeline.data.data.markers} grid={shown.grid} onPick={select} />}
          <RangeForm key={`${place.from}-${place.to}`} place={place} today={today} onShow={(from, to) => go({ view: "range", at: null, from, to })} />
        </div>
      </div>
    </div>
  );
}
