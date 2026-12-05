"use client";

/**
 * Sonara Watch (Phase 37), WN: `/watch/calendar`, the release calendar (§53.10). Month (a keyboard grid: arrow keys
 * move between days, Page Up/Down between months, Home/End to the week's ends, Enter shows the day), week, agenda,
 * timeline (the next 12 months) and recently released; on a phone the month is a list. Dates known only to a month or
 * a year are in "Sometime in …" bands, never on a day. Filters: whose releases, how sure the date is, the type,
 * what's in your library, music videos.
 */
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { CalendarDays, ChevronLeft, ChevronRight, Film, Library } from "lucide-react";
import Link from "next/link";
import { type KeyboardEvent, useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Label } from "@/components/ui/label";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { cn } from "@/lib/utils";
import { watchKeys, watchPreferencesApi } from "@/lib/watch/api";
import {
  addDays,
  bandLabel,
  type CalendarBand,
  type CalendarDay,
  type CalendarFilters,
  dateLabel,
  dayHeading,
  isoDay,
  lastDayOfMonth,
  type LocalAlbum,
  MONTHS,
  monthGrid,
  monthOf,
  notifyApi,
  notifyKeys,
  shiftMonth,
  todayIn,
  WEEKDAYS_MONDAY,
  WEEKDAYS_SUNDAY,
  weekStart,
} from "@/lib/watch/notify";
import type { ReleaseSummary } from "@/lib/watch/types";
import { NotifyIntro, ReleaseRow, RemindButton, useReminderMap } from "./common";

export type CalendarViewKind = "month" | "week" | "agenda" | "timeline" | "recent";
type WeekStarts = "monday" | "sunday";

export const VIEWS: { value: CalendarViewKind; label: string }[] = [
  { value: "month", label: "Month" },
  { value: "week", label: "Week" },
  { value: "agenda", label: "Agenda" },
  { value: "timeline", label: "Timeline" },
  { value: "recent", label: "Recently released" },
];

/** The days a view shows (inclusive) and its title. */
export function calendarRange(view: CalendarViewKind, anchor: string, weekStarts: WeekStarts, today: string): { start: string; end: string; title: string } {
  const { year, month } = monthOf(anchor);
  if (view === "month") {
    const weeks = monthGrid(year, month, weekStarts);
    return { start: weeks[0][0], end: weeks[weeks.length - 1][6], title: `${MONTHS[month - 1]} ${year}` };
  }
  if (view === "agenda") return { start: isoDay(year, month, 1), end: lastDayOfMonth(year, month), title: `${MONTHS[month - 1]} ${year}` };
  if (view === "week") {
    const start = weekStart(anchor, weekStarts);
    const end = addDays(start, 6);
    return { start, end, title: `${dateLabel(start, "day")} – ${dateLabel(end, "day")}` };
  }
  if (view === "timeline") return { start: today, end: addDays(today, 365), title: "The next 12 months" };
  return { start: addDays(today, -30), end: today, title: "The last 30 days" };
}

/** Where Previous/Next go from `anchor` (timeline and recently released don't move). */
export function shiftAnchor(view: CalendarViewKind, anchor: string, by: -1 | 1): string {
  if (view === "week") return addDays(anchor, 7 * by);
  if (view === "month" || view === "agenda") {
    const { year, month } = monthOf(anchor);
    const next = shiftMonth(year, month, by);
    return isoDay(next.year, next.month, 1);
  }
  return anchor;
}

/** The day the grid's focus moves to for a key, or null for keys the grid doesn't handle. */
export function moveFocus(day: string, key: string, weekStarts: WeekStarts): string | null {
  switch (key) {
    case "ArrowLeft":
      return addDays(day, -1);
    case "ArrowRight":
      return addDays(day, 1);
    case "ArrowUp":
      return addDays(day, -7);
    case "ArrowDown":
      return addDays(day, 7);
    case "Home":
      return weekStart(day, weekStarts);
    case "End":
      return addDays(weekStart(day, weekStarts), 6);
    case "PageUp":
    case "PageDown": {
      const { year, month } = monthOf(day);
      const next = shiftMonth(year, month, key === "PageUp" ? -1 : 1);
      const last = Number(lastDayOfMonth(next.year, next.month).slice(8, 10));
      return isoDay(next.year, next.month, Math.min(Number(day.slice(8, 10)), last));
    }
    default:
      return null;
  }
}

