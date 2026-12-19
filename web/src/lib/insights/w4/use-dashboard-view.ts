"use client";

/**
 * Sonara Insights (Phase 43, 58.35): the period, comparison and filter over a whole dashboard. While it's looked at they come
 * from the address and count only for this time (the filter besides the dashboard's own); while it's edited they are what
 * the dashboard says from then on. Both give the toolbar what it knows from other pages.
 */
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useMemo } from "react";
import { both, filterText, parseFilter, usableFilter } from "../filters";
import { comparable, DEFAULT_PERIOD, parsePeriod, periodParts } from "../period";
import type { CompareTo, FilterNode, Period } from "../types";
import { useInsightsStatus, useInsightsVocabulary } from "../use-insights";
import { datasetsOf, pageFields, widgetsOf } from "./dashboard";
import type { DashboardConfig } from "./types";
import { usePresets } from "./use-dashboards";
import type { PageFrame, WidgetAsk } from "./widget-answers";

/** What `InsightsToolbar` takes. */
interface ToolbarView {
  period: Period;
  compare: CompareTo | null;
  filter: FilterNode | null;
  unused: FilterNode[];
  dataset: ReturnType<typeof pageFields> | undefined;
  ask: null;
  setPeriod: (period: Period) => void;
  setCompare: (compare: CompareTo | null) => void;
  setFilter: (filter: FilterNode | null) => boolean;
}

export interface DashboardView {
  toolbar: ToolbarView;
  frame: PageFrame;
  /** What the address adds to the saved dashboard. */
  now: WidgetAsk["now"];
  /** False while it isn't known yet what the filter in the address means; nothing is asked until then. */
  ready: boolean;
  /** Whether the address says something else than the dashboard. */
  changed: boolean;
  reset: () => void;
}

const COMPARES = ["none", "previous", "year_before"] as const;
const asCompare = (value: PageFrame["compare"]): CompareTo | null => (typeof value === "string" ? value : null);

export function useAddress() {
  const params = useSearchParams();
  const pathname = usePathname();
  const router = useRouter();
  const text = params.toString();
  return {
    text,
    change: (changes: Record<string, string | null>) => {
      const next = new URLSearchParams(text);
      for (const [name, value] of Object.entries(changes)) {
        if (value === null) next.delete(name);
        else next.set(name, value);
      }
      const search = next.toString();
      router.replace(search ? `${pathname}?${search}` : pathname, { scroll: false });
    },
  };
}

export function useDashboardView(config: DashboardConfig, edit: ((change: (config: DashboardConfig) => DashboardConfig) => void) | null): DashboardView {
  const { text, change } = useAddress();
  const usual = useInsightsStatus().data?.default_period;
  const presets = usePresets();
  const vocabulary = useInsightsVocabulary().data;
  const widgets = widgetsOf(config);
  const keys = datasetsOf(widgets, presets.data).join(" ");
  const dataset = useMemo(() => (vocabulary ? pageFields(keys ? keys.split(" ") : [], vocabulary) : undefined), [vocabulary, keys]);
  const own = { period: config.period ?? null, compare: config.compare ?? null, filters: config.filters ?? null };
  const address = useMemo(() => {
    const params = new URLSearchParams(text);
    return { period: parsePeriod(params), compare: COMPARES.find((c) => c === params.get("compare")) ?? null, filter: parseFilter(params) };
  }, [text]);
  const usually = (period: Period | null): Period => period ?? (usual ? { preset: usual } : DEFAULT_PERIOD);

  if (edit) {
    const set = (part: Partial<DashboardConfig>) => edit((c) => ({ ...c, ...part }));
    const period = usually(own.period);
    return {
      toolbar: {
        period,
        compare: comparable(period) ? asCompare(own.compare) : null,
        filter: own.filters,
        unused: own.filters && dataset ? usableFilter(own.filters, dataset.fields).left : [],
        dataset,
        ask: null,
        setPeriod: (next) => set({ period: next, ...(comparable(next) ? {} : { compare: null }) }),
        setCompare: (compare) => set({ compare }),
        setFilter: (filters) => {
          set({ filters });
          return true;
        },
      },
      frame: own,
      now: {},
      ready: true,
      changed: false,
      reset: () => undefined,
    };
  }
  const period = usually(address.period ?? own.period);
  const usable = dataset ? usableFilter(address.filter, dataset.fields) : { filter: null, left: [] };
  const compare: PageFrame["compare"] = !comparable(period) ? null : address.compare === "none" ? null : (address.compare ?? own.compare);
  const now: WidgetAsk["now"] = {
    ...(address.period ? { period: address.period } : {}),
    ...(own.compare && compare === null ? { compare: "none" as const } : address.compare && address.compare !== "none" && compare ? { compare: address.compare } : {}),
    ...(usable.filter ? { filters: usable.filter } : {}),
  };
  return {
    toolbar: {
      period,
      compare: asCompare(compare),
      filter: address.filter,
      unused: usable.left,
      dataset,
      ask: null,
      setPeriod: (next) => change(periodParts(next)),
      setCompare: (next) => change({ compare: next ?? (own.compare ? "none" : null) }),
      setFilter: (filter) => {
        const value = filterText(filter);
        if (filter && value === null) return false;
        change({ filter: value });
        return true;
      },
    },
    frame: { period: address.period ?? own.period, compare, filters: both(own.filters, usable.filter) },
    now,
    ready: address.filter === null || (dataset !== undefined && !presets.isPending),
    changed: Object.keys(now).length > 0,
    reset: () => change({ period: null, from: null, to: null, compare: null, filter: null }),
  };
}
