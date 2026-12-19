/**
 * Sonara Insights (Phase 43): fetching what widgets show. Every widget asks for itself, so each loads, fails and refreshes on
 * its own; what is asked within one moment goes out together (`POST …/data`, or `…/preview` for what isn't saved yet), a
 * few widgets at a time so the first ones don't wait for the last.
 * Not desktop-synced; no `next/*` imports.
 */
import { formatDay } from "@/lib/stats/stats";
import type { CompareTo, FilterNode, InsightsResult, Period } from "../types";
import { dashboardsApi } from "./api";
import { externalOf } from "./building";
import type { DashboardAsk, DashboardConfig, DashboardData, Widget, WidgetAnswer } from "./types";

/** What all widgets of a page share. */
export interface PageFrame {
  /** null: the person's usual one. */
  period: Period | null;
  compare: CompareTo | Period | null;
  filters: FilterNode | null;
}

export interface WidgetAsk {
  /** null: nothing of it is saved. */
  dashboardId: string | null;
  widget: Widget;
  frame: PageFrame;
  /** The widget as it is saved; null: it isn't, or it's different here. */
  saved: boolean;
  /** For this time only, beside (or instead of) what the saved page says. */
  now: Pick<DashboardAsk, "period" | "compare" | "filters">;
  fresh?: boolean;
}

export const AT_ONCE = 6;
const REQUESTS = 2;

interface Waiting {
  ask: WidgetAsk;
  resolve: (answer: WidgetAnswer & { page: DashboardData["period"] }) => void;
  reject: (error: unknown) => void;
}

/** The calls it makes; tests give their own. */
export interface WidgetCalls {
  data: (id: string, ask: DashboardAsk) => Promise<DashboardData>;
  preview: (config: DashboardConfig) => Promise<DashboardData>;
}

export function widgetFetcher(calls: WidgetCalls = { data: (id, ask) => dashboardsApi.data(id, ask), preview: (config) => dashboardsApi.preview(config) }) {
  let waiting: Waiting[] = [];
  let scheduled = false;
  const ready: (() => Promise<void>)[] = [];
  let running = 0;

  const pump = () => {
    while (running < REQUESTS && ready.length) {
      running += 1;
      void ready.shift()!().finally(() => {
        running -= 1;
        pump();
      });
    }
  };
  const send = async (group: Waiting[]) => {
    const { dashboardId, saved, now, frame, fresh } = group[0].ask;
    try {
      const data =
        saved && dashboardId
          ? await calls.data(dashboardId, { ...now, widgets: group.map((g) => g.ask.widget.id), ...(fresh ? { fresh } : {}) })
          : await calls.preview({ sections: [{ title: "", widgets: group.map((g) => g.ask.widget) }], ...(frame.period ? { period: frame.period } : {}), ...(frame.compare ? { compare: frame.compare } : {}), ...(frame.filters ? { filters: frame.filters } : {}) });
      const byId = new Map(data.widgets.map((w) => [w.id, w]));
      for (const g of group) {
        const found = byId.get(g.ask.widget.id);
        if (found) g.resolve({ ...found, page: data.period });
        else g.reject(new Error("This widget isn’t on the saved dashboard any more. Load the page again."));
      }
    } catch (error) {
      // One question that can't even be read takes the others with it: then each is asked alone.
      if (group.length > 1 && !saved) for (const g of group) ready.push(() => send([g]));
      else for (const g of group) g.reject(error);
      pump();
    }
  };
  const flush = () => {
    scheduled = false;
    const groups = new Map<string, Waiting[]>();
    for (const w of waiting) {
      const { dashboardId, saved, now, frame, fresh } = w.ask;
      const key = JSON.stringify(saved ? [dashboardId, now, fresh] : [null, frame]);
      groups.set(key, [...(groups.get(key) ?? []), w]);
    }
    waiting = [];
    for (const group of groups.values()) {
      // The same widget may be asked twice in one moment (a page and a full-screen view of it).
      const chunks: Waiting[][] = [];
      for (const w of group) {
        const open = chunks.find((c) => c.length < AT_ONCE && !c.some((o) => o.ask.widget.id === w.ask.widget.id));
        if (open) open.push(w);
        else chunks.push([w]);
      }
      for (const chunk of chunks) ready.push(() => send(chunk));
    }
    pump();
  };
  return (ask: WidgetAsk) =>
    new Promise<WidgetAnswer & { page: DashboardData["period"] }>((resolve, reject) => {
      waiting.push({ ask, resolve, reject });
      if (!scheduled) {
        scheduled = true;
        setTimeout(flush, 0);
      }
    });
}

export const fetchWidget = widgetFetcher();

/**
 * When nothing is known of what a widget divides by: the sentence to show instead of a chart with the one mark "Not known"
 * (or of an empty one). null: something is known, or there is nothing at all.
 */
export function nothingKnown(result: InsightsResult): string | null {
  for (const column of result.columns) {
    if (column.kind !== "dimension" || column.type === "time") continue;
    const covered = result.coverage.find((c) => c.key === column.key);
    if (covered && covered.known === 0 && covered.total > 0) {
      const all = covered.total === 1 ? `the 1 ${covered.of.replace(/s$/, "")}` : `any of the ${covered.total.toLocaleString()} ${covered.of}`;
      return `${column.label} isn’t known for ${all}.${covered.since ? ` Recorded since ${formatDay(covered.since)}.` : ""}`;
    }
    if (!covered && result.rows.length > 0 && result.rows.every((r) => r.keys[column.key]?.id === null)) return `${column.label} isn’t known for anything here.`;
  }
  return null;
}

/** The modules an answer rests on. `labels`: only the groups are theirs, what's counted is Sonara's. */
export function fromModules(result: InsightsResult): { name: string; labels: boolean }[] {
  const names = (kind: "metric" | "dimension") => [...new Set(result.columns.flatMap((c) => (c.kind === kind ? (externalOf(c) ?? []) : [])))];
  const counted = names("metric");
  return [...counted.map((name) => ({ name, labels: false })), ...names("dimension").filter((n) => !counted.includes(n)).map((name) => ({ name, labels: true }))];
}