type Scope = "all" | "followed" | "monitored";
type Sureness = "all" | "confirmed" | "provisional";
type Have = "all" | "acquired" | "missing";

function filtersOf(scope: Scope, sureness: Sureness, type: string, have: Have, videos: boolean): CalendarFilters {
  return {
    followed: scope === "followed" ? true : undefined,
    monitored: scope === "monitored" ? true : undefined,
    confirmed: sureness === "all" ? undefined : sureness === "confirmed",
    primary_type: type === "all" ? undefined : [type],
    acquired: have === "acquired" ? true : undefined,
    missing: have === "missing" ? true : undefined,
    videos: videos || undefined,
  };
}

function itemCount(day: CalendarDay | undefined): number {
  return day ? day.releases.length + day.videos.length + day.albums.length : 0;
}

function AlbumRow({ album }: { album: LocalAlbum }) {
  return (
    <li className="flex flex-wrap items-center justify-between gap-2 px-4 py-3" data-testid="calendar-album">
      <div className="grid min-w-0 gap-0.5">
        <Link href={`/albums/${album.album_id}`} className="truncate font-medium underline-offset-4 hover:underline focus-visible:underline">
          {album.title}
        </Link>
        <p className="text-xs text-muted-foreground">{album.artist_name ?? "Unknown artist"} · in your library</p>
      </div>
      <span className="text-sm tabular-nums text-muted-foreground">{dateLabel(album.date, album.precision)}</span>
    </li>
  );
}

function DayItems({ day, reminders }: { day: CalendarDay; reminders: ReturnType<typeof useReminderMap> }) {
  return (
    <ul className="divide-y rounded-2xl border bg-card" aria-label={`Expected ${dayHeading(day.day)}`}>
      {day.releases.map((r) => (
        <ReleaseRow key={r.release_group_id} release={r} showDate={false} actions={<RemindButton release={r} reminders={reminders.get(r.release_group_id) ?? []} />} />
      ))}
      {day.albums.map((a) => (
        <AlbumRow key={a.album_id} album={a} />
      ))}
      {day.videos.map((v) => (
        <li key={String(v.id)} className="flex items-center gap-2 px-4 py-3 text-sm" data-testid="calendar-video">
          <Film className="size-4 text-muted-foreground" aria-hidden />
          <span className="min-w-0 truncate">
            Music video found: {v.title}
            {v.channel ? ` · ${v.channel}` : ""}
          </span>
        </li>
      ))}
    </ul>
  );
}

function DayList({ days, reminders, withYear = false, emptyDays = false }: { days: CalendarDay[]; reminders: ReturnType<typeof useReminderMap>; withYear?: boolean; emptyDays?: boolean }) {
  return (
    <div className="grid gap-4">
      {days.map((d) => (
        <section key={d.day} aria-labelledby={`day-${d.day}`} className="grid gap-2" data-testid="calendar-day" data-day={d.day}>
          <h4 id={`day-${d.day}`} className="text-sm font-medium">
            {dayHeading(d.day, withYear)}
          </h4>
          {itemCount(d) > 0 ? <DayItems day={d} reminders={reminders} /> : emptyDays && <p className="text-sm text-muted-foreground">Nothing expected.</p>}
        </section>
      ))}
    </div>
  );
}

