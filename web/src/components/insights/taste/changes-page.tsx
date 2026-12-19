"use client";

/**
 * Sonara Insights (Phase 43, 58.9, 58.17): `/insights/taste/changes`: what somebody plays more and less than in the days before,
 * each said to be lasting or perhaps temporary with the months that was judged by, artists they came back to, and how it
 * went over time (`?chart=`). Played less is "less", never "disliked".
 */
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, Plus, RotateCcw } from "lucide-react";
import { type ReactNode, useState } from "react";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { retryInsights } from "@/lib/insights/api";
import { COMPARE_LABELS } from "@/lib/insights/period";
import type { CompareTo } from "@/lib/insights/types";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import { playedKeys, tasteApi } from "@/lib/insights/w2/api";
import { drawable, linesData } from "@/lib/insights/w2/graphs";
import { oneHref, timeMachineHref } from "@/lib/insights/w2/links";
import { HOLDS, monthsText, musicShifts, namedCoverage, shiftCounts } from "@/lib/insights/w2/taste";
import type { Holds, JudgedMonth, Line, Shift, TasteEvolution } from "@/lib/insights/w2/types";
import { daysText, plural } from "@/lib/insights/w2/words";
import { monthLabel } from "@/lib/timemachine/lists";
import { LineChart } from "../charts";
import { ExplainButton } from "../methodology";
import { useInsightsView, type ViewDefaults } from "../use-view";
import { BehindNumbers, Lead, Notes, Opens, PageBody, Pair, Part, Quiet, TextLink, useBehind } from "../w2/parts";
import { SoundtrackMenu } from "../w2/soundtrack-menu";
import { useAddress } from "../w2/use-address";
import { TasteFrame } from "./frame";

/** Without an answer to "than when?" there is no change, so it always compares. */
const DEFAULTS: ViewDefaults = { period: { preset: "last_90" }, compare: "previous" };
const FIRST = 8;

export function TasteChangesPage() {
  const view = useInsightsView("listening", DEFAULTS);
  const { period } = view;
  const compare: CompareTo = view.compare ?? "previous";
  const ever = "preset" in period && period.preset === "lifetime";
  const ask = { period, compare: ever ? null : compare };
  const query = useQuery({ queryKey: playedKeys.tastePart("changes", ask), queryFn: () => tasteApi.evolution(ask), staleTime: 60_000, retry: retryInsights, placeholderData: keepPreviousData });
  return (
    <TasteFrame
      current="changes"
      description="What you play more and less than before. It says what was played, not why."
      view={view}
      compare={false}
      actions={query.data?.time_machine ? <SoundtrackMenu period={period} /> : null}
      controls={
        <SelectField
          aria-label="Compare with"
          className="h-9 sm:w-48"
          value={compare}
          disabled={ever}
          onValueChange={(next) => view.setCompare(next)}
          options={(["previous", "year_before"] as const).map((c) => ({ value: c, label: COMPARE_LABELS[c] }))}
        />
      }
    >
      <PageBody query={query} title="what changed">
        {(data) => (
          <BehindNumbers period={period}>
            <Body data={data} />
          </BehindNumbers>
        )}
      </PageBody>
    </TasteFrame>
  );
}

function leadOf(data: TasteEvolution): string {
  if (!data.comparison) return "There is nothing before all time to compare with. Choose other days to see what changed; below is how it went over the years.";
  if (data.comparison.enough_data === false) return "There are too few plays in one of the two times to say what changed.";
  const { lasting, recent } = shiftCounts(data);
  if (lasting + recent === 0) return `Nothing changed clearly compared with ${data.comparison.period.label}.`;
  const parts = [lasting > 0 && plural(lasting, "lasting change"), recent > 0 && `${lasting > 0 ? recent : plural(recent, "change")} that may be temporary`].filter(Boolean);
  return `${parts.join(" and ")}, compared with ${data.comparison.period.label}.`;
}

function Body({ data }: { data: TasteEvolution }) {
  const { emerging, declining } = data.artists;
  const music = musicShifts(data);
  const sound = data.sound.filter((s) => s.sentence);
  const compared = data.comparison !== null && data.comparison.enough_data !== false;
  const needs = data.lasting_needs;
  return (
    <>
      <Lead testId="changes-lead">{leadOf(data)}</Lead>
      {compared && (
        <>
          {(emerging.length > 0 || declining.length > 0) && (
            <Pair>
              <Part title="Artists you play more" testId="changes-more">
                <Shifts items={emerging} label="Artists you play more" artists empty="No artist takes up clearly more of your plays." />
              </Part>
              <Part title="Artists you play less" testId="changes-less" description={declining.length > 0 ? "Less often than before. It doesn’t say that you like them less." : undefined}>
                <Shifts items={declining} label="Artists you play less" artists empty="No artist takes up clearly less of your plays." />
              </Part>
            </Pair>
          )}
          {(music.length > 0 || sound.length > 0 || data.discovery?.sentence || data.new_subgenres.length > 0) && (
            <Part title="Kinds of music" testId="changes-music" description="Genres, styles, decades, languages, versions and sound whose part of your plays changed.">
              <MusicShifts data={data} />
            </Part>
          )}
          <p className="flex flex-wrap items-center gap-x-1 text-sm text-muted-foreground">
            <span>
              A change is called lasting when {needs.days} days or more are compared and it shows in {needs.months} of the last {needs.of} months with {needs.plays} plays each.
            </span>
            <ExplainButton term="lasting_change" label="Lasting change" />
          </p>
        </>
      )}
      {data.rediscovered.length > 0 && <Rediscovered data={data} />}
      <OverTime data={data} />
      {data.eras.length > 0 && <Eras data={data} />}
      <Notes warnings={data.warnings} coverage={namedCoverage(data.coverage)}>
        {data.note}
      </Notes>
    </>
  );
}

