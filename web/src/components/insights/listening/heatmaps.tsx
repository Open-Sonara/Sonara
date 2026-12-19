"use client";

/**
 * Sonara Insights (Phase 43), W1: when somebody listens (58.7): hours and weekdays, the calendar, months and years. A cell
 * opens what was played then, to play or to make a playlist of. The habits beside it are sentences, and only where the
 * numbers carry them.
 */
import { SelectField } from "@/components/ui/fields";
import type { ChartSelection } from "@/lib/insights/chart";
import { insightsPageBuilt } from "@/lib/insights/nav";
import type { FilterNode, Span } from "@/lib/insights/types";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import { listeningApi, listeningKeys, type PageAsk } from "@/lib/insights/w1/api";
import { type Habit, habitsOf } from "@/lib/insights/w1/habits";
import { HEAT_KINDS, heatChart, type HeatKind } from "@/lib/insights/w1/heat";
import { yearIn, yearsOf } from "@/lib/insights/w1/steps";
import type { HeatmapAnswer } from "@/lib/insights/w1/types";
import { usePage } from "@/lib/insights/w1/use-page";
import { plays, valueText } from "@/lib/insights/w1/words";
import { formatHourRange } from "@/lib/stats/stats";
import type { Behind } from "../behind/behind-sheet";
import { BarChart, CalendarHeatmap, Heatmap } from "../charts";
import { historyHref, NUMBER, Section, SmallPrint, warningTexts } from "./common";
import { useAddressChoice } from "./use-address";

const KIND_NAMES: Record<HeatKind, string> = { hour_weekday: "Hours and weekdays", calendar: "Calendar", years: "Months and years", hour: "Hours of the day", weekday: "Weekdays", day_of_month: "Days of the month", month: "Months of the year" };
const MEASURES = ["listened_ms", "plays", "starts", "completed", "skips", "completion_rate", "skip_rate", "unique_tracks", "unique_artists"] as const;
const MEASURE_NAMES: Record<(typeof MEASURES)[number], string> = {
  listened_ms: "Listening time",
  plays: "Plays",
  starts: "Starts",
  completed: "Completed plays",
  skips: "Skips",
  completion_rate: "Completion rate",
  skip_rate: "Skip rate",
  unique_tracks: "Different tracks",
  unique_artists: "Different artists",
};

/** The page's question to a heatmap: nothing is compared here. */
const only = (ask: PageAsk | null): PageAsk | null => ask && { period: ask.period, filters: ask.filters };

export function useHeatmap(kind: string, metric: string, ask: PageAsk | null) {
  const asked = only(ask);
  return usePage(listeningKeys.heatmap(kind, metric, asked), asked && ((signal) => listeningApi.heatmap(kind, metric, asked, signal)));
}

/** "Friday, 9 PM – 10 PM": hours as the axis writes them. */
const busiestName = (answer: HeatmapAnswer, row: HeatmapAnswer["busiest"][number]) =>
  answer.answer.columns
    .filter((c) => c.kind === "dimension")
    .map((c) => (c.key === "hour" && row.keys.hour?.id ? formatHourRange(Number(row.keys.hour.id), "en-US") : row.keys[c.key]?.label))
    .filter(Boolean)
    .join(", ");

