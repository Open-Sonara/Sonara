"use client";

/**
 * Sonara Insights (Phase 43), W1: two to four periods side by side (58.20, `/insights/compare`): a sentence, the numbers with
 * their change as an amount and as a percentage, and then what was bigger, new or gone. The periods are in the address. It
 * prints as a document of its own.
 */
import { ChartNoAxesColumn, Printer } from "lucide-react";
import type { ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState } from "@/components/ui/states";
import { insightsApi } from "@/lib/insights/api";
import { insightsKeys } from "@/lib/insights/keys";
import { grainFor, periodParts, periodText } from "@/lib/insights/period";
import type { CompareRequest, InsightsComparison, InsightsResult, Period } from "@/lib/insights/types";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import { dataOf, leadOf, NUMBER_SECTIONS, nothingIn, numberRows, type Other, OTHER_SECTIONS, otherName, othersOf, othersText, partlyKnown, presetsFor, requestOf, spansOf, unequal } from "@/lib/insights/w1/compare";
import { usePage } from "@/lib/insights/w1/use-page";
import { days, within } from "@/lib/insights/w1/words";
import { formatCount } from "@/lib/stats/stats";
import { formatDateTime } from "@/lib/utils/format";
import type { Behind } from "../behind/behind-sheet";
import { ExportButton } from "../export-dialog";
import { Answered, BackLink, SmallPrint, useBehind, warningTexts } from "../listening/common";
import { useAddress } from "../listening/use-address";
import { MeasureOverTime } from "../overview/over-time";
import { NoHistory } from "../parts";
import "../print.css";
import { useInsightsView } from "../use-view";
import { ChoosePeriods } from "./choose-periods";
import { CompareParts, daysOf, measureRows } from "./compare-parts";
import { CompareTable } from "./compare-table";

const ALL_SECTIONS = [...NUMBER_SECTIONS, ...OTHER_SECTIONS];

const useComparison = (request: CompareRequest | null) => usePage(request ? insightsKeys.compare(request) : [...insightsKeys.numbers, "compare", null], request && (() => insightsApi.compare(request)));

/** The overview of the first period. */
function overviewOf(period: Period): string {
  const { period: name, from, to } = periodParts(period);
  return `/insights?${new URLSearchParams(name ? { period: name } : { from: from!, to: to! })}`;
}

export function ComparePage() {
  const status = useInsightsStatus().data;
  const view = useInsightsView("history_days");
  const { params, change } = useAddress();
  const others = othersOf(params);
  const period = view.ask?.period ?? null;
  const numbers = period && requestOf(period, others, NUMBER_SECTIONS);
  const first = useComparison(numbers);
  const second = useComparison(period && requestOf(period, others, OTHER_SECTIONS));
  const behind = useBehind();
  if (status && status.history.first_day === null) return <NoHistory status={status} />;
  const today = status?.today ?? "";
  const choose = (next: Period, withOthers: Other[]) => change({ ...periodParts(next), with: othersText(withOthers), compare: null });
  const name = [periodText(view.period), ...others.map(otherName)].join(" with ");
  return (
    <div className="@container grid min-w-0 grid-cols-1 gap-6" data-testid="insights-compare" data-print-root>
      <div className="print:hidden">
        <BackLink href={overviewOf(view.period)}>Overview</BackLink>
      </div>
      <h2 className="text-lg font-semibold tracking-tight text-balance">Compare periods</h2>
      {status && <ChoosePeriods period={view.period} others={others} presets={presetsFor(today, status.history.first_day)} before={first.data && !first.refreshing ? first.data.to : null} today={today} onChange={choose} />}
      {period && !numbers ? (
        <EmptyState icon={ChartNoAxesColumn} title="All time has nothing before it" description="Compare it with another period, or choose a shorter first one." />
      ) : (
        <Answered answer={first} title="the comparison" placeholder={<Skeleton className="h-96 rounded-2xl" />}>
          {(data) =>
            nothingIn(data) ? (
              <EmptyState icon={ChartNoAxesColumn} title="No listening in these periods" description="Choose other periods, or one of the pairs above." />
            ) : (
              <div className="grid min-w-0 grid-cols-1 gap-10">
                <Numbers
                  data={data}
                  onOpen={behind.open}
                  actions={
                    <div className="flex flex-wrap gap-2 print:hidden">
                      <Button variant="outline" size="sm" onClick={() => window.print()} data-testid="compare-print">
                        <Printer aria-hidden /> Print
                      </Button>
                      {numbers && <ExportButton size="sm" canCreate={status?.can_create ?? false} ask={{ kind: "comparison", compare: { ...numbers, sections: ALL_SECTIONS } }} name={name} />}
                    </div>
                  }
                />
                <Answered answer={second} title="artists, tracks and genres" rows={8}>
                  {(more) => <CompareParts data={more} songs={data} onOpen={behind.open} />}
                </Answered>
              </div>
            )
          }
        </Answered>
      )}
      {behind.sheets}
    </div>
  );
}

function Numbers({ data, onOpen, actions }: { data: InsightsComparison; onOpen: (behind: Behind) => void; actions: ReactNode }) {
  const spans = spansOf(data);
  const listening = dataOf<InsightsResult>(data.sections.find((s) => s.key === "listening"));
  const few = listening.some((r) => r?.comparison?.enough_data === false);
  const uneven = unequal(spans);
  const partly = partlyKnown(data);
  const same = [data.same_part, ...(data.more ?? []).map((m) => m.same_part)].some(Boolean);
  // Two periods can only be drawn over each other when they have about as many steps.
  const drawn = spans.length === 2 && !uneven && spans[0].days > 1;
  return (
    <>
      <div className="grid min-w-0 gap-4">
        <div className="flex min-w-0 flex-wrap items-start justify-between gap-x-4 gap-y-3">
          <div className="grid min-w-0 gap-1">
            <p className="max-w-prose text-base text-pretty" data-testid="compare-lead">
              {leadOf(data) ?? `How long you listened in ${within(spans[0].label)} isn’t known.`}
            </p>
            <p className="max-w-prose text-xs text-pretty text-muted-foreground" data-testid="compare-rests">
              {same ? `${spans[0].label} isn’t over, so of every period only the first ${days(spans[0].days)} are counted. ` : ""}Only you can see this. Counted {formatDateTime(data.computed_at)}.
            </p>
          </div>
          {actions}
        </div>
        <CompareTable caption="The numbers side by side" first="Number" spans={spans} rows={measureRows(numberRows(data), spans, onOpen)} testId="compare-numbers" />
        <SmallPrint
          notes={[
            ...(few ? ["There are no percentages where a period has fewer than 20 plays: a few plays more or less would change them a lot."] : []),
            ...(uneven ? [`These periods aren’t equally long (${spans.map((s) => formatCount(s.days)).join(", ")} days): compare the time a day, not the sums.`] : []),
            ...(partly ? [partly] : []),
            ...listening.flatMap((r) => (r ? warningTexts(r.warnings, ["too_little_data", "comparison_too_little_data", "before_history", "comparison_before_history"]) : [])),
          ]}
        />
      </div>
      {drawn && <MeasureOverTime ask={{ period: daysOf(spans[0]), compare: daysOf(spans[1]) }} step={grainFor(spans[0].days)} metric="listened_ms" label="Listening time" onOpen={onOpen} testId="compare-over-time" />}
    </>
  );
}
