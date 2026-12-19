"use client";

/**
 * Sonara Insights (Phase 43), W1: what the numbers of two to four periods are made of: the most played of the first with their
 * plays in the others, who is new, back or gone, and how the parts of genres and versions moved. With more than two periods
 * the lists are about the first and one of the others, which can be chosen.
 */
import { type ReactNode, useState } from "react";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { insightsPageBuilt } from "@/lib/insights/nav";
import type { CompareSection, FilterNode, InsightsComparison, Period, Span } from "@/lib/insights/types";
import { type CompareRow, dataOf, knownOthers, libraryRows, signedAmount, soundRows, spansOf, topRows } from "@/lib/insights/w1/compare";
import type { ArtistsSection, NameList, ShiftsSection } from "@/lib/insights/w1/types";
import { plays, within } from "@/lib/insights/w1/words";
import { formatCount } from "@/lib/stats/stats";
import type { Behind } from "../behind/behind-sheet";
import { historyHref, Named, Section } from "../listening/common";
import { PlaylistButton } from "../playlist-dialog";
import { CompareTable, type TableRow } from "./compare-table";

/** Rows of a list of names before "Show all"; paper has all of them. */
const SHOWN = 5;

type Open = (behind: Behind) => void;

export const daysOf = (span: Pick<Span, "from" | "to">): Period => ({ from: span.from, to: span.to });

/** What opens behind a number of one column: the plays of that period. */
function behindOf(title: string, span: Span, drill: FilterNode | null): Behind {
  const question = { dataset: "listening", metrics: ["plays"], period: daysOf(span) };
  return { title, question, drill, from: span.label, plays: insightsPageBuilt("history") ? historyHref(question, drill) : undefined };
}

export function measureRows(rows: readonly CompareRow[], spans: readonly Span[], onOpen?: Open): TableRow[] {
  return rows.map((r) => ({
    key: r.key,
    label: r.label,
    name: r.label,
    explain: r.definition,
    estimated: r.estimated,
    value: r.value,
    others: r.others,
    onOpen: onOpen && r.outcome !== undefined ? (column) => onOpen(behindOf(r.label, spans[column], r.outcome ? { field: "outcome", op: "eq", value: r.outcome } : null)) : undefined,
  }));
}

/** Why a section has nothing to show, in words. */
function NotThere({ status, message }: Pick<CompareSection, "status" | "message">) {
  const text = status === "empty" ? "Nothing in these periods." : (message ?? (status === "too_heavy" ? "This takes too long to count while you wait. Choose shorter periods." : "This couldn’t be counted."));
  return <p className="text-sm text-muted-foreground">{text}</p>;
}

/** `songs`: the first answer, which has the tracks. */
export function CompareParts({ data, songs, onOpen }: { data: InsightsComparison; songs: InsightsComparison; onOpen: Open }) {
  const spans = spansOf(data);
  const [chosen, setAgainst] = useState(0);
  const against = Math.min(chosen, spans.length - 2);
  const find = (key: string) => data.sections.find((s) => s.key === key);
  const picker = (about: string) =>
    spans.length > 2 && (
      <SelectField
        aria-label={`${about}: compare ${within(spans[0].label)} with`}
        className="h-9 w-44 print:hidden"
        value={String(against)}
        onValueChange={(v) => setAgainst(Number(v))}
        options={spans.slice(1).map((s, i) => ({ value: String(i), label: `With ${within(s.label)}` }))}
      />
    );
  const [artists, albums, genres, versions] = ["artists", "albums", "genres", "versions"].map(find);
  const tracks = songs.sections.find((s) => s.key === "tracks");
  const sound = soundRows(find("sound"));
  const library = libraryRows(find("library")).filter((r) => r.value !== null || r.others.some((o) => o.before !== null));
  const known = knownOthers(songs);
  const names = dataOf<ArtistsSection>(artists)[against];
  return (
    <div className="grid min-w-0 grid-cols-1 gap-10">
      {artists && (
        <Section title="Artists" description={`The most played in ${within(spans[0].label)}, with their plays in each period.`} testId="compare-artists">
          <Top section={artists} dimension="artist" noun="artists" spans={spans} onOpen={onOpen} />
          {names && <ArtistChanges data={names} known={known[against] ?? true} now={spans[0]} then={spans[against + 1]} picker={picker("Artists")} />}
        </Section>
      )}
      {tracks && (
        <Section title="Tracks" testId="compare-tracks">
          <Top section={tracks} dimension="track" noun="tracks" spans={spans} onOpen={onOpen} />
        </Section>
      )}
      {albums && (
        <Section title="Albums" testId="compare-albums">
          <Top section={albums} dimension="album" noun="albums" spans={spans} onOpen={onOpen} />
        </Section>
      )}
      {genres && <Shifts title="Genres" section={genres} entity="genre" noun="genre" spans={spans} against={against} picker={picker("Genres")} testId="compare-genres" />}
      {versions && versions.status !== "empty" && <Shifts title="Versions" section={versions} entity="version" noun="kind of version" spans={spans} against={against} picker={picker("Versions")} testId="compare-versions" />}
      {sound.length > 0 && (
        <Section title="Sound" description="Averages over the plays whose file was analysed." testId="compare-sound">
          <CompareTable caption="The sound side by side" first="Average" spans={spans} rows={measureRows(sound, spans)} testId="compare-sound-table" />
        </Section>
      )}
      {library.length > 0 && (
        <Section title="Your library" description="What was added in each period, and what there was at its end where that was counted." testId="compare-library">
          <CompareTable caption="The library side by side" first="Number" spans={spans} rows={measureRows(library, spans)} testId="compare-library-table" />
        </Section>
      )}
    </div>
  );
}

