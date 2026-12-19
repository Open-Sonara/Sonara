/**
 * Sonara Insights (Phase 43, 58.35): a dashboard while somebody changes it: adding, moving and sizing its widgets, and what
 * to call things. Every change makes a new configuration; nothing here knows React or the server.
 * Not desktop-synced; no `next/*` imports.
 */
import type { DatasetInfo, FieldInfo, FilterNode, InsightsQuery, InsightsVocabulary } from "../types";
import type { DashboardConfig, DashboardSection, Widget, WidgetPreset, WidgetSize } from "./types";

export const MAX_WIDGETS = 40;
export const MAX_SECTIONS = 20;
export const MAX_COLUMNS = 4;
export const MAX_ROWS = 3;
export const NAME_MAX = 120;
export const TEXT_MAX = 4000;
export const NOTE_MAX = 300;

export const DEFAULT_SIZE: WidgetSize = { w: 2, h: 1 };

export const sizeOf = (widget: Pick<Widget, "size">): WidgetSize => ({ ...DEFAULT_SIZE, ...widget.size });

export const widgetsOf = (config: DashboardConfig): Widget[] => config.sections.flatMap((s) => s.widgets);

/** Where a widget is. */
export interface Place {
  section: number;
  index: number;
}

export function placeOf(config: DashboardConfig, id: string): Place | null {
  for (let section = 0; section < config.sections.length; section += 1) {
    const index = config.sections[section].widgets.findIndex((w) => w.id === id);
    if (index >= 0) return { section, index };
  }
  return null;
}

/** An id no widget of the page has. */
export function freshId(config: DashboardConfig): string {
  const taken = new Set(widgetsOf(config).map((w) => w.id));
  let n = taken.size + 1;
  while (taken.has(`w${n}`)) n += 1;
  return `w${n}`;
}

const withSections = (config: DashboardConfig, sections: DashboardSection[]): DashboardConfig => ({ ...config, sections });

function inSection(config: DashboardConfig, at: number, edit: (widgets: Widget[]) => Widget[]): DashboardConfig {
  return withSections(
    config,
    config.sections.map((s, i) => (i === at ? { ...s, widgets: edit(s.widgets) } : s)),
  );
}

/** At the end of a section (the last one unless said otherwise). */
export function addWidget(config: DashboardConfig, widget: Widget, section = config.sections.length - 1): DashboardConfig {
  const base = config.sections.length ? config : withSections(config, [{ title: "", widgets: [] }]);
  return inSection(base, Math.max(0, section), (widgets) => [...widgets, widget]);
}

export function updateWidget(config: DashboardConfig, id: string, change: (widget: Widget) => Widget): DashboardConfig {
  return withSections(
    config,
    config.sections.map((s) => ({ ...s, widgets: s.widgets.map((w) => (w.id === id ? change(w) : w)) })),
  );
}

export function removeWidget(config: DashboardConfig, id: string): DashboardConfig {
  return withSections(
    config,
    config.sections.map((s) => ({ ...s, widgets: s.widgets.filter((w) => w.id !== id) })),
  );
}

/** To a place, counted without the widget itself. */
export function moveWidget(config: DashboardConfig, id: string, to: Place): DashboardConfig {
  const widget = widgetsOf(config).find((w) => w.id === id);
  if (!widget || !config.sections[to.section]) return config;
  return inSection(removeWidget(config, id), to.section, (widgets) => {
    const index = Math.max(0, Math.min(widgets.length, to.index));
    return [...widgets.slice(0, index), widget, ...widgets.slice(index)];
  });
}

/** One place earlier or later, on into the section before or after; the same configuration when there is no such place. */
export function stepWidget(config: DashboardConfig, id: string, by: -1 | 1): DashboardConfig {
  const at = placeOf(config, id);
  if (!at) return config;
  const last = config.sections[at.section].widgets.length - 1;
  if (by < 0 && at.index === 0) return at.section === 0 ? config : moveWidget(config, id, { section: at.section - 1, index: config.sections[at.section - 1].widgets.length });
  if (by > 0 && at.index === last) return at.section === config.sections.length - 1 ? config : moveWidget(config, id, { section: at.section + 1, index: 0 });
  return moveWidget(config, id, { section: at.section, index: at.index + by });
}

