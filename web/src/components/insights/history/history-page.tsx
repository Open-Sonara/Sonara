"use client";

/**
 * Sonara Insights (Phase 43), W1: the history (`/insights/history`): every play, newest first, with when it was, how much of
 * it was heard, how it ended and where it came from. What wasn't recorded says so. The period, the filter and the words that
 * are looked for are in the address; other pages lead here with the plays behind a number.
 */
import { type InfiniteData, useQueryClient } from "@tanstack/react-query";
import { History, Search, Trash2 } from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { Input } from "@/components/ui/input";
import { EmptyState } from "@/components/ui/states";
import { insightsKeys } from "@/lib/insights/keys";
import { insightsPageBuilt } from "@/lib/insights/nav";
import { periodText } from "@/lib/insights/period";
import { useDataset, useInsightsStatus } from "@/lib/insights/use-insights";
import { listeningApi, listeningKeys } from "@/lib/insights/w1/api";
import { MOST_WORDS, pickedOf, wordsOf, withPicked } from "@/lib/insights/w1/history";
import type { HistoryAnswer, PlayedRecording } from "@/lib/insights/w1/types";
import { askOf, usePages } from "@/lib/insights/w1/use-page";
import { dayText, OUTCOMES, plays, within } from "@/lib/insights/w1/words";
import { DATA_QUALITY } from "@/lib/insights/w3/data";
import { daysText } from "@/lib/insights/w4/periods";
import { deletePlaysHref } from "@/lib/insights/w5/deleting";
import { playTracks } from "@/lib/library/play";
import { formatCount, formatListening } from "@/lib/stats/stats";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { ExportButton } from "../export-dialog";
import { Answered, MoreRows, SmallPrint, TEXT_LINK, warningTexts } from "../listening/common";
import { useAddress } from "../listening/use-address";
import { NoHistory, RecordingOff } from "../parts";
import { PlaylistButton } from "../playlist-dialog";
import { InsightsToolbar } from "../toolbar";
import { type InsightsView, useInsightsView } from "../use-view";
import { PlayRow } from "./play-row";
import { RemovePlay } from "./remove-play";

/** As many songs go on after the one somebody plays. */
const QUEUED = 100;

const rowId = (play: Pick<PlayedRecording, "id">) => `play-${play.id}`;

/** The plays by day, in the order they came. `from`: where a day begins in the whole list. */
export function byDay(items: readonly PlayedRecording[]): { day: string; from: number; plays: PlayedRecording[] }[] {
  const out: { day: string; from: number; plays: PlayedRecording[] }[] = [];
  for (const [i, play] of items.entries()) {
    const last = out[out.length - 1];
    if (last?.day === play.day) last.plays.push(play);
    else out.push({ day: play.day, from: i, plays: [play] });
  }
  return out;
}

/** "170 starts, 141 of them long enough to count as plays, and 8 h 51 min of listening." */
export function historyText({ starts, plays: counted, listened_ms }: NonNullable<HistoryAnswer["totals"]>): string {
  const heard = listened_ms > 0 ? `, and ${formatListening(listened_ms)} of listening` : "";
  if (starts === counted) return `${plays(counted)}${heard}.`;
  return `${formatCount(starts)} ${starts === 1 ? "start" : "starts"}, ${formatCount(counted)} of them long enough to count as ${counted === 1 ? "a play" : "plays"}${heard}.`;
}

/** The text field keeps what is typed; the address follows when somebody stops typing, and the field follows the address. */
function SearchField({ value, onChange }: { value: string; onChange: (text: string) => void }) {
  const [typed, setTyped] = useState(value);
  const settled = useDebouncedValue(typed, 350);
  const sent = useRef(value);
  useEffect(() => {
    const { text } = wordsOf(settled);
    if (text === sent.current) return;
    sent.current = text;
    onChange(text);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- only what was typed is sent on
  }, [settled]);
  useEffect(() => {
    if (value === sent.current) return;
    sent.current = value;
    setTyped(value); // back and forward, or another link to this page
  }, [value]);
  const { left } = wordsOf(typed);
  return (
    <div className="grid min-w-0 flex-1 gap-1 @md:max-w-xs @md:min-w-56">
      <div className="relative">
        <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
        <Input type="search" aria-label="Search your history" aria-describedby={left ? "history-words" : undefined} placeholder="Title, artist or album" className="h-9 pl-8" maxLength={200} value={typed} onChange={(e) => setTyped(e.target.value)} />
      </div>
      {left > 0 && (
        <p id="history-words" className="text-xs text-muted-foreground">
          Only the first {MOST_WORDS} words are looked for.
        </p>
      )}
    </div>
  );
}

