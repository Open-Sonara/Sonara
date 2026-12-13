"use client";

/**
 * Sonara Time Machine (Phase 41), W1: On This Day (`/time-machine/on-this-day`, `GET /timemachine/on-this-day`). A date
 * (today in your time zone by default) and how many days around it count as "nearby"; then every earlier year with
 * something to show, newest first: what you played that day, what you played in the days around it (apart, never mixed
 * in), albums and artists first known that day, listening sessions, your playlists made or changed and favorites
 * added. Each year and all years together play, shuffle, queue and save as a playlist; "Keep as a soundtrack" freezes
 * the day as a soundtrack. Years left out are listed with why (no plays recorded, history paused, left out by your
 * settings, no data at all), never "you didn't listen".
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CalendarDays, Hourglass, Save } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useId, useState } from "react";
import { toast } from "sonner";
import { CoverageNote } from "@/components/timemachine/shared/coverage-note";
import { ItemActions, type SavedPlaylist } from "@/components/timemachine/shared/item-actions";
import { ItemList } from "@/components/timemachine/shared/item-list";
import { ShareButton } from "@/components/timemachine/sharing/share-dialog";
import { TimeMachineOff } from "@/components/timemachine/time-machine-shell";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { errorMessage } from "@/lib/api/errors";
import { disabledReason, retryUnlessDisabled, timeMachineApi, timeMachineKeys } from "@/lib/timemachine/api";
import { countLabel, formatDay, formatListening } from "@/lib/timemachine/format";
import { isPlayableItem } from "@/lib/timemachine/items";
import { MAX_TRACKS, mixesApi, mixPath } from "@/lib/timemachine/mixes";
import { timeMachinePageBuilt } from "@/lib/timemachine/nav";
import {
  allExactItems,
  dateWords,
  hasExtras,
  MISSING_REASON_TEXT,
  missingYears,
  onThisDayApi,
  onThisDayEvidence,
  onThisDayKeys,
  type OnThisDay,
  type OnThisDayYear,
  yearRunText,
  yearsAgoText,
} from "@/lib/timemachine/on-this-day";
import { sessionTimes, sourcesText } from "@/lib/timemachine/sessions";
import { isLocalDay } from "@/lib/timemachine/timeline";

const WINDOW_OPTIONS = [
  { value: "pref", label: "Your setting" },
  { value: "0", label: "The date only" },
  ...Array.from({ length: 7 }, (_, i) => ({ value: String(i + 1), label: `${countLabel(i + 1, "day")} either side` })),
];

function useOnThisDayParams() {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const rawDate = params.get("date");
  const rawWindow = params.get("window");
  const date = isLocalDay(rawDate) ? rawDate : null;
  const parsed = rawWindow !== null && /^[0-7]$/.test(rawWindow) ? Number(rawWindow) : null;
  const set = (next: { date?: string | null; window?: number | null }) => {
    const q = new URLSearchParams(params.toString());
    const d = next.date === undefined ? date : next.date;
    const w = next.window === undefined ? parsed : next.window;
    if (d) q.set("date", d);
    else q.delete("date");
    if (w !== null && w !== undefined) q.set("window", String(w));
    else q.delete("window");
    const text = q.toString();
    router.replace(text ? `${pathname}?${text}` : pathname, { scroll: false });
  };
  return { date, window: parsed, set };
}

function Counts({ year }: { year: OnThisDayYear }) {
  const e = year.exact;
  const parts = [countLabel(e.plays, "play"), countLabel(e.recordings, "recording")];
  if (e.listened_ms > 0) parts.push(formatListening(e.listened_ms));
  if (e.unknown_durations > 0) parts.push(`${countLabel(e.unknown_durations, "play")} without a known length`);
  return <p className="text-sm text-muted-foreground">{e.plays > 0 ? parts.join(" · ") : "No plays on the date itself."}</p>;
}

function Extras({ year, tz }: { year: OnThisDayYear; tz: string }) {
  const sessionsBuilt = timeMachinePageBuilt("sessions");
  const fav = year.favorites;
  return (
    <div className="grid gap-4 sm:grid-cols-2">
      {year.albums.length > 0 && (
        <section className="grid content-start gap-1.5" aria-label={`Albums first known on that day in ${year.year}`}>
          <h4 className="text-sm font-medium">Albums first known that day</h4>
          <ul className="grid gap-1 text-sm">
            {year.albums.map((a) => (
              <li key={a.id}>
                <Link href={`/albums/${a.id}`} className="font-medium underline-offset-4 hover:underline focus-visible:underline">
                  {a.title}
                </Link>
                {a.artist && <span className="text-muted-foreground"> · {a.artist}</span>}
              </li>
            ))}
          </ul>
        </section>
      )}
      {year.artists.length > 0 && (
        <section className="grid content-start gap-1.5" aria-label={`Artists first known on that day in ${year.year}`}>
          <h4 className="text-sm font-medium">Artists first known that day</h4>
          <ul className="grid gap-1 text-sm">
            {year.artists.map((a) => (
              <li key={a.milestone_id}>
                <Link href={`/artists/${a.artist_id}`} className="font-medium underline-offset-4 hover:underline focus-visible:underline">
                  {a.name}
                </Link>
                {a.precision !== "day" && <span className="text-muted-foreground"> · the date is approximate</span>}
              </li>
            ))}
          </ul>
        </section>
      )}
      {year.sessions.length > 0 && (
        <section className="grid content-start gap-1.5" aria-label={`Listening sessions on that day in ${year.year}`}>
          <h4 className="text-sm font-medium">Listening sessions</h4>
          <ul className="grid gap-1 text-sm">
            {year.sessions.map((s) => {
              const text = `${sessionTimes(s, tz)} · ${countLabel(s.plays, "play")}`;
              return (
                <li key={s.id}>
                  {sessionsBuilt ? (
                    <Link href={`/time-machine/sessions/${s.id}`} className="font-medium underline-offset-4 hover:underline focus-visible:underline">
                      {text}
                    </Link>
                  ) : (
                    <span className="font-medium">{text}</span>
                  )}
                  <span className="text-muted-foreground"> · {sourcesText(s)}</span>
                </li>
              );
            })}
          </ul>
        </section>
      )}
      {year.playlists.length > 0 && (
        <section className="grid content-start gap-1.5" aria-label={`Your playlists on that day in ${year.year}`}>
          <h4 className="text-sm font-medium">Your playlists</h4>
          <ul className="grid gap-1 text-sm">
            {year.playlists.map((p) => (
              <li key={p.id}>
                <Link href={`/playlists/${p.id}`} className="font-medium underline-offset-4 hover:underline focus-visible:underline">
                  {p.name}
                </Link>
                <span className="text-muted-foreground"> · {p.created ? "made that day" : `changed that day (${countLabel(p.changes, "change")})`}</span>
              </li>
            ))}
          </ul>
        </section>
      )}
      {(fav.items.length > 0 || fav.albums.length > 0 || fav.artists.length > 0) && (
        <section className="grid content-start gap-1.5 sm:col-span-2" aria-label={`Favorites added on that day in ${year.year}`}>
          <h4 className="text-sm font-medium">Favorites added that day</h4>
          {(fav.albums.length > 0 || fav.artists.length > 0) && (
            <ul className="flex flex-wrap gap-x-3 gap-y-1 text-sm">
              {fav.albums.map((a) => (
                <li key={a.id}>
                  <Link href={`/albums/${a.id}`} className="underline-offset-4 hover:underline focus-visible:underline">
                    {a.title}
                  </Link>
                  {a.artist && <span className="text-muted-foreground"> · {a.artist}</span>}
                </li>
              ))}
              {fav.artists.map((a) => (
                <li key={a.id}>
                  <Link href={`/artists/${a.id}`} className="underline-offset-4 hover:underline focus-visible:underline">
                    {a.name}
                  </Link>
                </li>
              ))}
            </ul>
          )}
          {fav.items.length > 0 && <ItemList items={fav.items} label={`Favorites added on that day in ${year.year}`} contextId={`on-this-day:${year.date}:favorites`} numbering="index" evidence={false} showAlbum={false} />}
        </section>
      )}
    </div>
  );
}

function YearSection({ year, tz }: { year: OnThisDayYear; tz: string }) {
  const headingId = useId();
  const label = `${dateWords(year.date)} ${year.year}`;
  const nearby = year.nearby;
  return (
    <section aria-labelledby={headingId} className="grid min-w-0 gap-3 rounded-2xl border border-border/70 bg-muted/20 p-4 sm:p-5" data-testid="otd-year" data-year={year.year}>
      <div className="grid gap-0.5">
        <h3 id={headingId} className="text-base font-semibold tracking-tight">
          {year.year} <span className="font-normal text-muted-foreground">· {yearsAgoText(year.years_ago)}</span>
        </h3>
        {year.mapped_from_leap_day && <p className="text-xs text-muted-foreground">{year.year} had no 29 February, so this is 28 February.</p>}
        <Counts year={year} />
      </div>
      {year.exact.items.length > 0 && (
        <>
          <ItemActions items={year.exact.items} label={label} contextId={`on-this-day:${year.date}`} playlistName={`On This Day: ${label}`} />
          <ItemList
            items={year.exact.items}
            label={`Played on ${label}`}
            contextId={`on-this-day:${year.date}`}
            numbering="index"
            evidence={(item) => onThisDayEvidence(item, "day")}
            limit={20}
            testId="otd-exact"
          />
        </>
      )}
      {nearby && nearby.items.length > 0 && (
        <details className="group grid gap-2 rounded-xl border border-border/70 bg-background/50 p-3" data-testid="otd-nearby">
          <summary className="cursor-pointer text-sm font-medium outline-none focus-visible:ring-2 focus-visible:ring-ring">
            In the days around it ({formatDay(nearby.from)} – {formatDay(nearby.to)}): {countLabel(nearby.plays, "play")}
          </summary>
          <div className="mt-3 grid gap-3">
            <ItemActions items={nearby.items} label={`Around ${label}`} contextId={`on-this-day:${year.date}:nearby`} playlistName={`Around ${label}`} />
            <ItemList items={nearby.items} label={`Played around ${label}`} contextId={`on-this-day:${year.date}:nearby`} numbering="index" evidence={(item) => onThisDayEvidence(item, "nearby")} limit={20} />
          </div>
        </details>
      )}
      {hasExtras(year) && <Extras year={year} tz={tz} />}
    </section>
  );
}

function KeepButton({ data, includeNearby }: { data: OnThisDay; includeNearby: boolean }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const keep = useMutation({
    mutationFn: () => mixesApi.saveOnThisDay({ date: data.day, window: data.window, include_nearby: includeNearby, max_tracks: 50 }),
    onSuccess: (out) => {
      void queryClient.invalidateQueries({ queryKey: timeMachineKeys.mixes });
      toast.success(`Kept “${out.mix.name}” as a soundtrack`);
      router.push(mixPath(out.mix.id));
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t keep On This Day.")),
  });
  if (!timeMachinePageBuilt("soundtracks")) return null;
  return (
    <Button variant="outline" size="lg" className="h-11 gap-2 rounded-full px-4" onClick={() => keep.mutate()} disabled={keep.isPending} data-testid="otd-keep">
      <Save className="size-4" aria-hidden /> {keep.isPending ? "Keeping…" : "Keep as a soundtrack"}
    </Button>
  );
}

export function OnThisDayPage() {
  const { date, window, set } = useOnThisDayParams();
  const [includeNearby, setIncludeNearby] = useState(false);
  const nearbyId = useId();
  const query = useQuery({ queryKey: onThisDayKeys.day(date, window), queryFn: () => onThisDayApi.get({ date, window }), retry: retryUnlessDisabled });
  const coverage = useQuery({ queryKey: timeMachineKeys.coverage, queryFn: timeMachineApi.coverage, retry: retryUnlessDisabled, enabled: query.isSuccess });
  const [draft, setDraft] = useState<string | null>(null);

  if (query.isError) {
    const reason = disabledReason(query.error);
    if (reason) return <TimeMachineOff reason={reason} />;
  }
  const data = query.data;
  const today = data?.today ?? null;
  const shownDate = draft ?? date ?? data?.day ?? "";
  const items = data ? allExactItems(data) : [];
  const runs = data ? missingYears(data, coverage.data) : [];
  const playable = items.filter(isPlayableItem).length;
  const allLabel = data ? `On This Day, ${dateWords(data.day)}` : "On This Day";
  // what a share of "today's" On This Day holds: today, with your nearby-days setting (keep another date to share it)
  const shareToday = data !== undefined && data.day === data.today && window === null;
  const saveAll = async (name: string): Promise<SavedPlaylist> => {
    if (!data) throw new Error("not loaded");
    const out = await mixesApi.saveOnThisDay({
      date: data.day,
      window: data.window,
      include_nearby: includeNearby,
      max_tracks: Math.min(MAX_TRACKS, Math.max(50, items.length)),
      save_playlist: true,
      playlist_name: name,
      name,
    });
    const saved = out.playlist;
    if (!saved) throw new Error("The playlist wasn’t made.");
    return { playlist_id: saved.playlist_id, name, added: saved.added, left_out: saved.skipped.length + saved.hidden };
  };

  return (
    <div className="grid min-w-0 gap-5" data-testid="otd-page">
      <div className="grid gap-1">
        <h2 className="text-lg font-semibold tracking-tight">On This Day</h2>
        <p className="text-sm text-muted-foreground">What you played on a date in earlier years, as Sonara’s listening history knows it.</p>
      </div>
      <form
        className="flex flex-wrap items-end gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          if (draft && isLocalDay(draft) && (!today || draft <= today)) {
            set({ date: draft });
            setDraft(null);
          }
        }}
      >
        <FormField label="Date" className="w-44" error={draft && today && draft > today ? "Choose a date up to today." : null}>
          {(control) => <Input {...control} type="date" value={shownDate} max={today ?? undefined} onChange={(e) => setDraft(e.target.value)} data-testid="otd-date" />}
        </FormField>
        <FormField label="Nearby days" className="w-52" hint={data && window === null ? `Your setting: ${data.window === 0 ? "the date only" : `${countLabel(data.window, "day")} either side`}` : undefined}>
          {(control) => <SelectField {...control} value={window === null ? "pref" : String(window)} onValueChange={(v) => set({ window: v === "pref" ? null : Number(v) })} options={WINDOW_OPTIONS} />}
        </FormField>
        <Button type="submit" variant="outline" disabled={!draft || draft === (date ?? data?.day)}>
          Show
        </Button>
        {date && (
          <Button
            type="button"
            variant="ghost"
            onClick={() => {
              setDraft(null);
              set({ date: null });
            }}
          >
            <CalendarDays aria-hidden /> Today
          </Button>
        )}
      </form>

      {query.isPending && <ListSkeleton rows={4} />}
      {query.isError && !disabledReason(query.error) && <ErrorState error={query.error} title="Couldn’t load On This Day" onRetry={() => void query.refetch()} />}

      {data && (
        <>
          <div className="grid gap-3 rounded-2xl border border-border/70 bg-muted/30 p-4 sm:p-5" data-testid="otd-summary">
            <h3 className="text-base font-semibold tracking-tight">
              {dateWords(data.day)} in earlier years
              {data.day !== data.today && <span className="font-normal text-muted-foreground"> · {formatDay(data.day, "long")}</span>}
            </h3>
            <p className="text-sm text-muted-foreground">
              {data.years.length === 0
                ? "No earlier year has plays on or around this date."
                : `${countLabel(data.years.length, "year")} with plays on or around this date${data.window > 0 ? ` (up to ${countLabel(data.window, "day")} either side)` : ""}.`}
              {data.first_known && ` Your listening history starts on ${formatDay(data.first_known, "long")}.`}
            </p>
            {data.warnings.length > 0 && <CoverageNote warnings={data.warnings} variant="compact" />}
            {(data.hidden > 0 || data.skipped > 0) && (
              <p className="text-xs text-muted-foreground">
                {data.hidden > 0 && `${countLabel(data.hidden, "recording")} hidden by your library restrictions. `}
                {data.skipped > 0 && `${countLabel(data.skipped, "recording")} that can’t be played now left out by your settings.`}
              </p>
            )}
            {items.length > 0 && (
              <div className="grid gap-2">
                <ItemActions
                  items={items}
                  label={allLabel}
                  contextId={`on-this-day:${data.day}`}
                  playlistName={allLabel}
                  onSave={saveAll}
                  saveNote={`Saves On This Day as a soundtrack and a new playlist: ${countLabel(playable, "playable recording")} from every year${includeNearby ? " and the days around the date" : ""}. Recordings that can’t be played now keep their place when Sonara knows them, and are left out otherwise.`}
                  extraButtons={
                    <>
                      <KeepButton data={data} includeNearby={includeNearby} />
                      {shareToday && <ShareButton subject={{ kind: "on_this_day", id: null }} name={allLabel} size="sm" />}
                    </>
                  }
                />
                {data.window > 0 && (
                  <div className="flex items-center gap-2">
                    <Checkbox id={nearbyId} checked={includeNearby} onCheckedChange={(v) => setIncludeNearby(v === true)} />
                    <Label htmlFor={nearbyId} className="text-sm font-normal">
                      Include the days around it when keeping or saving
                    </Label>
                  </div>
                )}
              </div>
            )}
          </div>

          {data.years.length === 0 && runs.length === 0 && (
            <EmptyState
              icon={Hourglass}
              title="Nothing on this date yet"
              description={data.first_known ? "Your listening history doesn’t reach an earlier year on this date." : "Sonara has no listening history yet. Play some music, or import your history in the Migration center."}
            />
          )}

          <div className="grid gap-4" data-testid="otd-years">
            {data.years.map((y) => (
              <YearSection key={y.year} year={y} tz={data.tz} />
            ))}
          </div>

          {runs.length > 0 && (
            <section aria-labelledby="otd-missing" className="grid gap-2" data-testid="otd-missing">
              <h3 id="otd-missing" className="text-sm font-semibold">
                Years not shown
              </h3>
              <ul className="grid gap-1 text-sm">
                {runs.map((r) => (
                  <li key={`${r.from}-${r.reason}`}>
                    <span className="font-medium tabular-nums">{yearRunText(r)}</span>
                    <span className="text-muted-foreground">: {MISSING_REASON_TEXT[r.reason]}</span>
                  </li>
                ))}
              </ul>
            </section>
          )}
        </>
      )}
    </div>
  );
}
