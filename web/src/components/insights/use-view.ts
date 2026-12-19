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

/** What a page does its own way. Give a constant: a new object each time means a new question each time. */
export interface ViewDefaults {
  /** Shown when the address names no period, instead of the person's usual one. */
  period?: Period;
  /** The page compares with this unless the address says `compare=none`. */
  compare?: CompareTo;
  /** The same with the period before. */
  compares?: boolean;
  /** Parts of the address that stop making sense with other numbers: the page of a list. */
  forget?: readonly string[];
}

const NOTHING: ViewDefaults = {};

export function useInsightsView(datasetKey: string, defaults: ViewDefaults = NOTHING): InsightsView {
  const { period: standard, compares = false, compare: usually = compares ? "previous" : null, forget } = defaults;
  const params = useSearchParams();
  const pathname = usePathname();
  const router = useRouter();
  const status = useInsightsStatus().data;
  const dataset = useDataset(datasetKey);
  const preferred = status?.default_period;
  const text = params.toString();
  const read = useMemo(() => {
    const address = new URLSearchParams(text);
    const period: Period = parsePeriod(address) ?? standard ?? (preferred ? { preset: preferred } : DEFAULT_PERIOD);
    const filter = parseFilter(address);
    const { filter: usable, left } = usableFilter(filter, dataset?.fields ?? []);
    const compare = comparable(period) ? (parseCompare(address) ?? (comparesWithNothing(address) ? null : usually)) : null;
    const known = (preferred !== undefined || standard !== undefined || parsePeriod(address) !== null) && (filter === null || dataset !== undefined);
    return { period, compare, filter, unused: dataset ? left : [], ask: known ? { dataset: datasetKey, period, compare, filters: usable } : null };
  }, [text, preferred, standard, usually, dataset, datasetKey]);

  const change = (changes: Record<string, string | null>) => {
    const next = new URLSearchParams(text);
    for (const name of forget ?? []) next.delete(name);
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
    setCompare: (compare) => change({ compare: compare ?? (usually ? "none" : null) }),
    setFilter: (filter) => {
      const value = filterText(filter);
      if (filter && value === null) return false;
      change({ filter: value });
      return true;
    },
  };
}
