/**
 * Sonara Visualizer (Phase 44), U2: what the presets gallery works out from the server's answers, without React: the small
 * marks of a card, who a preset is by, filters and sorting (also in the address), and the sections of the first view.
 * Categories, layers and presets come from the server and the catalog, never from a list here, so presets that arrive with
 * a newer Sonara are sorted in by themselves.
 * Not desktop-synced; no `next/*` imports.
 */
import type { Tone } from "@/components/ui/tone-badge";
import type { Flashing, Motion, PresetRef, VizCategory } from "../types";
import type { GalleryPreset } from "./types";

// --- words ------------------------------------------------------------------------------------------------------------------

export const MOTION_WORDS: Record<Motion, string> = { still: "Still", low: "Calm", medium: "Lively", high: "Fast" };
export const MOTION_SENTENCES: Record<Motion, string> = {
  still: "It doesn’t move: a still picture.",
  low: "It moves slowly and calmly.",
  medium: "It moves with the music, lively but not hectic.",
  high: "It moves fast and much.",
};
export const FLASHING_WORDS: Record<Flashing, string> = { none: "Doesn’t flash", mild: "May flash a little", strong: "Flashes strongly" };
export const FLASHING_SENTENCES: Record<Flashing, string> = {
  none: "It doesn’t flash.",
  mild: "Parts of it may flash a little with the beat. The flash limit holds it back.",
  strong: "It flashes strongly. Rules, rotations and other screens never start it on a device where strong effects weren’t allowed.",
};

const MOTIONS: readonly Motion[] = ["still", "low", "medium", "high"];
const FLASHINGS: readonly Flashing[] = ["none", "mild", "strong"];

/** 100 is what the profile Balanced allows at 1080p. */
export const HEAVY_COST = 60;
export const LIGHT_COST = 30;

export type Weight = "light" | "medium" | "heavy";

export function weightOf(preset: Pick<GalleryPreset, "requirements">): Weight {
  const cost = preset.requirements.cost ?? 0;
  return cost >= HEAVY_COST ? "heavy" : cost <= LIGHT_COST ? "light" : "medium";
}

export const WEIGHT_SENTENCES: Record<Weight, string> = {
  light: "Light to draw: good for phones and on battery.",
  medium: "Asks a fair share of the graphics card.",
  heavy: "Heavy to draw: on a weaker device it lowers its quality by itself.",
};

/** It draws only with WebGL 2 (no lighter version for other browsers). */
export function needsWebgl(preset: Pick<GalleryPreset, "requirements">): boolean {
  const backends = preset.requirements.backends;
  return Boolean(backends?.length) && !backends!.some((b) => b === "canvas2d" || b === "lite");
}

export interface Mark {
  key: "motion" | "flashing" | "heavy" | "webgl";
  label: string;
  tone: Tone;
}

/** The small honest marks of a card: how it moves, whether it may flash, whether it's heavy, whether it needs WebGL. */
export function presetMarks(preset: Pick<GalleryPreset, "motion" | "flashing" | "requirements">): Mark[] {
  const marks: Mark[] = [{ key: "motion", label: MOTION_WORDS[preset.motion], tone: "neutral" }];
  if (preset.flashing !== "none") marks.push({ key: "flashing", label: FLASHING_WORDS[preset.flashing], tone: preset.flashing === "strong" ? "bad" : "warning" });
  if (weightOf(preset) === "heavy") marks.push({ key: "heavy", label: "Heavy", tone: "neutral" });
  if (needsWebgl(preset)) marks.push({ key: "webgl", label: "Needs WebGL", tone: "neutral" });
  return marks;
}

/** Who a preset is by, in a few words. */
export function presetByline(preset: Pick<GalleryPreset, "origin" | "mine" | "author" | "shared_by" | "visibility">): string {
  if (preset.origin === "builtin") return "By Sonara";
  if (preset.origin === "module") return preset.shared_by ? `From ${preset.shared_by}` : "From a module";
  if (!preset.mine) return preset.shared_by ? `Shared by ${preset.shared_by}` : "Shared here";
  const by = preset.author ? `By ${preset.author}` : "Yours";
  return preset.visibility === "server" ? `${by} · shared here` : by;
}

// --- what a preset shows ----------------------------------------------------------------------------------------------------

/** Kinds of layers a person may look for (`requirements.groups`). */
export const SHOWS = ["artwork", "video", "text"] as const;
export type Shows = (typeof SHOWS)[number];
export const SHOWS_LABELS: Record<Shows, string> = { artwork: "The cover", video: "The music video", text: "Words: lyrics or the title" };