export function resizeWidget(config: DashboardConfig, id: string, change: (size: WidgetSize) => WidgetSize): DashboardConfig {
  return updateWidget(config, id, (w) => {
    const { w: width, h } = change(sizeOf(w));
    return { ...w, size: { w: Math.max(1, Math.min(MAX_COLUMNS, width)), h: Math.max(1, Math.min(MAX_ROWS, h)) } };
  });
}

export function copyWidget(config: DashboardConfig, id: string): DashboardConfig {
  const at = placeOf(config, id);
  if (!at) return config;
  return inSection(config, at.section, (widgets) => widgets.flatMap((w) => (w.id === id ? [w, { ...w, id: freshId(config) }] : [w])));
}

// --- sections -----------------------------------------------------------------------------------------------------------

export const addSection = (config: DashboardConfig, title: string): DashboardConfig => withSections(config, [...config.sections, { title, widgets: [] }]);

export const renameSection = (config: DashboardConfig, at: number, title: string): DashboardConfig => withSections(config, config.sections.map((s, i) => (i === at ? { ...s, title } : s)));

/** The widgets of a removed section go to the one before it (or after, for the first). */
export function removeSection(config: DashboardConfig, at: number): DashboardConfig {
  const gone = config.sections[at];
  if (!gone) return config;
  const rest = config.sections.filter((_, i) => i !== at);
  if (gone.widgets.length === 0 || rest.length === 0) return withSections(config, rest);
  const to = Math.max(0, at - 1);
  return withSections(
    config,
    rest.map((s, i) => (i !== to ? s : { ...s, widgets: at === 0 ? [...gone.widgets, ...s.widgets] : [...s.widgets, ...gone.widgets] })),
  );
}

export function moveSection(config: DashboardConfig, at: number, by: -1 | 1): DashboardConfig {
  const to = at + by;
  if (!config.sections[at] || !config.sections[to]) return config;
  const sections = [...config.sections];
  [sections[at], sections[to]] = [sections[to], sections[at]];
  return withSections(config, sections);
}

/**
 * How wide each widget is where there are only two columns: a narrow one that would stand alone in its row takes both, so a
 * row of three numbers leaves no hole. (With widgets over several rows the browser fills in by itself.)
 */
export function widthsOnTwo(widgets: readonly Pick<Widget, "size">[]): number[] {
  const sizes = widgets.map(sizeOf);
  const uneven = sizes.some((s) => s.h > 1);
  let column = 0;
  return sizes.map(({ w }, i) => {
    if (w > 1) {
      column = 0;
      return 2;
    }
    const alone = column === 0 && (sizes[i + 1]?.w ?? 2) > 1;
    column = alone ? 0 : 1 - column;
    return alone && !uneven ? 2 : 1;
  });
}

// --- names ----------------------------------------------------------------------------------------------------------------

/** "Listening time by artist": what a question is called when nobody gave it a name (the server says the same). */
export function questionTitle(query: Pick<InsightsQuery, "dataset" | "metrics" | "dimensions"> | null | undefined, datasets: readonly DatasetInfo[]): string {
  const ds = datasets.find((d) => d.key === query?.dataset);
  if (!query || !ds) return "Widget";
  const names = query.metrics.flatMap((key) => ds.metrics.find((m) => m.key === key)?.label ?? []);
  const by = (query.dimensions ?? []).flatMap((key) => ds.dimensions.find((d) => d.key === key)?.label.toLocaleLowerCase() ?? []);
  const title = names.length > 1 ? `${names.slice(0, -1).join(", ")} and ${names.at(-1)}` : (names[0] ?? ds.label);
  return by.length ? `${title} by ${by.join(" and ")}` : title;
}

