"use client";

/**
 * Sonara Insights (Phase 43): the overview, the foundation's first version: listening time, plays and active days of a
 * period as numbers and as a table, from the dataset `history_days`. W1 builds the full one and turns `OVERVIEW` on in
 * `lib/insights/built/w1.ts`; until then the Statistics page has the charts and lists, and this page links to it.
 */
import Link from "next/link";
import { StatSection } from "@/components/stats/stat-parts";
import { Table, TableBody, TableCaption, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { grainFor, statsHref } from "@/lib/insights/period";
import type { Grain, InsightsResult, ResultValue } from "@/lib/insights/types";
import { useInsightsQuery, useInsightsStatus } from "@/lib/insights/use-insights";
import { formatCount, formatListening } from "@/lib/stats/stats";
import { ExplainButton } from "./methodology";
import { AnswerBody, AnswerNotes, Change, NoHistory } from "./parts";
import { InsightsToolbar } from "./toolbar";
import { useInsightsView } from "./use-view";

const NUMBERS = ["listened_ms", "plays", "active_days", "average_per_active_day"] as const;
type Shown = (typeof NUMBERS)[number];

const days = (n: number) => `${formatCount(n)} ${n === 1 ? "day" : "days"}`;
const WRITE: Record<Shown, (value: number) => string> = {
  listened_ms: formatListening,
  plays: formatCount,
  active_days: days,
  average_per_active_day: formatListening,
};
/** Said for what isn't known; 0 is a number like the others. */
const UNKNOWN = "Not known";

function write(key: Shown, value: ResultValue): string {
  return typeof value.value === "number" ? WRITE[key](value.value) : UNKNOWN;
}

const STEPS: Record<Grain, string> = { day: "By day", week: "By week", month: "By month", quarter: "By quarter", year: "By year" };

export function InsightsOverview() {
  const status = useInsightsStatus().data;
  const view = useInsightsView("history_days");
  const totals = useInsightsQuery(view.ask && { ...view.ask, metrics: NUMBERS });
  // How the table is split follows from how many days there are, which only the answer knows.
  const span = totals.result && !totals.refreshing ? totals.result.period.days : null;
  if (status && status.history.first_day === null) return <NoHistory status={status} />;
  return (
    <div className="grid min-w-0 gap-6" data-testid="insights-overview">
      <InsightsToolbar view={view} labels={totals.result?.labels} />
      <AnswerBody answer={totals} title="your numbers">
        {(result) => <Totals result={result} />}
      </AnswerBody>
      {span !== null && view.ask && <Steps view={view} grain={grainFor(span)} />}
      <p className="text-sm text-muted-foreground">
        Charts, your most played music and your streaks are on the{" "}
        <Link href={statsHref(view.period)} className="rounded-sm font-medium text-foreground underline underline-offset-4 outline-none focus-visible:ring-2 focus-visible:ring-ring">
          Statistics page
        </Link>
        .
      </p>
    </div>
  );
}

function Totals({ result }: { result: InsightsResult<Shown> }) {
  const then = result.comparison;
  return (
    <>
      <dl className="grid grid-cols-2 gap-3 xl:grid-cols-4">
        {NUMBERS.map((key) => {
          const column = result.columns.find((c) => c.key === key);
          const value = result.totals[key];
          return (
            <div key={key} className="grid min-w-0 content-start gap-1 rounded-2xl border bg-card p-4" data-testid={`insights-total-${key}`}>
              <dt className="flex items-center justify-between gap-1 text-xs font-medium text-muted-foreground">
                {column?.label}
                <ExplainButton term={column?.definition} label={column?.label ?? key} />
              </dt>
              <dd className="grid gap-1">
                <span className="text-xl leading-tight font-semibold tracking-tight break-words tabular-nums md:text-2xl">{write(key, value)}</span>
                <span className="text-xs text-pretty text-muted-foreground">
                  <Change value={value} write={WRITE[key]} />
                </span>
              </dd>
            </div>
          );
        })}
      </dl>
      {then && (
        <p className="text-xs text-muted-foreground" data-testid="insights-compared">
          {result.period.label} compared with {then.period.label}
          {then.same_part ? `: the first ${days(then.period.days)} of each, because this period isn’t over.` : "."}
        </p>
      )}
      <AnswerNotes result={result} />
    </>
  );
}

function Steps({ view, grain }: { view: ReturnType<typeof useInsightsView>; grain: Grain }) {
  const metrics = ["listened_ms", "plays", "active_days"] as const;
  const { ask } = view;
  const answer = useInsightsQuery(ask && { dataset: ask.dataset, period: ask.period, filters: ask.filters, metrics, dimensions: [grain], sort: [{ by: grain, direction: "desc" }] });
  const shown = grain === "day" ? (["listened_ms", "plays"] as const) : metrics;
  return (
    <StatSection title={STEPS[grain]} testId="insights-steps">
      <AnswerBody answer={answer} title="the table">
        {(result) => (
          <div className="rounded-2xl border bg-card">
            <Table>
              <TableCaption className="sr-only">
                {STEPS[grain]}: {result.period.label}
              </TableCaption>
              <TableHeader>
                <TableRow>
                  <TableHead scope="col">{result.columns[0].label}</TableHead>
                  {shown.map((key) => (
                    <TableHead key={key} scope="col" className="text-right">
                      {result.columns.find((c) => c.key === key)?.label}
                    </TableHead>
                  ))}
                </TableRow>
              </TableHeader>
              <TableBody>
                {result.rows.map((row) => (
                  <TableRow key={row.keys[grain].id}>
                    <TableHead scope="row" className="font-normal">
                      {row.keys[grain].label}
                    </TableHead>
                    {shown.map((key) => (
                      <TableCell key={key} className="text-right tabular-nums">
                        {write(key, row.values[key])}
                      </TableCell>
                    ))}
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        )}
      </AnswerBody>
    </StatSection>
  );
}