function ShowAll({ all, total, noun, onChange }: { all: boolean; total: number; noun: string; onChange: (all: boolean) => void }) {
  if (total <= SHOWN) return null;
  return (
    <Button variant="ghost" size="sm" className="justify-self-start print:hidden" aria-expanded={all} onClick={() => onChange(!all)}>
      {all ? `Show ${SHOWN} ${noun}` : `Show all ${total} ${noun}`}
    </Button>
  );
}

function Top({ section, dimension, noun, spans, onOpen }: { section: CompareSection; dimension: string; noun: string; spans: readonly Span[]; onOpen: Open }) {
  const [all, setAll] = useState(false);
  if (section.status !== "ready") return <NotThere status={section.status} message={section.message} />;
  const rows = topRows(section, dimension);
  if (rows.length === 0) return <p className="text-sm text-muted-foreground">None in {within(spans[0].label)}.</p>;
  return (
    <>
      <CompareTable
        caption={`The most played ${noun} side by side`}
        first="Plays"
        spans={spans}
        testId={`compare-top-${dimension}`}
        rows={rows.map((r, i) => ({
          key: r.id,
          name: r.name.label,
          label: (
            <>
              <Named entity={dimension} name={r.name} className="block break-words" />
              {r.name.detail && (
                <span className="block text-left text-xs break-words text-muted-foreground" dir="auto">
                  {r.name.detail}
                </span>
              )}
            </>
          ),
          value: r.plays,
          others: r.others,
          folded: !all && i >= SHOWN,
          onOpen: r.name.id ? (column) => onOpen(behindOf(r.name.label, spans[column], { field: dimension, op: "eq", value: r.name.id! })) : undefined,
        }))}
      />
      <ShowAll all={all} total={rows.length} noun={noun} onChange={setAll} />
    </>
  );
}

function ArtistChanges({ data, known, now, then, picker }: { data: ArtistsSection; known: boolean; now: Span; then: Span; picker: ReactNode }) {
  const both = data.stayed === 0 ? "No artist was played in both." : `${formatCount(data.stayed)} ${data.stayed === 1 ? "artist was" : "artists were"} played in both.`;
  return (
    <div className="grid min-w-0 gap-3" data-testid="compare-changes">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h3 className="text-sm font-semibold">
          {now.label} and {within(then.label)}
        </h3>
        {picker}
      </div>
      {known ? (
        <>
          <p className="text-sm text-muted-foreground">
            {both}
            {data.new === null && " Your history begins in one of them, so which artists were new can’t be told."}
          </p>
          <div className="grid min-w-0 gap-x-8 gap-y-6 @xl:grid-cols-3">
            {data.new && <Names title="New" about={`Never played before ${within(now.label)}`} list={data.new} current span={now} />}
            {data.returning && <Names title="Back" about={`Played before, but not in ${within(then.label)}`} list={data.returning} current span={now} />}
            <Names title="Not played any more" about={`Played in ${within(then.label)}, not in ${within(now.label)}`} list={data.gone} current={false} span={then} />
          </div>
        </>
      ) : (
        <p className="text-sm text-muted-foreground">Nothing is known of {within(then.label)}, so which artists are new, back or gone can’t be told.</p>
      )}
    </div>
  );
}