/** How a text begins, without its marks. */
function beginning(text: string): string {
  const line = text.split("\n").map((l) => l.replace(/^\s*(#{1,6}|[-*]|\d+[.)])\s+/, "").replace(/\[([^\]]+)\]\([^)]*\)/g, "$1").replace(/\*\*|__|`|\*(?=\S)|(?<=\S)\*/g, "").trim()).find(Boolean) ?? "";
  const letters = [...line];
  return letters.length > 60 ? `${letters.slice(0, 59).join("").trimEnd()}…` : line;
}

/** What a widget is called where it isn't seen (lists, names of buttons). A text without a title: how it begins. */
export function widgetTitle(widget: Widget, known: { presets?: readonly WidgetPreset[]; datasets?: readonly DatasetInfo[]; titles?: Readonly<Record<string, string>> }): string {
  if (widget.title.trim()) return widget.title.trim();
  if (widget.preset) return known.presets?.find((p) => p.key === widget.preset)?.title ?? known.titles?.[widget.id] ?? "Widget";
  if (widget.query) return questionTitle(widget.query, known.datasets ?? []);
  if (widget.type === "text") return beginning(widget.options?.text ?? "") || "Text";
  return known.titles?.[widget.id] ?? "From a module";
}

export const sizeText = ({ w, h }: WidgetSize) => `${w} ${w === 1 ? "column" : "columns"} wide, ${h} ${h === 1 ? "row" : "rows"} high`;

// --- one filter over several datasets ----------------------------------------------------------------------------------------

/** A dataset made of the fields of several, to filter a whole page by. `homes`: where each field's values come from. */
export interface PageFields extends DatasetInfo {
  homes: Record<string, DatasetInfo>;
}

export function pageFields(datasetKeys: readonly string[], vocabulary: Pick<InsightsVocabulary, "datasets"> | undefined): PageFields {
  const used = [...new Set(datasetKeys)].flatMap((key) => vocabulary?.datasets.find((d) => d.key === key) ?? []);
  const homes: Record<string, DatasetInfo> = {};
  const fields: FieldInfo[] = [];
  for (const ds of used)
    for (const field of ds.fields) {
      const before = homes[field.key];
      if (!before) {
        homes[field.key] = ds;
        fields.push(field);
      } else if (field.kind === "choice" && field.values.length === 0 && !before.dimensions.some((d) => d.key === field.key) && ds.dimensions.some((d) => d.key === field.key)) homes[field.key] = ds;
    }
  return { key: "", label: "this page", description: "", scope: "personal", listening: false, timeless: used.every((d) => d.timeless), has_items: false, metrics: used[0]?.metrics ?? [], dimensions: [], fields, homes };
}

/** The dataset keys of a page's widgets. */
export function datasetsOf(widgets: readonly Widget[], presets: readonly WidgetPreset[] | undefined): string[] {
  return [...new Set(widgets.flatMap((w) => w.query?.dataset ?? presets?.find((p) => p.key === w.preset)?.query.dataset ?? []))];
}

/** Whether two configurations say the same, whatever order their keys are in. */
export function sameConfig(a: unknown, b: unknown): boolean {
  return stable(a) === stable(b);
}

function stable(value: unknown): string {
  return JSON.stringify(value, (_, v: unknown) =>
    v && typeof v === "object" && !Array.isArray(v)
      ? Object.fromEntries(
          Object.entries(v)
            .filter(([, x]) => x !== null && x !== undefined)
            .sort(([x], [y]) => (x < y ? -1 : 1)),
        )
      : v,
  );
}

/** What a widget asks, without how it is called, sized or explained: two that ask the same share an answer. */
export function askKey(widget: Widget): string {
  const { type, preset, query, filters, period, compare, options } = widget;
  return stable({ type, preset, query, filters, period, compare, metric: options?.metric, module: options?.module });
}

export type { FilterNode };