export function shows(preset: Pick<GalleryPreset, "requirements">, what: Shows): boolean {
  return preset.requirements.groups?.includes(what) ?? false;
}

// --- filters and sorting ----------------------------------------------------------------------------------------------------

export const GALLERY_SECTIONS = ["recent", "favorites", "mine", "shared"] as const;
export type GallerySection = (typeof GALLERY_SECTIONS)[number];
export const SECTION_TITLES: Record<GallerySection, string> = { recent: "Continue with", favorites: "Favorites", mine: "Yours", shared: "Shared here" };

export const SORTS = ["recommended", "name", "recent", "calm", "light", "newest"] as const;
export type GallerySort = (typeof SORTS)[number];
export const SORT_LABELS: Record<GallerySort, string> = {
  recommended: "Sonara’s order",
  name: "Name",
  recent: "Used last",
  calm: "Calmest first",
  light: "Lightest first",
  newest: "Newest",
};

export interface GalleryFilters {
  q: string;
  category: string | null;
  /** At most this much. */
  motion: Motion | null;
  /** At most this much: `none` keeps only what doesn't flash. */
  flashing: Flashing | null;
  /** Only presets that are light to draw. */
  light: boolean;
  /** Presets that show all of these. */
  shows: Shows[];
  section: GallerySection | null;
  sort: GallerySort;
}

export const NO_FILTERS: GalleryFilters = { q: "", category: null, motion: null, flashing: null, light: false, shows: [], section: null, sort: "recommended" };

/** Whether anything narrows the list (then the page shows one grid of results instead of the sections). */
export function filtering(filters: GalleryFilters): boolean {
  return Boolean(filters.q.trim() || filters.category || filters.motion || filters.flashing || filters.light || filters.shows.length || filters.section);
}

/** How many filters are set besides the search and the section (for the "Filters" button). */
export function filterCount(filters: GalleryFilters): number {
  return [filters.category, filters.motion, filters.flashing, filters.light || null].filter(Boolean).length + filters.shows.length;
}

const pick = <T extends string>(value: string | null, allowed: readonly T[]): T | null => (value && (allowed as readonly string[]).includes(value) ? (value as T) : null);

/** Filters from the address (`?q=&category=&motion=&flashing=&light=1&shows=artwork,video&show=favorites&sort=`). */
export function readFilters(params: Pick<URLSearchParams, "get">): GalleryFilters {
  const category = params.get("category");
  return {
    q: (params.get("q") ?? "").slice(0, 100),
    category: category && /^[a-z0-9_-]{1,40}$/.test(category) ? category : null,
    motion: pick(params.get("motion"), MOTIONS),
    flashing: pick(params.get("flashing"), FLASHINGS),
    light: params.get("light") === "1",
    shows: (params.get("shows") ?? "").split(",").filter((s): s is Shows => (SHOWS as readonly string[]).includes(s)),
    section: pick(params.get("show"), GALLERY_SECTIONS),
    sort: pick(params.get("sort"), SORTS) ?? "recommended",
  };
}

/** The address of these filters; what is at its default is left out. Other parameters (`preset`) are kept. */
export function filterSearch(filters: GalleryFilters, keep?: URLSearchParams): string {
  const params = new URLSearchParams();
  const preset = keep?.get("preset");
  if (preset) params.set("preset", preset);
  if (filters.q.trim()) params.set("q", filters.q);
  if (filters.category) params.set("category", filters.category);
  if (filters.motion) params.set("motion", filters.motion);
  if (filters.flashing) params.set("flashing", filters.flashing);
  if (filters.light) params.set("light", "1");
  if (filters.shows.length) params.set("shows", filters.shows.join(","));
  if (filters.section) params.set("show", filters.section);
  if (filters.sort !== "recommended") params.set("sort", filters.sort);
  const text = params.toString();
  return text ? `?${text}` : "";
}

const fold = (text: string) => text.normalize("NFKD").replace(/\p{M}/gu, "").toLowerCase();

export function inSection(preset: GalleryPreset, section: GallerySection): boolean {
  switch (section) {
    case "recent":
      return preset.marks.last_used_at !== null;
    case "favorites":
      return preset.marks.favorite;
    case "mine":
      return preset.mine;
    case "shared":
      return !preset.mine && preset.origin !== "builtin" && preset.origin !== "module";
  }
}

