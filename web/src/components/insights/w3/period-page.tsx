"use client";

/**
 * Sonara Insights (Phase 43): what the server's pages and Devices share: one question for a page and a period, the toolbar
 * above it, a link to where the thing itself is managed, and one answer looked at in several ways.
 */
import { ChartNoAxesColumn } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import { PageIntro } from "@/components/settings/settings-section";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { EmptyState } from "@/components/ui/states";
import type { PeriodPageKey } from "@/lib/insights/w3/api";
import type { DetailsHome, DetailSetId } from "@/lib/insights/w3/details";
import { usePeriodPage } from "@/lib/insights/w3/hooks";
import type { InsightsSection, PeriodPages } from "@/lib/insights/w3/types";
import type { FilterNode, InsightsResult } from "@/lib/insights/types";
import { InsightsToolbar } from "../toolbar";
import { type InsightsView, useInsightsView } from "../use-view";
import { Chart, PageBody, Part, type PartProps, SectionBody, ViewChoice } from "./parts";
import { useAddressChoice, useDetails } from "./use-details";

export interface PeriodPageContext<K extends PeriodPageKey> {
  data: PeriodPages[K];
  retry: () => void;
  view: InsightsView;
  details: ReturnType<typeof useDetails>;
}

export interface PeriodPageProps<K extends PeriodPageKey> {
  page: K;
  title: string;
  description: string;
  /** What it is in a message: "the storage". */
  name: string;
  /** One of the page's datasets. */
  dataset: string;
  /** Where the thing itself is managed. */
  manage?: { href: string; label: string } | null;
  /** False: the page puts the toolbar where the period matters (`PeriodToolbar`). */
  toolbar?: boolean;
  /** Instead of one empty part after another, when there is nothing at all. */
  nothing?: { when: (data: PeriodPages[K]) => boolean; title: string; description: string };
  children: (context: PeriodPageContext<K>) => ReactNode;
}

/** The period and the comparison; these pages have no filter, their numbers lead to one. */
export function PeriodToolbar({ view }: { view: InsightsView }) {
  return <InsightsToolbar view={view} filters={false} />;
}

export function PeriodPage<K extends PeriodPageKey>({ page, title, description, name, dataset, manage, toolbar = true, nothing, children }: PeriodPageProps<K>) {
  const view = useInsightsView(dataset);
  const details = useDetails(page as DetailsHome);
  const query = usePeriodPage(page, view.ask && { period: view.ask.period, compare: view.ask.compare });
  const retry = () => void query.refetch();
  return (
    <div className="grid min-w-0 grid-cols-1 gap-6" data-testid={`insights-${page}`}>
      <PageIntro
        title={title}
        description={description}
        actions={
          manage ? (
            <Button asChild variant="outline" size="sm">
              <Link href={manage.href}>{manage.label}</Link>
            </Button>
          ) : undefined
        }
      />
      {toolbar && <PeriodToolbar view={view} />}
      <PageBody<PeriodPages[K]> query={query} title={name}>
        {(data) => (nothing?.when(data) ? <EmptyState icon={ChartNoAxesColumn} title={nothing.title} description={nothing.description} /> : children({ data, retry, view, details }))}
      </PageBody>
    </div>
  );
}

/** Nothing was recorded in any of these parts (or they aren't this person's to see). */
export const allEmpty = (...sections: readonly InsightsSection<unknown>[]) => sections.every((s) => s.status === "empty" || s.status === "not_allowed");

// --- one answer, looked at in several ways ---------------------------------------------------------------------------------

export interface Way<T> {
  value: string;
  label: string;
  result: (data: T) => InsightsResult | null;
}

export interface WaysProps<T> extends Omit<PartProps, "children" | "actions"> {
  section: InsightsSection<T>;
  name: string;
  onRetry: () => void;
  /** Its name in the address. */
  param: string;
  ways: readonly Way<T>[];
  metric: string;
  chartTitle: (way: Way<T>) => string;
  /** Where a bar leads. */
  open?: { of: DetailSetId; home: DetailsHome; base?: FilterNode | null };
  type?: "bar" | "table";
  emptyText?: string;
  children?: (data: T, way: Way<T>) => ReactNode;
}

/** The same whole by one thing or by another: always one at a time, because the parts of two ways are never added up. */
export function Ways<T>({ section, name, onRetry, param, ways, metric, chartTitle, open, type = "bar", emptyText, children, ...part }: WaysProps<T>) {
  const details = useDetails(open?.home ?? "library");
  const offered = section.data ? ways.filter((w) => w.result(section.data!) !== null) : ways;
  const [value, setValue] = useAddressChoice(
    param,
    offered.map((w) => w.value),
  );
  const way = offered.find((w) => w.value === value) ?? offered[0];
  return (
    <Part {...part} actions={offered.length > 1 && section.data ? <ViewChoice label={`${part.title}: shown by`} value={way.value} options={offered.map((w) => ({ value: w.value, label: w.label }))} onChange={setValue} /> : undefined}>
      <SectionBody section={section} title={name} onRetry={onRetry}>
        {(data) => {
          const result = way?.result(data);
          if (!way || !result) return null;
          return (
            <>
              {type === "table" ? (
                <Chart type="table" result={result} title={chartTitle(way)} href={open ? details.link(open.of, open.base) : undefined} emptyText={emptyText} />
              ) : (
                <Chart type="bar" result={result} options={{ metric }} title={chartTitle(way)} onSelect={open ? details.open(open.of, open.base) : undefined} emptyText={emptyText} />
              )}
              {children?.(data, way)}
            </>
          );
        }}
      </SectionBody>
    </Part>
  );
}

/**
 * Several measures of the same days, one at a time: their units differ, and one line is read faster than five. What adds up
 * is drawn as columns, rates and averages as a line.
 */
export function CourseChart({ result, metrics = result.columns.flatMap((c) => (c.kind === "metric" ? c.key : [])), param, title, onSelect, height = 240, headingLevel = 4 }: { result: InsightsResult; metrics?: readonly string[]; param: string; title: (metric: string) => string; onSelect?: ChartOpen; height?: number; headingLevel?: 3 | 4 }) {
  const offered = metrics.flatMap((m) => result.columns.find((c) => c.kind === "metric" && c.key === m) ?? []);
  const [metric, setMetric] = useAddressChoice(
    param,
    offered.map((c) => c.key),
  );
  const shown = offered.find((c) => c.key === metric) ?? offered[0];
  if (!shown) return null;
  return (
    <Chart
      type={shown.additive ? "column" : "line"}
      result={result}
      options={{ metric: shown.key }}
      title={title(shown.label)}
      height={height}
      headingLevel={headingLevel}
      onSelect={onSelect}
      actions={
        offered.length > 1 ? (
          <SelectField aria-label="Measure" className="h-8 w-auto max-w-56" value={shown.key} onValueChange={setMetric} options={offered.map((c) => ({ value: c.key, label: c.label }))} />
        ) : undefined
      }
    />
  );
}

type ChartOpen = ReturnType<ReturnType<typeof useDetails>["open"]>;