/** One change: the sentence, whether it holds, and the months that was judged by. */
function ShiftRow({ direction, sentence, about, holds, because, months, unit, value, onOpen, isNew = false }: { direction: "up" | "down" | null; sentence: ReactNode; about?: ReactNode; holds: Holds | null; because: string | null; months: readonly JudgedMonth[]; unit: string; value?: string; onOpen?: (() => void) | null; isNew?: boolean }) {
  const Icon = isNew ? Plus : direction === "down" ? ArrowDown : ArrowUp;
  return (
    <li className="flex min-w-0 items-start gap-3 border-b py-3 last:border-b-0">
      <Icon className="mt-1 size-4 shrink-0 text-muted-foreground" aria-hidden />
      <div className="grid min-w-0 flex-1 gap-1">
        {about && <span className="text-xs text-muted-foreground">{about}</span>}
        <p className="text-sm font-medium text-pretty break-words">{sentence}</p>
        {holds && (
          <p className="text-xs text-pretty text-muted-foreground">
            <span className="font-medium text-foreground">{HOLDS[holds]}.</span> {because}
            {months.length > 0 && <span className="block tabular-nums">{monthsText(months, unit)}</span>}
          </p>
        )}
      </div>
      {value && (
        <span className="shrink-0 text-right text-sm text-muted-foreground tabular-nums">
          <Opens label={`${value}: show what was played`} onOpen={onOpen ?? null}>
            {value}
          </Opens>
        </span>
      )}
    </li>
  );
}

function List({ label, children }: { label: string; children: ReactNode }) {
  return (
    <ul className="min-w-0 rounded-2xl border bg-card px-4" aria-label={label}>
      {children}
    </ul>
  );
}

/** A name inside its sentence leads to its page. */
function withLink(shift: Pick<Shift, "id" | "name" | "sentence">, href: string | null): ReactNode {
  const at = shift.name && href ? shift.sentence.indexOf(shift.name) : -1;
  if (at < 0) return <span dir="auto">{shift.sentence}</span>;
  return (
    <>
      {shift.sentence.slice(0, at)}
      <TextLink href={href!}>
        <bdi>{shift.name}</bdi>
      </TextLink>
      {shift.sentence.slice(at + shift.name!.length)}
    </>
  );
}

function Shifts({ items, label, empty, artists = false }: { items: readonly Shift[]; label: string; empty: string; artists?: boolean }) {
  const behind = useBehind();
  const [all, setAll] = useState(false);
  if (items.length === 0) return <Quiet>{empty}</Quiet>;
  return (
    <>
      <List label={label}>
        {items.slice(0, all ? undefined : FIRST).map((s) => (
          <ShiftRow
            key={s.id}
            direction={s.direction}
            isNew={s.then === 0}
            sentence={withLink(s, artists ? oneHref("artist", s.id, behind.period) : null)}
            holds={s.holds}
            because={s.holds_because}
            months={s.months}
            unit="percent"
            value={plural(s.plays, "play")}
            onOpen={s.plays > 0 ? () => behind.drill(s.name ?? label, s.drill, label) : null}
          />
        ))}
      </List>
      {!all && items.length > FIRST && (
        <Button variant="outline" size="sm" className="w-fit" onClick={() => setAll(true)}>
          Show all {items.length}
        </Button>
      )}
    </>
  );
}

function MusicShifts({ data }: { data: TasteEvolution }) {
  const behind = useBehind();
  const d = data.discovery;
  return (
    <List label="Kinds of music that changed">
      {musicShifts(data).map((s) => (
        <ShiftRow key={`${s.kind}-${s.id}`} direction={s.direction} isNew={s.then === 0} about={s.kind} sentence={s.sentence} holds={s.holds} because={s.holds_because} months={s.months} unit="percent" value={plural(s.plays, "play")} onOpen={s.plays > 0 ? () => behind.drill(s.name ?? s.kind, s.drill, "What changed") : null} />
      ))}
      {data.new_subgenres.map((s) => (
        <ShiftRow key={`new-${s.id}`} direction="up" isNew about="Style" sentence={s.sentence} holds={null} because={null} months={[]} unit="percent" value={plural(s.plays, "play")} onOpen={() => behind.drill(s.name ?? "Style", s.drill, "What changed")} />
      ))}
      {data.sound
        .filter((s) => s.sentence)
        .map((s) => (
          <ShiftRow key={s.id} direction={s.direction} about={`${s.name}, estimated`} sentence={s.sentence} holds={s.holds} because={s.holds_because} months={s.months} unit={s.unit} />
        ))}
      {d?.sentence && <ShiftRow direction={d.direction} about="New to you" sentence={d.sentence} holds={d.holds} because={d.holds_because} months={d.months} unit="percent" value="New songs" onOpen={() => behind.drill("New to you", d.drill, "What changed")} />}
    </List>
  );
}