/** `span`: the days the page is about. `said`: the codes of the notes the page says itself. */
export function Heatmaps({ ask: page, span, said = [], onOpen }: { ask: PageAsk | null; span: Pick<Span, "from" | "to" | "days">; said?: readonly string[]; onOpen: (behind: Behind) => void }) {
  const status = useInsightsStatus().data;
  const [kind, setKind] = useAddressChoice("heatmap", HEAT_KINDS, "hour_weekday");
  const [metric, setMetric] = useAddressChoice("measure", MEASURES, "listened_ms");
  const years = yearsOf(span);
  const [chosenYear, setYear] = useAddressChoice("year", years, years[0] ?? "");
  // A calendar of many years is shown a year at a time.
  const ask = page && kind === "calendar" && years.length > 0 ? { ...page, period: yearIn(span, chosenYear) } : page;
  const answer = useHeatmap(kind, metric, ask);
  const { data } = answer;
  const weekStarts = status?.week_starts === "sunday" ? "sunday" : "monday";
  const chart = data ? heatChart(data, weekStarts) : null;
  const question = { dataset: "listening", metrics: [metric], period: ask?.period, filters: ask?.filters };
  const open = (title: string, drill: FilterNode | null) =>
    onOpen({ title, question, drill, from: MEASURE_NAMES[metric], plays: insightsPageBuilt("history") ? historyHref(question, drill) : undefined });
  // While another heatmap loads the old one stays, under its own name.
  const shown = (data?.kind as HeatKind | undefined) ?? kind;
  const name = data ? (data.metrics.find((m) => m.id === data.metric)?.label ?? MEASURE_NAMES[metric]) : MEASURE_NAMES[metric];
  const props = {
    data: chart?.data ?? null,
    title: `${name}: ${KIND_NAMES[shown].toLowerCase()}`,
    height: 270,
    state: answer.error && !data ? ({ kind: "error", error: answer.error, onRetry: answer.retry } as const) : !data || answer.refreshing ? ({ kind: "loading" } as const) : data.warnings.some((w) => w.code === "too_little_data") && ["completion_rate", "skip_rate"].includes(data.metric) ? ({ kind: "not_enough", why: data.warnings.find((w) => w.code === "too_little_data")!.message } as const) : undefined,
    onSelect: (s: ChartSelection) => open(s.label, s.drill as FilterNode | null),
    testId: "insights-heatmap",
  };
  const first = status?.history.first_day;
  const unit = data?.answer.columns.find((c) => c.key === data.metric)?.unit ?? null;
  return (
    <Section
      title="When you listen"
      description="Choose a cell to see what you played then, to play it or to make a playlist of it."
      testId="insights-when"
      actions={
        <>
          <SelectField aria-label="Heatmap" className="h-9 w-48" value={kind} onValueChange={setKind} options={HEAT_KINDS.map((k) => ({ value: k, label: KIND_NAMES[k] }))} />
          {kind === "calendar" && years.length > 0 && <SelectField aria-label="Year of the calendar" className="h-9 w-24" value={chosenYear} onValueChange={setYear} options={years.map((y) => ({ value: y, label: y }))} />}
          <SelectField aria-label="Measure" className="h-9 w-44" value={metric} onValueChange={setMetric} options={MEASURES.map((m) => ({ value: m, label: MEASURE_NAMES[m] }))} />
        </>
      }
    >
      {chart?.type === "calendar" && data ? (
        <CalendarHeatmap {...props} weekStarts={weekStarts} from={first && first > data.period.from ? first : data.period.from} to={data.period.to} />
      ) : chart && chart.type === "column" ? (
        <BarChart {...props} orientation="vertical" />
      ) : (
        <Heatmap {...props} weekStarts={weekStarts} />
      )}
      {data && chart && data.busiest.length > 0 && !answer.refreshing && (
        <div className="grid gap-1 text-sm">
          <p className="text-xs text-muted-foreground" id="insights-busiest">
            The most {name.toLowerCase()}
          </p>
          <ol aria-labelledby="insights-busiest" className="flex flex-wrap gap-x-5 gap-y-1">
            {data.busiest.map((row) => {
              const text = busiestName(data, row);
              return (
                <li key={text}>
                  <button type="button" className={`${NUMBER} min-h-6 text-left`} onClick={() => open(text, row.drill)}>
                    {text}
                  </button>
                  <span className="text-muted-foreground tabular-nums"> {valueText(row.values[data.metric]?.value, unit, data.metric, name)}</span>
                </li>
              );
            })}
          </ol>
        </div>
      )}
      {data && chart && <SmallPrint notes={[...(chart.without ? [`${plays(chart.without)} without a time of day ${chart.without === 1 ? "isn’t" : "aren’t"} drawn: only the day is known.`] : []), ...(chart.uneven ? [chart.uneven] : []), ...warningTexts(data.warnings, said)]} />}
      <Habits ask={page} onOpen={(habit) => onOpen({ title: habit.name, question: { ...question, metrics: ["listened_ms"], period: page?.period }, drill: habitFilter(habit), from: MEASURE_NAMES.listened_ms, plays: insightsPageBuilt("history") ? historyHref({ ...question, period: page?.period }, habitFilter(habit)) : undefined })} />
    </Section>
  );
}

function habitFilter(habit: Habit): FilterNode {
  return habit.hours ? { field: "hour", op: "in", value: habit.hours } : { field: "weekday", op: "in", value: habit.weekdays ?? [] };
}

/** What stands out, in sentences; a sentence opens the plays it is about. */
export function Habits({ ask, onOpen }: { ask: PageAsk | null; onOpen: (habit: Habit) => void }) {
  const hours = useHeatmap("hour", "listened_ms", ask);
  const weekdays = useHeatmap("weekday", "listened_ms", ask);
  if (!hours.data || !weekdays.data) return null; // an extra: no error of its own, the chart above says what is wrong
  const { sentences, why } = habitsOf(hours.data, weekdays.data);
  return (
    <div className="grid gap-1.5" data-testid="insights-habits">
      <h3 className="text-sm font-semibold">What stands out</h3>
      {sentences.length === 0 ? (
        <p className="text-sm text-muted-foreground">{why}</p>
      ) : (
        <ul className="grid gap-1 text-sm">
          {sentences.map((s) => (
            <li key={s.key}>
              <button type="button" className={`${NUMBER} min-h-6 text-left text-pretty`} onClick={() => onOpen(s)}>
                {s.text}
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
