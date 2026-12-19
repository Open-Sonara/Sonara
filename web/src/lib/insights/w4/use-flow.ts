"use client";

/** Sonara Insights (Phase 43, 58.46) for Sonara Flow's editor: the parts of the reports and dashboards a workflow works with. */
import { useQueries, useQuery, type UseQueryOptions, type UseQueryResult } from "@tanstack/react-query";
import { useMemo } from "react";
import { retryInsights } from "../api";
import { insightsKeys } from "../keys";
import { useInsightsVocabulary } from "../use-insights";
import { cardDesignsApi } from "./api";
import { type NumberPart, type NumberSource, partsOf } from "./flow";
import type { Dashboard, Report, Widget } from "./types";
import { dashboardOptions, usePresets } from "./use-dashboards";
import { reportOptions } from "./use-reports";

export interface PartsFound {
  /** By the id of the report or the dashboard. */
  parts: ReadonlyMap<string, readonly NumberPart[]>;
  loading: boolean;
}

const widgetsIn = ({ config }: Report | Dashboard): readonly Widget[] => ("widgets" in config ? config.widgets : config.sections.flatMap((s) => s.widgets));

const collect = (results: UseQueryResult<Report | Dashboard>[]) => ({ loading: results.some((r) => r.isLoading), found: results.flatMap((r) => (r.data ? [{ id: r.data.id, titles: r.data.titles, widgets: widgetsIn(r.data) }] : [])) });

export function useNumberParts(sources: readonly NumberSource[]): PartsFound {
  const wanted = sources.length > 0;
  const presets = usePresets(wanted);
  const vocabulary = useInsightsVocabulary(wanted);
  const asked = useQueries({
    queries: sources.map(({ kind, id }) => (kind === "report" ? reportOptions(id) : dashboardOptions(id))) as unknown as UseQueryOptions<Report | Dashboard>[],
    combine: collect,
  });
  return useMemo(
    () => ({
      parts: new Map(asked.found.map((f) => [f.id, partsOf(f.widgets, { presets: presets.data, datasets: vocabulary.data?.datasets, titles: f.titles })])),
      loading: wanted && (asked.loading || presets.isLoading || vocabulary.isLoading),
    }),
    [asked, presets.data, presets.isLoading, vocabulary.data, vocabulary.isLoading, wanted],
  );
}

/** The designs of statistics cards: Sonara's and one's own. */
export function useCardDesigns() {
  return useQuery({ queryKey: [...insightsKeys.all, "card-designs", "flow"], queryFn: cardDesignsApi.list, staleTime: 60_000, retry: retryInsights });
}
