"use client";

/**
 * Sonara Insights (Phase 43), W1: listening (`/insights/listening`): how much over time, when (heatmaps and what stands
 * out), how songs ended, where and how they were heard, and the last sessions.
 */
import { ChartNoAxesColumn } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState } from "@/components/ui/states";
import { keepPeriod } from "@/lib/insights/period";
import type { Grain } from "@/lib/insights/types";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import type { PageAsk } from "@/lib/insights/w1/api";
import { grouped } from "@/lib/insights/w1/overview";
import { GRAIN_NAMES, stepOf, stepsFor } from "@/lib/insights/w1/steps";
import type { OverviewAnswer } from "@/lib/insights/w1/types";
import { askOf, useOverview } from "@/lib/insights/w1/use-page";
import { within } from "@/lib/insights/w1/words";
import type { Behind } from "../behind/behind-sheet";
import { NoHistory } from "../parts";
import { Figures } from "../overview/numbers";
import { comparedText } from "../overview/overview";
import { MeasureOverTime } from "../overview/over-time";
import { SessionList } from "../sessions/session-list";
import { sessionsText, useSessions } from "../sessions/sessions-page";
import { InsightsToolbar } from "../toolbar";
import { useInsightsView } from "../use-view";
import { Answered, type Asked, Section, SmallPrint, TEXT_LINK, useBehind, warningTexts } from "./common";
import { Heatmaps } from "./heatmaps";
import { HowHeard, OUTCOME_SPLIT, SplitChart } from "./how-heard";
import { Later } from "./later";
import { useAddress, useAddressChoice } from "./use-address";

const MEASURES = ["listened_ms", "plays", "completed", "partial", "skips", "completion_rate", "skip_rate", "unique_tracks", "unique_artists"] as const;
const NAMES: Record<(typeof MEASURES)[number], string> = {
  listened_ms: "Listening time",
  plays: "Plays",
  completed: "Completed plays",
  partial: "Partly heard",
  skips: "Skips",
  completion_rate: "Completion rate",
  skip_rate: "Skip rate",
  unique_tracks: "Different tracks",
  unique_artists: "Different artists",
};

export function ListeningPage() {
  const status = useInsightsStatus().data;
  const view = useInsightsView("listening", { compares: true });
  const ask = askOf(view);
  const overview = useOverview(ask);
  const behind = useBehind();
  if (status && status.history.first_day === null) return <NoHistory status={status} />;
  return (
    <div className="@container grid min-w-0 grid-cols-1 gap-8" data-testid="insights-listening">
      <div className="grid min-w-0 gap-4">
        <InsightsToolbar view={view} labels={overview.data?.labels} />
        <div className="grid min-w-0 gap-0.5">
          <h2 className="text-lg font-semibold tracking-tight text-balance" data-testid="insights-period-name">
            {overview.data ? `Listening, ${within(overview.data.period.label)}` : "Listening"}
          </h2>
          <p className="text-xs text-pretty text-muted-foreground">{overview.data ? comparedText(overview.data.period, overview.data.comparison) : " "}</p>
        </div>
      </div>
      <Answered answer={overview} title="your listening" placeholder={<Skeleton className="h-96 rounded-2xl" />}>
        {(data) => <Page data={data} ask={ask} onAsk={behind.ask} onOpen={behind.open} showAll={() => view.setPeriod({ preset: "lifetime" })} clearFilter={view.filter ? () => view.setFilter(null) : null} />}
      </Answered>
      {behind.sheets}
    </div>
  );
}