function Bands({ bands, reminders, title = "Dates not yet known to the day" }: { bands: CalendarBand[]; reminders: ReturnType<typeof useReminderMap>; title?: string }) {
  if (bands.length === 0) return null;
  return (
    <section aria-labelledby="calendar-bands" className="grid gap-3" data-testid="calendar-bands">
      <h3 id="calendar-bands" className="text-sm font-semibold">
        {title}
      </h3>
      {bands.map((b) => (
        <div key={b.label} className="grid gap-2" data-testid="calendar-band" data-label={b.label}>
          <h4 className="text-sm font-medium">{bandLabel(b.label)}</h4>
          <ul className="divide-y rounded-2xl border border-dashed bg-card" aria-label={bandLabel(b.label)}>
            {b.releases.map((r) => (
              <ReleaseRow key={r.release_group_id} release={r} actions={<RemindButton release={r} reminders={reminders.get(r.release_group_id) ?? []} />} />
            ))}
            {b.albums.map((a) => (
              <AlbumRow key={a.album_id} album={a} />
            ))}
          </ul>
        </div>
      ))}
    </section>
  );
}

/** One line of a day cell: the release's title, then its artist. */
function cellLabel(r: ReleaseSummary): string {
  return r.artist_name ? `${r.title} – ${r.artist_name}` : r.title;
}