function Rediscovered({ data }: { data: TasteEvolution }) {
  const behind = useBehind();
  return (
    <Part title="Artists you came back to" actions={<ExplainButton term="rediscovered_interest" label="Artists you came back to" />} testId="changes-back">
      <List label="Artists you came back to">
        {data.rediscovered.map((r) => (
          <li key={r.id} className="flex min-w-0 items-start gap-3 border-b py-3 last:border-b-0">
            <RotateCcw className="mt-1 size-4 shrink-0 text-muted-foreground" aria-hidden />
            <div className="grid min-w-0 flex-1 gap-0.5">
              <p className="text-sm font-medium text-pretty break-words">{withLink(r, oneHref("artist", r.id, behind.period))}</p>
              <p className="text-xs text-muted-foreground">
                Back on {daysText(r.back_on, null)}. Before that: {plural(r.plays_before, "play")}, the last in {monthLabel(r.last_month)}.
              </p>
            </div>
            <span className="shrink-0 text-right text-sm text-muted-foreground tabular-nums">
              <Opens label={`${plural(r.plays, "play")} of ${r.name ?? "this artist"}: show what was played`} onOpen={() => behind.drill(r.name ?? "Artist", r.drill, "Artists you came back to")}>
                {plural(r.plays, "play")}
              </Opens>
            </span>
          </li>
        ))}
      </List>
    </Part>
  );
}

// --- over time -----------------------------------------------------------------------------------------------------------------

interface Graph {
  key: string;
  label: string;
  title: string;
  unit: string;
  valueLabel: string;
  lines: Line[];
}

function graphsOf(data: TasteEvolution): Graph[] {
  const { over_time: o } = data;
  const units = new Map(data.sound.map((s) => [s.id, s.unit]));
  return [
    ...o.dimensions.map((d) => ({ key: d.id, label: d.name, title: `${d.name} over time`, unit: "percent", valueLabel: "Share of your plays", lines: d.series })),
    ...o.sound.map((l) => ({ key: l.id, label: l.name, title: `${l.name} over time, on average`, unit: units.get(l.id) ?? "ratio", valueLabel: `${l.name}, estimated`, lines: [l] })),
    { key: "new", label: "New to you", title: "Songs that were new to you", unit: "percent", valueLabel: "Share of the songs you played", lines: [{ id: "new", name: "New to you", values: o.new_share }] },
  ].filter((g) => drawable(g.lines));
}

function OverTime({ data }: { data: TasteEvolution }) {
  const address = useAddress();
  const week = useInsightsStatus().data?.week_starts;
  const graphs = graphsOf(data);
  if (graphs.length === 0) return <Quiet testId="changes-no-graph">It takes two {data.over_time.grain}s with 20 plays each to draw how it went over time.</Quiet>;
  const graph = graphs.find((g) => g.key === address.get("chart")) ?? graphs[0];
  return (
    <LineChart
      data={linesData({ grain: data.over_time.grain, steps: data.over_time.steps, lines: graph.lines, unit: graph.unit, valueLabel: graph.valueLabel, seriesLabel: graph.label })}
      title={graph.title}
      description={`Per ${data.over_time.grain}. A gap is a ${data.over_time.grain} with fewer than 20 plays.`}
      height={280}
      weekStarts={week}
      testId="changes-over-time"
      actions={graphs.length > 1 ? <SelectField aria-label="What the chart shows" className="w-40" value={graph.key} onValueChange={(next) => address.set({ chart: next === graphs[0].key ? null : next })} options={graphs.map((g) => ({ value: g.key, label: g.label }))} /> : null}
    />
  );
}

function Eras({ data }: { data: TasteEvolution }) {
  const href = timeMachineHref("eras", "/time-machine/eras");
  return (
    <Part title="Your eras in these years" description="Times you named in Time Machine." actions={href && data.time_machine ? <TextLink href={href} className="text-sm">All eras</TextLink> : null} testId="changes-eras">
      <ul className="grid gap-x-8 gap-y-2 text-sm sm:grid-cols-2">
        {data.eras.map((e) => {
          const link = timeMachineHref("eras", `/time-machine/eras/${e.id}`);
          return (
            <li key={e.id} className="grid min-w-0">
              {link && data.time_machine ? (
                <TextLink href={link} className="w-fit max-w-full break-words">
                  <bdi>{e.title}</bdi>
                </TextLink>
              ) : (
                <bdi className="font-medium break-words">{e.title}</bdi>
              )}
              <span className="text-muted-foreground">{daysText(e.from, e.to)}</span>
            </li>
          );
        })}
      </ul>
    </Part>
  );
}