function Page({ data, ask, onAsk, onOpen, showAll, clearFilter }: { data: OverviewAnswer; ask: PageAsk | null; onAsk: (asked: Asked) => void; onOpen: (behind: Behind) => void; showAll: () => void; clearFilter: (() => void) | null }) {
  const { params, change } = useAddress();
  const [metric, setMetric] = useAddressChoice("over", MEASURES, "listened_ms");
  const how = grouped(data.figures).groups.find((g) => g.key === "how");
  const starts = data.figures.find((f) => f.key === "starts")?.value;
  if (!starts)
    return (
      <EmptyState
        icon={ChartNoAxesColumn}
        title="No listening in this period"
        description={clearFilter ? "Nothing you played in these days matches the filter." : "Choose a longer period to see older listening."}
        action={
          <div className="flex flex-wrap justify-center gap-2">
            {clearFilter && (
              <Button variant="outline" onClick={clearFilter}>
                Remove the filter
              </Button>
            )}
            <Button variant="outline" onClick={showAll}>
              Show all time
            </Button>
          </div>
        }
      />
    );
  const steps = stepsFor(data.period.days);
  const step = stepOf(params.get("steps"), data.period.days, data.steps);
  if (!steps.includes(step)) steps.push(step);
  return (
    <div className="grid min-w-0 grid-cols-1 gap-10">
      <Section
        title="Over time"
        testId="insights-over"
        actions={
          <>
            <SelectField aria-label="What the chart shows" className="h-9 w-44" value={metric} onValueChange={setMetric} options={MEASURES.map((m) => ({ value: m, label: NAMES[m] }))} />
            {steps.length > 1 && <SelectField aria-label="Steps" className="h-9 w-32" value={step} onValueChange={(next: Grain) => change({ steps: next === data.steps ? null : next })} options={steps.map((s) => ({ value: s, label: GRAIN_NAMES[s] }))} />}
          </>
        }
      >
        <MeasureOverTime ask={ask} step={step} metric={metric} label={NAMES[metric]} onOpen={onOpen} height={280} testId="insights-listening-time" />
      </Section>

      <Heatmaps ask={ask} span={data.period} said={data.warnings.map((w) => w.code)} onOpen={onOpen} />

      {ask && (
        <>
          <Section title="Completed, partly heard and skipped" description="A skip says nothing about whether you like a song, only that it ended early." testId="insights-ended">
            <div className="grid min-w-0 items-start gap-x-10 gap-y-6 @2xl:grid-cols-2">
              <SplitChart ask={ask} split={OUTCOME_SPLIT} metric="starts" figures={data.figures} onOpen={onOpen} />
              {how && <Figures group={{ ...how, title: "In numbers" }} days={data.period.days} onAsk={onAsk} />}
            </div>
          </Section>
          <Later height={900}>
            <HowHeard ask={ask} onOpen={onOpen} />
          </Later>
          <Later height={360}>
            <LastSessions ask={ask} />
          </Later>
        </>
      )}
      <SmallPrint notes={warningTexts(data.warnings)} />
    </div>
  );
}

/** The three longest sessions of the period; the others are a page of their own. */
function LastSessions({ ask }: { ask: PageAsk }) {
  const zone = useInsightsStatus().data?.timezone ?? "UTC";
  const search = keepPeriod(useSearchParams());
  // A filter about songs doesn't fit whole sessions.
  const answer = useSessions({ period: ask.period }, "longest");
  return (
    <Section
      title="Longest sessions"
      description={answer.data?.totals?.sessions ? sessionsText(answer.data.totals) : "Plays with short breaks between them."}
      testId="insights-sessions"
      actions={
        <Link href={`/insights/listening/sessions${search}`} className={`text-sm ${TEXT_LINK}`}>
          All sessions
        </Link>
      }
    >
      <Answered answer={answer} title="your sessions" rows={3}>
        {(data) =>
          data.items.length === 0 ? (
            <p className="rounded-2xl border bg-card px-4 py-6 text-center text-sm text-muted-foreground">No sessions in this period.</p>
          ) : (
            <SessionList sessions={data.items.slice(0, 3)} zone={zone} search={search} label="Longest sessions" />
          )
        }
      </Answered>
      {ask.filters && <p className="text-xs text-muted-foreground">Sessions are shown whole, without this page’s filter.</p>}
    </Section>
  );
}
