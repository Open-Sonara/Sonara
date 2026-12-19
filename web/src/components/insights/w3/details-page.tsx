"use client";

/**
 * Sonara Insights (Phase 43): `/insights/<page>/details`: what is behind a number. The address says which measures (`of`), of
 * what (`filter`), split by what (`by`) and in which period; a row leads one step further, until there is nothing left to
 * split by. Where there are tracks, they are listed below.
 */
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useMemo } from "react";
import { PageIntro } from "@/components/settings/settings-section";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import type { ChartPoint } from "@/lib/insights/chart";
import { both } from "@/lib/insights/filters";
import { INSIGHTS_PAGES } from "@/lib/insights/nav";
import { keepPeriod } from "@/lib/insights/period";
import type { FilterNode, InsightsItems, InsightsResult } from "@/lib/insights/types";
import { useInsightsQuery } from "@/lib/insights/use-insights";
import { type DetailsHome, type DetailSet, detailSet, type DetailSetId, metricsFor, splitsOf, thingOf, TIME, timeStep } from "@/lib/insights/w3/details";
import { filterSource } from "@/lib/insights/w3/hooks";
import { formatCount } from "@/lib/stats/stats";
import { AnswerBody, AnswerNotes, Note, OLDER_SUMMARIZED } from "../parts";
import { FilterChips, InsightsToolbar } from "../toolbar";
import { useInsightsView } from "../use-view";
import { BackLink, Chart, KeyNumbers, numbersOf, Part, Quiet, TextLink } from "./parts";
import { TrackPages } from "./track-pages";
import { useAddress, useDetails } from "./use-details";

/** Rows asked for; RankingTable shows ten at first and more on request. */
const ROWS = 200;

export function DetailsPage({ home }: { home: DetailsHome }) {
  const params = useSearchParams();
  const set = detailSet(params.get("of"), home);
  const page = INSIGHTS_PAGES.find((p) => p.key === home)!;
  return (
    <div className="grid min-w-0 grid-cols-1 gap-6" data-testid="insights-details">
      <BackLink href={`${page.href}${keepPeriod(params)}`}>{page.label}</BackLink>
      {set ? (
        <Details key={set.id} set={set} home={home} />
      ) : (
        <Quiet>
          This address names no numbers. They are on the <TextLink href={`${page.href}${keepPeriod(params)}`}>{page.label} page</TextLink>.
        </Quiet>
      )}
    </div>
  );
}

function Details({ set, home }: { set: DetailSet & { id: DetailSetId }; home: DetailsHome }) {
  const view = useInsightsView(set.dataset);
  const { params, change } = useAddress();
  const { ask, dataset } = view;
  const filter = ask?.filters ?? null;
  const splits = splitsOf(set, filter);
  const asked = params.get("by");
  const by = asked && splits.includes(asked) ? asked : (splits[0] ?? null);
  const known = metricsFor(set, null, filter);
  const thing = thingOf(filter);
  const totals = useInsightsQuery(ask && { dataset: ask.dataset, metrics: known, filters: filter, ...(set.timeless ? {} : { period: ask.period, compare: ask.compare }) });
  const nameOf = (key: string) => (key === TIME ? "Time" : (dataset?.dimensions.find((d) => d.key === key)?.label ?? key));

  if (dataset === null) return <Quiet>Your role doesn’t include these numbers.</Quiet>;
  return (
    <>
      <PageIntro
        title={set.label}
        description={filter ? undefined : set.timeless ? "Everything there is now." : "Everything in this period."}
        actions={
          thing ? (
            <Button asChild variant="outline" size="sm">
              <Link href={thing.href}>Open the {thing.name}</Link>
            </Button>
          ) : undefined
        }
      />
      {set.timeless ? <FilterChips view={view} labels={totals.result?.labels} /> : <InsightsToolbar view={view} labels={totals.result?.labels} />}
      <AnswerBody answer={totals} title="these numbers" rows={2}>
        {(result) => (
          <>
            <KeyNumbers items={numbersOf(result, known, { good: set.good, coverage: false })} testId="details-totals" />
            <AnswerNotes result={result} />
          </>
        )}
      </AnswerBody>
      {by && ask && (
        <Part
          title="In detail"
          testId="details-split"
          actions={
            splits.length > 1 ? (
              <SelectField
                aria-label="Split by"
                className="h-9 w-auto max-w-full min-w-44"
                value={by}
                onValueChange={(next) => change({ by: next === splits[0] ? null : next })}
                options={splits.map((s) => ({ value: s, label: `By ${nameOf(s).toLowerCase()}` }))}
              />
            ) : undefined
          }
        >
          {by === TIME ? <OverTime set={set} home={home} filter={filter} view={view} days={totals.refreshing ? null : (totals.result?.period.days ?? null)} /> : <ByThing set={set} home={home} by={by} filter={filter} view={view} hasItems={dataset?.has_items ?? false} />}
        </Part>
      )}
      {dataset?.has_items && ask && <Behind set={set} filter={filter} view={view} labels={totals.result?.labels ?? {}} />}
    </>
  );
}