const ALL = "all";
const SEVERAL = "several";

/** One field of the filter as a choice of its own. */
function Pick({ view, field, label, all, names }: { view: InsightsView; field: string; label: string; all: string; names: Record<string, string> }) {
  const values = useDataset("listening")?.dimensions.find((d) => d.key === field)?.values;
  const options = values?.length ? values.map((v) => ({ value: v.id, label: v.label })) : Object.entries(names).map(([value, text]) => ({ value, label: text }));
  const picked = pickedOf(view.filter, field);
  const known = picked === null || options.some((o) => o.value === picked);
  return (
    <SelectField
      aria-label={label}
      className="h-9 w-full @md:w-44"
      value={picked === null ? ALL : known ? picked : SEVERAL}
      onValueChange={(next) => next !== SEVERAL && view.setFilter(withPicked(view.filter, field, next === ALL ? null : next))}
      options={[{ value: ALL, label: all }, ...(known ? [] : [{ value: SEVERAL, label: "As in the filter" }]), ...options]}
    />
  );
}

export function HistoryPage() {
  const view = useInsightsView("listening");
  const status = useInsightsStatus().data;
  const zone = status?.timezone ?? "UTC";
  const client = useQueryClient();
  const { params, change } = useAddress();
  const { text } = wordsOf(params.get("q") ?? "");
  const ask = askOf(view);
  const asked = ask && { period: ask.period, filters: ask.filters };
  const key = listeningKeys.history(asked, text);
  const answer = usePages(key, asked && ((cursor, signal) => listeningApi.history(asked, text, cursor, signal)));
  const [removing, setRemoving] = useState<PlayedRecording | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const next = useRef<string | null>(null);

  const items = answer.pages.flatMap((p) => p.items);
  const tracks = Object.assign({}, ...answer.pages.map((p) => p.tracks)) as HistoryAnswer["tracks"];
  if (status && status.history.first_day === null) return <NoHistory status={status} />;

  const playFrom = (index: number) => {
    const songs = items.slice(index).flatMap((p) => (p.track_id && tracks[p.track_id] ? [tracks[p.track_id]] : []));
    playTracks(songs.slice(0, QUEUED), 0, { source: { kind: "insights" } });
  };
  const removed = (play: PlayedRecording) => {
    const at = items.findIndex((p) => p.id === play.id);
    const after = items[at + 1] ?? items[at - 1];
    next.current = after ? rowId(after) : "";
    // The row goes now; what else rests on it (the totals, other pages) is asked for again.
    client.setQueryData<InfiniteData<HistoryAnswer>>(key, (old) => old && { ...old, pages: old.pages.map((p) => ({ ...p, items: p.items.filter((i) => i.id !== play.id) })) });
    void client.invalidateQueries({ queryKey: insightsKeys.numbers });
    setRemoving(null);
  };
  // After removing a row the focus goes on to the next one, not to the top of the page.
  const onClosed = (event: Event) => {
    if (next.current === null) return;
    event.preventDefault();
    (document.getElementById(next.current) ?? heading.current)?.focus();
    next.current = null;
  };

  const first = answer.data;
  const days = byDay(items);
  // “All time” chooses nothing: part of it is meant.
  const shown = first && ask && !("preset" in ask.period && ask.period.preset === "lifetime") ? { first_day: first.period.from, last_day: first.period.to } : {};
  return (
    <div className="@container grid min-w-0 grid-cols-1 gap-6" data-testid="insights-history">
      <div className="grid min-w-0 gap-3">
        <InsightsToolbar view={view} labels={first?.labels} compare={false} />
        <div className="flex min-w-0 flex-wrap items-start gap-2" role="search" aria-label="Your history">
          <SearchField value={text} onChange={(q) => change({ q: q || null })} />
          <div className="grid w-full gap-2 @2xs:grid-cols-2 @md:flex @md:w-auto">
            <Pick view={view} field="outcome" label="How it ended" all="However it ended" names={OUTCOMES} />
            <Pick view={view} field="origin" label="Where it was played" all="Played anywhere" names={{ sonara: "Played in Sonara", imported: "Imported" }} />
          </div>
        </div>
      </div>
      {status && !status.recording && <RecordingOff />}

      <div className="flex min-w-0 flex-wrap items-end justify-between gap-x-4 gap-y-3">
        <div className="grid min-w-0 gap-0.5">
          <h2 ref={heading} tabIndex={-1} className="rounded-sm text-lg font-semibold tracking-tight text-balance outline-none focus-visible:ring-2 focus-visible:ring-ring" data-testid="insights-period-name">
            {first ? `What you played, ${within(first.period.label)}` : "What you played"}
          </h2>
          <p className="text-xs text-pretty text-muted-foreground" data-testid="history-totals">
            {first ? `${daysText(first.period.from, first.period.to)}. ${first.totals ? historyText(first.totals) : text ? `Plays with “${text}” in the title, the artist or the album.` : ""}` : " "}
          </p>
        </div>
        {items.length > 0 && ask && (
          <div className="flex flex-wrap gap-2">
            {/* A playlist is made of a filter, which can't hold words that are looked for. */}
            {!text && <PlaylistButton size="sm" source={{ items: { dataset: "listening", period: ask.period, ...(ask.filters ? { filters: ask.filters } : {}) } }} name={`What I played, ${periodText(ask.period).toLowerCase()}`} />}
            <ExportButton size="sm" canCreate={status?.can_create ?? false} ask={{ kind: "history", period: ask.period }} name="Listening history" />
          </div>
        )}
      </div>

      <Answered answer={answer} title="your history" rows={10}>
        {(data) =>
          items.length === 0 && data.kept_since && !text && !view.filter ? (
            <EmptyState
              icon={History}
              title="Only sums are kept of these days"
              description={`Single plays are kept from ${dayText(data.kept_since, { weekday: false })} on. What you played before still counts in every number.`}
              action={
                <Button variant="outline" onClick={() => view.setPeriod({ preset: "last_30" })}>
                  Show the last 30 days
                </Button>
              }
            />
          ) : items.length === 0 ? (
            <EmptyState
              icon={History}
              title={text || view.filter ? "Nothing like this in your history" : "No listening in this period"}
              description={text ? `No play in these days has “${text}” in its title, artist or album${view.filter ? " and matches the filter" : ""}.` : view.filter ? "Nothing you played in these days matches the filter." : "Choose a longer period to see older listening."}
              action={
                <div className="flex flex-wrap justify-center gap-2">
                  {(text || view.filter) && (
                    <Button variant="outline" onClick={() => change({ q: null, filter: null })}>
                      {text && view.filter ? "Remove the words and the filter" : text ? "Remove the words" : "Remove the filter"}
                    </Button>
                  )}
                  <Button variant="outline" onClick={() => view.setPeriod({ preset: "lifetime" })}>
                    Show all time
                  </Button>
                </div>
              }
            />
          ) : (
            <>
              <div className="grid min-w-0 gap-5" data-testid="history-list">
                {days.map((d) => (
                  <section key={d.day} className="grid min-w-0 gap-1.5" aria-label={dayText(d.day)}>
                    <h3 className="text-sm font-semibold">{dayText(d.day)}</h3>
                    <ol className="grid min-w-0 gap-0.5 rounded-2xl sm:border sm:bg-card sm:p-2">
                      {d.plays.map((play, i) => (
                        <PlayRow
                          key={play.id}
                          id={rowId(play)}
                          play={play}
                          zone={zone}
                          onPlay={play.track_id && tracks[play.track_id] ? () => playFrom(d.from + i) : undefined}
                          actions={
                            <Button variant="outline" size="sm" onClick={() => setRemoving(play)} data-testid="play-remove">
                              <Trash2 aria-hidden /> Remove this play
                            </Button>
                          }
                        />
                      ))}
                    </ol>
                  </section>
                ))}
              </div>
              <MoreRows more={answer.more} shown={items.length} noun="plays" />
              <SmallPrint notes={[...(data.kept_since ? [`The list begins on ${dayText(data.kept_since, { weekday: false })}: of older plays only sums are kept.${data.totals ? " The numbers above count them." : ""}`] : []), "“Not recorded” in a play’s details: Sonara didn’t keep this yet when it was played, or the service it was imported from doesn’t say.", ...warningTexts(data.warnings)]} />
            </>
          )
        }
      </Answered>

      <p className="flex flex-wrap gap-x-4 gap-y-1 text-sm">
        <Link href={DATA_QUALITY} className={TEXT_LINK}>
          What is known about your plays
        </Link>
        {insightsPageBuilt("retention") && (
          <Link href={deletePlaysHref(shown)} className={TEXT_LINK}>
            Delete part of your history
          </Link>
        )}
      </p>
      {removing && <RemovePlay play={removing} zone={zone} onClose={() => setRemoving(null)} onRemoved={removed} onClosed={onClosed} />}
    </div>
  );
}