function MonthGrid({
  year,
  month,
  weekStarts,
  days,
  today,
  selected,
  onSelect,
  onNavigate,
}: {
  year: number;
  month: number;
  weekStarts: WeekStarts;
  days: Map<string, CalendarDay>;
  today: string;
  selected: string | null;
  onSelect: (day: string) => void;
  onNavigate: (day: string) => void;
}) {
  const weeks = monthGrid(year, month, weekStarts);
  const inMonth = (d: string) => monthOf(d).month === month && monthOf(d).year === year;
  const [focusDay, setFocusDay] = useState<string>(() => (selected && inMonth(selected) ? selected : inMonth(today) ? today : isoDay(year, month, 1)));
  const grid = useRef<HTMLTableElement>(null);
  const moved = useRef(false);
  const visibleFocus = weeks.some((w) => w.includes(focusDay)) ? focusDay : isoDay(year, month, 1);
  useEffect(() => {
    if (!moved.current) return;
    moved.current = false;
    grid.current?.querySelector<HTMLElement>(`[data-day="${visibleFocus}"]`)?.focus();
  }, [visibleFocus]);
  const onKeyDown = (event: KeyboardEvent<HTMLTableCellElement>, day: string) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      onSelect(day);
      return;
    }
    const next = moveFocus(day, event.key, weekStarts);
    if (!next) return;
    event.preventDefault();
    moved.current = true;
    setFocusDay(next);
    if (!weeks.some((w) => w.includes(next)) || !inMonth(next)) onNavigate(next);
  };
  const names = weekStarts === "monday" ? WEEKDAYS_MONDAY : WEEKDAYS_SUNDAY;
  return (
    <table ref={grid} role="grid" aria-label={`${MONTHS[month - 1]} ${year}`} className="hidden w-full table-fixed border-separate border-spacing-1 sm:table" data-testid="calendar-month">
      <thead>
        <tr>
          {names.map((n) => (
            <th key={n} scope="col" className="pb-1 text-left text-xs font-medium text-muted-foreground">
              {n}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {weeks.map((week) => (
          <tr key={week[0]}>
            {week.map((d) => {
              const entry = days.get(d);
              const count = itemCount(entry);
              const titles = [...(entry?.releases ?? []).map(cellLabel), ...(entry?.albums ?? []).map((a) => a.title), ...(entry?.videos ?? []).map((v) => `Video: ${v.title}`)];
              const label = `${dayHeading(d, true)}${d === today ? ", today" : ""}: ${count === 0 ? "nothing expected" : `${count} expected, ${titles.join("; ")}`}`;
              return (
                <td
                  key={d}
                  role="gridcell"
                  data-day={d}
                  tabIndex={d === visibleFocus ? 0 : -1}
                  aria-selected={d === selected}
                  onClick={() => {
                    setFocusDay(d);
                    onSelect(d);
                  }}
                  onKeyDown={(e) => onKeyDown(e, d)}
                  className={cn(
                    "h-24 cursor-pointer rounded-lg border bg-card p-1.5 align-top outline-none focus-visible:ring-2 focus-visible:ring-ring",
                    !inMonth(d) && "bg-muted/40 text-muted-foreground",
                    d === selected && "border-primary",
                  )}
                >
                  {/* The cell's name comes from this text, not aria-label: the visible number and titles (hidden from
                      assistive technology) aren't a contiguous part of the full sentence, which axe's
                      label-content-name-mismatch requires of an aria-label. */}
                  <span className="sr-only">{label}</span>
                  <span className={cn("inline-grid size-6 place-items-center rounded-full text-xs tabular-nums", d === today && "bg-primary font-semibold text-primary-foreground")} aria-hidden>
                    {Number(d.slice(8, 10))}
                  </span>
                  <span className="mt-0.5 grid gap-0.5" aria-hidden>
                    {titles.slice(0, 2).map((t, i) => (
                      <span key={i} className="truncate rounded bg-accent px-1 text-[0.7rem] leading-4">
                        {t}
                      </span>
                    ))}
                    {titles.length > 2 && <span className="text-[0.7rem] text-muted-foreground">+{titles.length - 2} more</span>}
                  </span>
                </td>
              );
            })}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** Timeline entries in order: each month's days, then that month's band; a year's band after its months. */
export function timelineGroups(days: CalendarDay[], bands: CalendarBand[]): { label: string; days: CalendarDay[]; bands: CalendarBand[] }[] {
  const keyed: { key: string; group: string; day?: CalendarDay; band?: CalendarBand }[] = [
    ...days.map((d) => ({ key: d.day, group: d.day.slice(0, 7), day: d })),
    ...bands.map((b) => (b.precision === "month" ? { key: `${b.label}-99`, group: b.label, band: b } : { key: `${b.label}-13`, group: b.label, band: b })),
  ].sort((a, b) => (a.key < b.key ? -1 : a.key > b.key ? 1 : 0));
  const groups: { label: string; days: CalendarDay[]; bands: CalendarBand[] }[] = [];
  for (const entry of keyed) {
    const label = entry.group.length === 4 ? `Sometime in ${entry.group}` : dateLabel(entry.group, "month");
    let last = groups[groups.length - 1];
    if (!last || last.label !== label) {
      last = { label, days: [], bands: [] };
      groups.push(last);
    }
    if (entry.day) last.days.push(entry.day);
    if (entry.band) last.bands.push(entry.band);
  }
  return groups;
}

export function ReleaseCalendarPage() {
  const prefs = useQuery({ queryKey: watchKeys.preferences, queryFn: watchPreferencesApi.get, retry: false });
  const [viewChoice, setView] = useState<CalendarViewKind | null>(null);
  const [anchor, setAnchor] = useState(() => todayIn(undefined));
  const [selected, setSelected] = useState<string | null>(null);
  const [scopeChoice, setScope] = useState<Scope | null>(null);
  const [sureness, setSureness] = useState<Sureness>("all");
  const [type, setType] = useState("all");
  const [have, setHave] = useState<Have>("all");
  const [videosChoice, setVideos] = useState<boolean | null>(null);
  const [bandsChoice, setBands] = useState<boolean | null>(null);
  const calendarPrefs = prefs.data?.calendar;
  const view = viewChoice ?? calendarPrefs?.view ?? "month";
  const weekStarts: WeekStarts = calendarPrefs?.week_starts ?? "monday";
  const scope: Scope = scopeChoice ?? (calendarPrefs?.followed_only ? "followed" : "all");
  const videos = videosChoice ?? calendarPrefs?.include_videos ?? false;
  const showBands = bandsChoice ?? calendarPrefs?.show_provisional ?? true;
  const [zone, setZone] = useState<string | undefined>(undefined);
  const today = todayIn(zone);
  const range = calendarRange(view, anchor, weekStarts, today);
  const filters = filtersOf(scope, sureness, type, have, videos);
  const data = useQuery({
    queryKey: notifyKeys.calendar(range.start, range.end, filters),
    queryFn: () => notifyApi.calendar(range.start, range.end, filters),
    placeholderData: keepPreviousData,
    enabled: !prefs.isPending,
  });
  const reminders = useReminderMap();
  // The calendar's days are the person's (the server says which zone): "today" follows it once known.
  const timezone = data.data?.timezone;
  if (timezone && timezone !== zone) setZone(timezone);
  const byDay = new Map((data.data?.days ?? []).map((d) => [d.day, d]));
  const { year, month } = monthOf(anchor);
  const moves = view !== "timeline" && view !== "recent";
  const unit = view === "week" ? "week" : "month";
  const daysWithItems = (data.data?.days ?? []).filter((d) => itemCount(d) > 0);
  const bands = showBands ? (data.data?.bands ?? []) : [];
  const nothing = daysWithItems.length === 0 && bands.length === 0;

  return (
    <div className="grid min-w-0 gap-4" data-testid="release-calendar-page">
      <NotifyIntro
        title="Release calendar"
        description="Releases of artists you follow or monitor, and releases you set reminders for, on the day they’re expected in your time zone. A date known only to the month or year is shown as “Sometime in …”, never on a day."
      />
      <div className="flex flex-wrap items-center gap-1" role="group" aria-label="Calendar view">
        {VIEWS.map((v) => (
          <Button key={v.value} variant={v.value === view ? "secondary" : "ghost"} size="sm" className="h-9" aria-pressed={v.value === view} onClick={() => setView(v.value)}>
            {v.label}
          </Button>
        ))}
      </div>
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4" role="group" aria-label="Filter the calendar">
        <FormField label="Whose releases">
          {(control) => (
            <SelectField
              {...control}
              value={scope}
              onValueChange={setScope}
              options={[
                { value: "all", label: "Everything you follow or monitor" },
                { value: "followed", label: "Artists you follow" },
                { value: "monitored", label: "What you monitor" },
              ]}
            />
          )}
        </FormField>
        <FormField label="Dates">
          {(control) => (
            <SelectField
              {...control}
              value={sureness}
              onValueChange={setSureness}
              options={[
                { value: "all", label: "Any date" },
                { value: "confirmed", label: "Confirmed days only" },
                { value: "provisional", label: "Unconfirmed or not yet a day" },
              ]}
            />
          )}
        </FormField>
        <FormField label="Type">
          {(control) => (
            <SelectField
              {...control}
              value={type}
              onValueChange={setType}
              options={[
                { value: "all", label: "Every type" },
                { value: "album", label: "Albums" },
                { value: "ep", label: "EPs" },
                { value: "single", label: "Singles" },
              ]}
            />
          )}
        </FormField>
        <FormField label="Your library">
          {(control) => (
            <SelectField
              {...control}
              value={have}
              onValueChange={setHave}
              options={[
                { value: "all", label: "In it or not" },
                { value: "acquired", label: "Already in your library" },
                { value: "missing", label: "Out and missing" },
              ]}
            />
          )}
        </FormField>
      </div>
      <div className="flex flex-wrap gap-x-6 gap-y-2">
        <div className="flex items-center gap-2">
          <Switch id="calendar-bands-switch" checked={showBands} onCheckedChange={setBands} />
          <Label htmlFor="calendar-bands-switch">Show dates known only to the month or year</Label>
        </div>
        <div className="flex items-center gap-2">
          <Switch id="calendar-videos-switch" checked={videos} onCheckedChange={setVideos} />
          <Label htmlFor="calendar-videos-switch">Music videos on the day they were found</Label>
        </div>
      </div>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-base font-semibold" aria-live="polite" data-testid="calendar-title">
          {range.title}
        </h3>
        {moves && (
          <div className="flex items-center gap-1">
            <Button variant="outline" size="icon" aria-label={`Previous ${unit}`} onClick={() => setAnchor(shiftAnchor(view, anchor, -1))}>
              <ChevronLeft aria-hidden />
            </Button>
            <Button variant="outline" className="h-8" onClick={() => setAnchor(today)}>
              Today
            </Button>
            <Button variant="outline" size="icon" aria-label={`Next ${unit}`} onClick={() => setAnchor(shiftAnchor(view, anchor, 1))}>
              <ChevronRight aria-hidden />
            </Button>
          </div>
        )}
      </div>
      {data.data?.local_only && (
        <p className="flex items-center gap-2 rounded-xl border bg-muted/40 px-3 py-2 text-sm" data-testid="calendar-local-only">
          <Library className="size-4 shrink-0 text-muted-foreground" aria-hidden />
          There’s no catalog data for you yet, so this shows the albums in your library by their tagged dates. Follow or monitor artists to see what’s coming.
        </p>
      )}
      {videos && data.data?.videos_unavailable && <p className="text-sm text-muted-foreground">Music videos aren’t available on this server yet.</p>}
      {data.isPending || prefs.isPending ? (
        <ListSkeleton rows={5} />
      ) : data.isError ? (
        <ErrorState error={data.error} title="Couldn’t load the calendar" onRetry={() => void data.refetch()} />
      ) : (
        <div className="grid gap-5">
          {view === "month" && (
            <>
              <MonthGrid
                year={year}
                month={month}
                weekStarts={weekStarts}
                days={byDay}
                today={today}
                selected={selected}
                onSelect={setSelected}
                onNavigate={(d) => {
                  setAnchor(d);
                  setSelected(null);
                }}
              />
              {selected && byDay.has(selected) ? (
                <section aria-labelledby="calendar-selected" className="hidden gap-2 sm:grid" aria-live="polite" data-testid="calendar-selected-day">
                  <h4 id="calendar-selected" className="text-sm font-medium">
                    {dayHeading(selected, true)}
                  </h4>
                  <DayItems day={byDay.get(selected) as CalendarDay} reminders={reminders} />
                </section>
              ) : (
                selected && (
                  <p className="hidden text-sm text-muted-foreground sm:block" aria-live="polite">
                    Nothing expected on {dayHeading(selected, true)}.
                  </p>
                )
              )}
              <div className="sm:hidden">
                {daysWithItems.filter((d) => monthOf(d.day).month === month).length ? (
                  <DayList days={daysWithItems.filter((d) => monthOf(d.day).month === month)} reminders={reminders} />
                ) : (
                  <p className="text-sm text-muted-foreground">Nothing expected on a known day this month.</p>
                )}
              </div>
              <Bands bands={bands} reminders={reminders} />
            </>
          )}
          {view === "week" && (
            <>
              <DayList days={Array.from({ length: 7 }, (_, i) => byDay.get(addDays(range.start, i)) ?? { day: addDays(range.start, i), releases: [], videos: [], albums: [] })} reminders={reminders} emptyDays />
              <Bands bands={bands} reminders={reminders} />
            </>
          )}
          {view === "agenda" &&
            (nothing ? (
              <EmptyState icon={CalendarDays} title="Nothing expected this month" description="Releases you follow, monitor or set reminders for show up here on their day." />
            ) : (
              <>
                <DayList days={daysWithItems} reminders={reminders} />
                <Bands bands={bands} reminders={reminders} />
              </>
            ))}
          {view === "timeline" &&
            (nothing ? (
              <EmptyState icon={CalendarDays} title="Nothing on the way" description="Follow or monitor artists, and their releases with a date ahead show up here." />
            ) : (
              <ol className="grid gap-6" aria-label="The next 12 months" data-testid="calendar-timeline">
                {timelineGroups(daysWithItems, bands).map((g) => (
                  <li key={g.label} className="grid gap-3 border-l-2 pl-4">
                    <h4 className="text-sm font-semibold">{g.label}</h4>
                    {g.days.length > 0 && <DayList days={g.days} reminders={reminders} withYear />}
                    {g.bands.length > 0 && <Bands bands={g.bands} reminders={reminders} title={g.label.startsWith("Sometime") ? "Not yet known to the month" : "Not yet known to the day"} />}
                  </li>
                ))}
              </ol>
            ))}
          {view === "recent" &&
            (daysWithItems.length === 0 ? (
              <EmptyState icon={CalendarDays} title="Nothing came out lately" description="Releases from the last 30 days of what you follow or monitor show up here." />
            ) : (
              <DayList days={[...daysWithItems].reverse()} reminders={reminders} withYear />
            ))}
        </div>
      )}
    </div>
  );
}
