/**
 * Sonara Insights (Phase 43, 58.38): a report's definition beside a dashboard's: one list of widgets instead of sections.
 * While somebody changes a report it's handled as a dashboard with one section.
 * Not desktop-synced; no `next/*` imports.
 */
import { periodText } from "../period";
import type { InsightsResult, Period } from "../types";
import { freshId, MAX_WIDGETS, widgetsOf } from "./dashboard";
import type { DashboardConfig, ReportConfig, ReportRun, Widget } from "./types";

export const asPage = ({ widgets, ...rest }: ReportConfig): DashboardConfig => ({ ...rest, sections: [{ title: "", widgets }] });

export const asReport = (config: DashboardConfig): ReportConfig => ({
  widgets: widgetsOf(config),
  ...(config.period ? { period: config.period } : {}),
  ...(config.compare ? { compare: config.compare } : {}),
  ...(config.filters ? { filters: config.filters } : {}),
});

/** A report of what a dashboard shows: its section names become headings, as a report has no sections. */
export function reportOf(config: DashboardConfig): ReportConfig {
  const named = config.sections.filter((s) => s.widgets.length && s.title.trim());
  const headings = named.length > 0 && widgetsOf(config).length + named.length <= MAX_WIDGETS;
  let made: DashboardConfig = { ...config, sections: [{ title: "", widgets: [] }] };
  for (const section of config.sections) {
    const heading: Widget[] = headings && named.includes(section) ? [{ id: freshId({ sections: [...config.sections, ...made.sections] }), type: "text", title: "", size: { w: 4, h: 1 }, options: { text: `## ${section.title.trim()}` } }] : [];
    made = { ...made, sections: [{ title: "", widgets: [...made.sections[0].widgets, ...heading, ...section.widgets] }] };
  }
  return asReport(made);
}

/** Whether an answer lists tracks, so a playlist can be made of what it listed. */
export const listsTracks = (result: InsightsResult | null): boolean => Boolean(result?.rows.length && result.columns.some((c) => c.kind === "dimension" && c.entity === "track"));

/** Whether an earlier run counted some things differently from now. */
export const countedDifferently = (run: Pick<ReportRun, "calculation_version" | "current_calculation_version">): boolean => run.calculation_version < run.current_calculation_version;

/** What a report without a period of its own is about, inside a sentence. */
export function automaticText(period: Period): string {
  const text = periodText(period).toLocaleLowerCase();
  return "preset" in period && /^last_\d+$/.test(period.preset) ? `the ${text} before it’s made` : `what had just ended when it’s made, so now ${text}`;
}
