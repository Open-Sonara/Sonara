"use client";

/**
 * Sonara Insights (Phase 43): Insights and Statistics share one place in the menus (the page destination `statistics`):
 * Insights while it's on for the server and the person, the Statistics page otherwise. The workspace says which
 * (`insights`; an older server doesn't, and has only Statistics).
 */
import { useWorkspace } from "@/lib/workspace/use-workspace";

export interface StatisticsPlace {
  label: string;
  href: string;
}

const INSIGHTS: StatisticsPlace = { label: "Insights", href: "/insights" };
const STATISTICS: StatisticsPlace = { label: "Statistics", href: "/stats" };

/** `undefined` while the workspace loads counts as on: `/insights` goes to `/stats` by itself when it turns out not to be. */
export function statisticsPlace(insights: boolean | undefined, loaded = true): StatisticsPlace {
  return insights === true || !loaded ? INSIGHTS : STATISTICS;
}

export function useStatisticsPlace(): StatisticsPlace {
  const { data } = useWorkspace();
  return statisticsPlace(data?.insights, data !== undefined);
}