/** Names with their plays; their songs of that period can become a playlist. `current`: the first period's plays count. */
function Names({ title, about, list, current, span }: { title: string; about: string; list: NameList; current: boolean; span: Span }) {
  const shown = list.items.slice(0, SHOWN);
  const ids = shown.flatMap((n) => (n.id ? [n.id] : []));
  return (
    <section className="grid min-w-0 content-start gap-2" aria-label={title}>
      <div className="grid gap-0.5">
        <h4 className="text-sm font-semibold">
          {title} <span className="font-normal text-muted-foreground tabular-nums">{formatCount(list.total)}</span>
        </h4>
        <p className="text-xs text-pretty text-muted-foreground">{about}</p>
      </div>
      {list.total === 0 ? (
        <p className="text-sm text-muted-foreground">None</p>
      ) : (
        <>
          <ul className="grid gap-1 text-sm">
            {shown.map((n) => (
              <li key={n.id ?? n.label} className="flex min-w-0 items-baseline justify-between gap-3">
                <Named entity="artist" name={n} className="min-w-0 truncate text-left" />
                <span className="shrink-0 text-xs text-muted-foreground tabular-nums">{plays(current ? n.plays : n.previous_plays)}</span>
              </li>
            ))}
          </ul>
          {list.total > shown.length && <p className="text-xs text-muted-foreground">and {formatCount(list.total - shown.length)} more</p>}
          {ids.length > 0 && (
            <div className="print:hidden">
              <PlaylistButton size="sm" variant="ghost" className="-ml-2.5" label="Playlist of their songs" name={`${title}: ${span.label}`} source={{ items: { dataset: "listening", period: daysOf(span), filters: { field: "artist", op: "in", value: ids } } }} />
            </div>
          )}
        </>
      )}
    </section>
  );
}

const part = (value: number | null) => (value === null ? null : value > 0 && value < 1 ? "under 1%" : `${Math.round(value)}%`);

interface ShiftsProps {
  title: string;
  section: CompareSection;
  entity: string;
  noun: string;
  spans: readonly Span[];
  against: number;
  picker: ReactNode;
  testId: string;
}

/** From how many plays on parts of them are compared. */
const ENOUGH_PLAYS = 20;

/** The part of the plays each genre or version had in two of the periods; the largest change first. */
function Shifts({ title, section, entity, noun, spans, against, picker, testId }: ShiftsProps) {
  const [all, setAll] = useState(false);
  const data = dataOf<ShiftsSection>(section)[against];
  const pair = [spans[0], spans[against + 1]];
  if (!data) {
    const said = against === 0 ? section : (section.more ?? [])[against - 1];
    return (
      <Section title={title} testId={testId} actions={picker}>
        <NotThere status={said?.status ?? "unavailable"} message={said?.message} />
      </Section>
    );
  }
  const { part_of: of } = data.shifts;
  // The server asks for 20 plays in each period, not for 20 of which this is known: a part of three plays says nothing.
  const items = Math.min(of.value, of.previous) < ENOUGH_PLAYS ? [] : data.shifts.items;
  return (
    <Section
      title={title}
      testId={testId}
      actions={picker}
      description={items.length > 0 ? `Parts of the plays with a known ${noun}: ${formatCount(of.value)} in ${within(pair[0].label)}, ${formatCount(of.previous)} in ${within(pair[1].label)}. The largest change is first. A play can count for more than one.` : undefined}
    >
      {items.length === 0 ? (
        <p className="text-sm text-muted-foreground">Too few plays to compare parts of them: each period needs 20 with a known {noun}.</p>
      ) : (
        <>
          <CompareTable
            caption={`${title} as parts of the plays, side by side`}
            first="Part of the plays"
            spans={pair}
            testId={`${testId}-table`}
            rows={items.map((s, i) => ({
              key: s.id ?? s.label,
              name: s.label,
              label: <Named entity={entity} name={s} className="break-words" />,
              value: part(s.value),
              others: [{ before: part(s.previous), amount: s.change === null ? null : signedAmount(s.change, "percent"), percent: null }],
              folded: !all && i >= SHOWN,
            }))}
          />
          <ShowAll all={all} total={items.length} noun={title.toLowerCase()} onChange={setAll} />
        </>
      )}
      {(data.switched?.length ?? 0) > 0 && (
        <div className="grid gap-2" data-testid="compare-switched">
          <h3 className="text-sm font-semibold">Another recording is played most now</h3>
          <ul className="grid gap-2 text-sm">
            {data.switched!.map((s) => (
              <li key={s.work.id ?? s.work.label} className="min-w-0 break-words">
                <Named entity="work" name={s.work} className="font-medium" />: <Named entity="track" name={{ id: s.now.track_id, label: s.now.title }} /> ({plays(s.now.plays)}), before that <Named entity="track" name={{ id: s.before.track_id, label: s.before.title }} /> ({plays(s.before.plays)})
              </li>
            ))}
          </ul>
        </div>
      )}
    </Section>
  );
}