type View = ReturnType<typeof useInsightsView>;

function ByThing({ set, home, by, filter, view, hasItems }: { set: DetailSet & { id: DetailSetId }; home: DetailsHome; by: string; filter: FilterNode | null; view: View; hasItems: boolean }) {
  const details = useDetails(home);
  const metrics = metricsFor(set, by, filter);
  const { ask } = view;
  const answer = useInsightsQuery(
    ask && { dataset: ask.dataset, metrics, dimensions: [by], filters: filter, limit: ROWS, sort: [{ by: metrics[0], direction: "desc" }], ...(set.timeless ? {} : { period: ask.period, compare: ask.compare }) },
  );
  const link = (point: ChartPoint) => (leadsOn(set, hasItems, filter, point.drill) ? details.href(set.id, both(filter, point.drill as FilterNode)) : null);
  return (
    <AnswerBody answer={answer} title="the list" rows={6}>
      {(result) => (
        <>
          <Chart type="table" result={result} title={titleOf(result, by)} href={link} emptyText="Nothing of this was recorded." testId="details-list" />
          {result.total_rows !== null && result.total_rows > result.rows.length && (
            <p className="text-xs text-muted-foreground">
              The first {formatCount(result.rows.length)} of {formatCount(result.total_rows)}.
            </p>
          )}
        </>
      )}
    </AnswerBody>
  );
}

/** Whether there is more to see behind a row than the row itself. */
function leadsOn(set: DetailSet, hasItems: boolean, filter: FilterNode | null, drill: unknown): boolean {
  return Boolean(drill) && (hasItems || splitsOf(set, both(filter, drill as FilterNode)).length > 0);
}

const titleOf = (result: InsightsResult, by: string) => `By ${(result.columns.find((c) => c.key === by)?.label ?? by).toLowerCase()}`;

function OverTime({ set, home, filter, view, days }: { set: DetailSet & { id: DetailSetId }; home: DetailsHome; filter: FilterNode | null; view: View; days: number | null }) {
  const details = useDetails(home);
  const { params, change } = useAddress();
  const { ask, dataset } = view;
  const metrics = metricsFor(set, null, filter);
  const wanted = params.get("measure");
  const metric = wanted && metrics.includes(wanted) ? wanted : metrics[0];
  const step = days === null ? null : timeStep(days, filter);
  const answer = useInsightsQuery(
    ask && step ? { dataset: ask.dataset, metrics: [metric], dimensions: [step], filters: filter, limit: 500, sort: [{ by: step, direction: "asc" }], period: ask.period, compare: ask.compare } : null,
  );
  const nameOf = (key: string) => dataset?.metrics.find((m) => m.key === key)?.label ?? key;
  return (
    <AnswerBody answer={answer} title="the course" rows={5}>
      {(result) => {
        const adds = result.columns.find((c) => c.key === metric)?.additive ?? false;
        return (
          <Chart
            type={adds ? "column" : "line"}
            result={result}
            title={`${nameOf(metric)} by ${step}`}
            onSelect={leadsOn(set, dataset?.has_items ?? false, filter, result.rows.find((r) => r.drill)?.drill) ? details.open(set.id, filter) : undefined}
            testId="details-course"
            actions={
              metrics.length > 1 ? (
                <SelectField
                  aria-label="Measure"
                  className="h-8 w-auto max-w-52"
                  value={metric}
                  onValueChange={(next) => change({ measure: next === metrics[0] ? null : next })}
                  options={metrics.map((m) => ({ value: m, label: nameOf(m) }))}
                />
              ) : undefined
            }
          />
        );
      }}
    </AnswerBody>
  );
}

/** The tracks these numbers are made of. */
function Behind({ set, filter, view, labels }: { set: DetailSet & { id: DetailSetId }; filter: FilterNode | null; view: View; labels: Record<string, string> }) {
  const period = set.timeless ? null : view.period;
  const source = useMemo(() => filterSource({ dataset: set.dataset, filters: filter }, period), [set.dataset, filter, period]);
  const named = Object.values(labels);
  return (
    <Part title="Tracks" testId="details-tracks">
      <TrackPages<InsightsItems> source={source} label={named.length === 1 ? named[0] : set.label} contextId={`details:${set.id}`} empty="There are none.">
        {({ more }) => (
          <>
            {more.hidden > 0 && <Note>{formatCount(more.hidden)} more aren’t shown, because your account may not see them.</Note>}
            {more.summarized && <Note>{OLDER_SUMMARIZED}</Note>}
          </>
        )}
      </TrackPages>
    </Part>
  );
}