/** Whether a preset passes the filters. `categoryLabel` lets the search find "3D" for the category `space`. */
export function matches(preset: GalleryPreset, filters: GalleryFilters, categoryLabel: (id: string) => string = (id) => id): boolean {
  if (filters.category && preset.category !== filters.category) return false;
  if (filters.motion && MOTIONS.indexOf(preset.motion) > MOTIONS.indexOf(filters.motion)) return false;
  if (filters.flashing && FLASHINGS.indexOf(preset.flashing) > FLASHINGS.indexOf(filters.flashing)) return false;
  if (filters.light && weightOf(preset) !== "light") return false;
  if (filters.shows.some((what) => !shows(preset, what))) return false;
  if (filters.section && !inSection(preset, filters.section)) return false;
  const words = fold(filters.q).split(/\s+/).filter(Boolean);
  if (!words.length) return true;
  const text = fold([preset.name, preset.description, preset.author, preset.shared_by ?? "", categoryLabel(preset.category), ...preset.tags].join(" "));
  return words.every((word) => text.includes(word));
}

const time = (value: string | null) => (value ? Date.parse(value) || 0 : 0);

/** The presets in the chosen order; `recommended` keeps the server's (built-in ones first, then the changed last). */
export function sorted(presets: readonly GalleryPreset[], sort: GallerySort): GalleryPreset[] {
  const list = [...presets];
  const byName = (a: GalleryPreset, b: GalleryPreset) => a.name.localeCompare(b.name, undefined, { sensitivity: "base" });
  switch (sort) {
    case "name":
      return list.sort(byName);
    case "recent":
      return list.sort((a, b) => time(b.marks.last_used_at) - time(a.marks.last_used_at) || byName(a, b));
    case "calm":
      return list.sort((a, b) => MOTIONS.indexOf(a.motion) - MOTIONS.indexOf(b.motion) || FLASHINGS.indexOf(a.flashing) - FLASHINGS.indexOf(b.flashing) || byName(a, b));
    case "light":
      return list.sort((a, b) => (a.requirements.cost ?? 0) - (b.requirements.cost ?? 0) || byName(a, b));
    case "newest":
      return list.sort((a, b) => time(b.created_at) - time(a.created_at) || byName(a, b));
    default:
      return list;
  }
}

// --- the first view ---------------------------------------------------------------------------------------------------------

export interface Shelf {
  key: string;
  title: string;
  description?: string;
  presets: GalleryPreset[];
  /** The filters of "Show all". */
  all: Partial<GalleryFilters>;
}

/** How many a row shows before "Show all". */
export const SHELF_SIZE = 12;

/** The rows of the first view, in order: what was used last, favorites, the person's own, what others share here. Empty rows are left out. */
export function shelves(presets: readonly GalleryPreset[]): Shelf[] {
  const rows: Shelf[] = [];
  const recent = sorted(presets.filter((p) => inSection(p, "recent")), "recent");
  if (recent.length) rows.push({ key: "recent", title: SECTION_TITLES.recent, presets: recent, all: { section: "recent", sort: "recent" } });
  for (const section of ["favorites", "mine", "shared"] as const) {
    const found = presets.filter((p) => inSection(p, section));
    if (found.length) rows.push({ key: section, title: SECTION_TITLES[section], presets: found, all: { section } });
  }
  return rows;
}

export interface KindCount {
  id: string;
  label: string;
  description: string;
  count: number;
}

/** The kinds the presets are of, in the server's order, with how many each; a kind this server doesn't name keeps its id. */
export function kinds(presets: readonly GalleryPreset[], categories: readonly VizCategory[]): KindCount[] {
  const counts = new Map<string, number>();
  for (const p of presets) counts.set(p.category, (counts.get(p.category) ?? 0) + 1);
  const known = categories.filter((c) => counts.has(c.id)).map((c) => ({ ...c, count: counts.get(c.id)! }));
  const other = [...counts.keys()].filter((id) => !categories.some((c) => c.id === id)).map((id) => ({ id, label: id, description: "", count: counts.get(id)! }));
  return [...known, ...other];
}

/** The categories switched off in the settings that the list leaves out, by name. */
export function hiddenCategories(disabled: readonly string[], categories: readonly VizCategory[]): string[] {
  return categories.filter((c) => disabled.includes(c.id)).map((c) => c.label);
}

/** Whether a reference names one of the presets in a list. */
export function findPreset(presets: readonly GalleryPreset[], ref: PresetRef | null): GalleryPreset | null {
  return ref ? (presets.find((p) => p.ref === ref) ?? null) : null;
}
