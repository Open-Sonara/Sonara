"use client";

/**
 * Sonara Insights (Phase 43): what a page shows, from its address: the period, what it's compared with and the filter. A
 * page asks `useInsightsView("its_dataset")` and puts `view.ask` into its questions; `InsightsToolbar` changes the address.
 */
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useMemo } from "react";
import { filterText, parseFilter, usableFilter } from "@/lib/insights/filters";
import { comparable, comparesWithNothing, DEFAULT_PERIOD, parseCompare, parsePeriod, periodParts } from "@/lib/insights/period";
import type { CompareTo, DatasetInfo, FilterNode, Period } from "@/lib/insights/types";
import { useDataset, useInsightsStatus } from "@/lib/insights/use-insights";

export interface InsightsView {
  period: Period;
  compare: CompareTo | null;
  /** The filter as the address has it. */
  filter: FilterNode | null;
  /** The parts of it this page's data can't be filtered by; they aren't used, and stay for other pages. */
  unused: FilterNode[];
  dataset: DatasetInfo | null | undefined;
  /** For a question about this page's data: `{ ...view.ask, metrics: ["plays"] }`. null while it isn't known yet. */
  ask: { dataset: string; period: Period; compare: CompareTo | null; filters: FilterNode | null } | null;
  setPeriod: (period: Period) => void;
  setCompare: (compare: CompareTo | null) => void;
  /** False when it's too long for an address (then nothing changes). */
  setFilter: (filter: FilterNode | null) => boolean;
}

/** `compares`: the page compares with the period before unless somebody turns it off (`?compare=none`). */
export function useInsightsView(datasetKey: string, { compares = false }: { compares?: boolean } = {}): InsightsView {
  const params = useSearchParams();
  const pathname = usePathname();
  const router = useRouter();
  const status = useInsightsStatus().data;
  const dataset = useDataset(datasetKey);
  const preferred = status?.default_period;
  const text = params.toString();
  const read = useMemo(() => {
    const address = new URLSearchParams(text);
    const period: Period = parsePeriod(address) ?? (preferred ? { preset: preferred } : DEFAULT_PERIOD);
    const filter = parseFilter(address);
    const { filter: usable, left } = usableFilter(filter, dataset?.fields ?? []);
    const compare = comparable(period) ? (parseCompare(address) ?? (compares && !comparesWithNothing(address) ? "previous" : null)) : null;
    const known = (preferred !== undefined || parsePeriod(address) !== null) && (filter === null || dataset !== undefined);
    return { period, compare, filter, unused: dataset ? left : [], ask: known ? { dataset: datasetKey, period, compare, filters: usable } : null };
  }, [text, preferred, dataset, datasetKey, compares]);

  const change = (changes: Record<string, string | null>) => {
    const next = new URLSearchParams(text);
    for (const [name, value] of Object.entries(changes)) {
      if (value === null) next.delete(name);
      else next.set(name, value);
    }
    const search = next.toString();
    router.replace(search ? `${pathname}?${search}` : pathname, { scroll: false });
  };
  return {
    ...read,
    dataset,
    setPeriod: (period) => change(periodParts(period)),
    setCompare: (compare) => change({ compare: compare ?? (compares ? "none" : null) }),
    setFilter: (filter) => {
      const value = filterText(filter);
      if (filter && value === null) return false;
      change({ filter: value });
      return true;
    },
  };
}
