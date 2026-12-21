/**
 * Sonara Insights (Phase 43): what is behind a number of the pages about the library and the server. A row's `drill` is a
 * filter; `/insights/<page>/details?of=<set>&filter=…&by=…` shows what it leads to: the same measures of just that, split
 * by something else, and its tracks where there are any. It is all in the address, so it can be reloaded, shared and left
 * with the back button. A set says which measures go together and by what they can be split (the server refuses the rest).
 * Not desktop-synced; no `next/*` imports.
 */
import { fieldsOf, filterText, isCondition, partsOf } from "../filters";
import { type AddressReader, grainFor, keepPeriod } from "../period";
import type { FilterNode, Grain } from "../types";

export type DetailsHome = "library" | "quality" | "storage" | "bandwidth" | "costs" | "acquisition" | "automation" | "server" | "devices";

export interface DetailSet {
  /** The pages it belongs to; the first is where its links lead. */
  homes: readonly DetailsHome[];
  dataset: string;
  label: string;
  /** At most six, the main one first. */
  metrics: readonly string[];
  /** What it can be split by, besides time. */
  by: readonly string[];
  /** Whether it can be split by days, weeks and months. */
  time: boolean;
  /** Takes no period. */
  timeless?: boolean;
  /** Measures that aren't known by some groupings. */
  without?: Readonly<Record<string, readonly string[]>>;
  /** Going up is good news, or bad news; left out: neither. */
  good?: Readonly<Record<string, "up" | "down">>;
}

const PLACES = ["category", "location", "provider", "backend"] as const;
const FORMATS = ["codec", "container", "lossless", "bitrate", "sample_rate", "bit_depth", "channels", "file_size"] as const;

export const DETAIL_SETS = {
  library: {
    homes: ["library", "quality"],
    dataset: "library",
    label: "Tracks",
    metrics: ["tracks", "size", "duration_ms"],
    by: [...FORMATS, "compliance", "tier", "authenticity", "genre", "decade", "artist", "album", "folder"],
    time: false,
    timeless: true,
  },
  files: { homes: ["quality"], dataset: "files", label: "Files", metrics: ["files", "size", "duration_ms"], by: [...FORMATS, "folder"], time: false, timeless: true },
  growth: { homes: ["library"], dataset: "growth", label: "Added tracks", metrics: ["added", "still_here"], by: [], time: true },
  storage: { homes: ["storage"], dataset: "storage", label: "Stored now", metrics: ["bytes", "files"], by: PLACES, time: false, timeless: true },
  storage_growth: { homes: ["storage"], dataset: "storage_days", label: "Growth", metrics: ["growth_bytes", "bytes"], by: PLACES, time: true },
  traffic: {
    homes: ["bandwidth"],
    dataset: "traffic",
    label: "Data sent",
    metrics: ["bytes", "counted_bytes", "estimated_bytes", "requests", "links"],
    by: ["delivery", "person", "device", "media", "purpose", "network", "location", "provider", "backend"],
    time: true,
  },
  lookups: { homes: ["bandwidth"], dataset: "costs", label: "Cache", metrics: ["cache_hit_rate", "cache_hits", "cache_misses"], by: ["location", "provider", "backend"], time: true },
  playback: {
    homes: ["bandwidth", "server"],
    dataset: "server",
    label: "Starting and interruptions",
    metrics: ["starts", "start_time", "stalls", "stalls_per_100", "errors", "errors_per_100"],
    by: ["client", "delivery", "network"],
    time: true,
    without: { network: ["errors", "errors_per_100"] },
    good: { start_time: "down", stalls: "down", stalls_per_100: "down", errors: "down", errors_per_100: "down" },
  },
  playback_errors: { homes: ["bandwidth", "server"], dataset: "server", label: "Errors while playing", metrics: ["errors"], by: ["error", "client", "delivery"], time: true, good: { errors: "down" } },
  requests: { homes: ["bandwidth", "server"], dataset: "server", label: "Stream requests", metrics: ["stream_requests", "range_requests"], by: ["media", "delivery"], time: true },
  cost: { homes: ["costs"], dataset: "costs", label: "Estimated cost", metrics: ["cost"], by: ["category", "provider", "location", "backend"], time: true },
  provider_usage: {
    homes: ["costs"],
    dataset: "costs",
    label: "Use of providers",
    metrics: ["uploaded_bytes", "downloaded_bytes", "write_requests", "read_requests", "list_requests", "background_requests"],
    by: ["provider", "location", "backend"],
    time: true,
  },
  downloads: {
    homes: ["acquisition"],
    dataset: "acquisition",
    label: "Downloads",
    metrics: ["completed", "failed", "success_rate", "average_time", "received_bytes", "retries"],
    by: ["provider", "origin", "media", "module", "failure", "quality", "codec"],
    time: true,
    without: { quality: ["failed", "success_rate", "retries"], codec: ["failed", "success_rate", "retries"], failure: ["completed", "success_rate", "average_time", "received_bytes"] },
    good: { success_rate: "up", failed: "down", retries: "down" },
  },
  runs: {
    homes: ["automation"],
    dataset: "flow",
    label: "Runs",
    metrics: ["runs", "failures", "success_rate", "average_time", "partial", "skipped"],
    by: ["workflow", "trigger"],
    time: true,
    good: { success_rate: "up", failures: "down" },
  },
  steps: {
    homes: ["automation"],
    dataset: "flow_steps",
    label: "Steps",
    metrics: ["steps", "failed_steps", "failure_rate", "step_time", "retries"],
    by: ["node", "error"],
    time: true,
    without: { error: ["steps", "failure_rate", "step_time", "retries"] },
    good: { failed_steps: "down", failure_rate: "down", retries: "down" },
  },
  streams: { homes: ["server"], dataset: "server", label: "Streams at the same time", metrics: ["streams_average", "streams_peak"], by: ["scope"], time: true },
  conversions: {
    homes: ["server"],
    dataset: "server",
    label: "Conversions",
    metrics: ["transcodes", "transcode_failures", "transcode_success_rate", "transcode_time", "transcode_hits", "transcode_hit_rate"],
    by: ["codec", "conversion"],
    time: true,
    good: { transcode_failures: "down", transcode_success_rate: "up" },
  },
  tasks: {
    homes: ["server"],
    dataset: "server",
    label: "Background tasks",
    metrics: ["tasks", "task_failures", "task_success_rate", "task_time", "task_retries"],
    by: ["task"],
    time: true,
    good: { task_failures: "down", task_success_rate: "up", task_retries: "down" },
  },
  visualizer: {
    homes: ["server"],
    dataset: "server",
    label: "Visualizer",
    metrics: ["visualizer_starts", "visualizer_errors", "visualizer_stops", "visualizer_lost", "visualizer_fallbacks", "visualizer_problems_per_100"],
    by: ["client", "drawing"],
    time: true,
    good: { visualizer_errors: "down", visualizer_stops: "down", visualizer_lost: "down", visualizer_fallbacks: "down", visualizer_problems_per_100: "down" },
  },
  queues: { homes: ["server"], dataset: "server", label: "Queues", metrics: ["queue_average", "queue_peak"], by: ["queue"], time: true },
  device_plays: {
    homes: ["devices"],
    dataset: "devices",
    label: "What you played",
    metrics: ["listened_ms", "plays", "completed", "skips", "converted_plays"],
    by: ["device", "type", "group", "quality", "source", "network"],
    time: true,
  },
  device_traffic: { homes: ["devices"], dataset: "device_traffic", label: "Data sent to your devices", metrics: ["bytes", "converted_share", "remote_share"], by: ["device", "type", "group", "media", "purpose", "network"], time: true },
} as const satisfies Record<string, DetailSet>;

export type DetailSetId = keyof typeof DETAIL_SETS;

export function detailSet(id: string | null | undefined, home: DetailsHome): (DetailSet & { id: DetailSetId }) | null {
  if (!id || !Object.prototype.hasOwnProperty.call(DETAIL_SETS, id)) return null;
  const set: DetailSet = DETAIL_SETS[id as DetailSetId];
  return set.homes.includes(home) ? { ...set, id: id as DetailSetId } : null;
}

/** What a set can still be split by: everything the filter doesn't hold fast, the first one unless the address says so. */
export function splitsOf(set: DetailSet, filter: FilterNode | null): string[] {
  const held = filter ? fieldsOf(filter) : new Set<string>();
  const things = set.by.filter((d) => !held.has(d));
  return set.time && !held.has("day") ? [...things, TIME] : things;
}

/** `by=time`: days, weeks or months, whatever suits the period. */
export const TIME = "time";

/** Shorter than the step a filter holds fast: a month isn't known to be part of a week. */
const WITHIN: Readonly<Record<string, Grain>> = { week: "day", month: "day", quarter: "week", year: "month" };

export function timeStep(days: number, filter: FilterNode | null = null): Grain {
  const held = filter ? [...fieldsOf(filter)].find((f) => f in WITHIN) : undefined;
  if (held) return WITHIN[held];
  const grain = grainFor(days);
  return grain === "day" || grain === "week" ? grain : "month";
}

/** The measures that are known by this grouping and under this filter. */
export function metricsFor(set: DetailSet, by: string | null, filter: FilterNode | null): string[] {
  const about = [...(by ? [by] : []), ...(filter ? fieldsOf(filter) : [])];
  const left = set.metrics.filter((m) => !about.some((a) => set.without?.[a]?.includes(m)));
  return left.length ? left : [...set.metrics.slice(0, 1)];
}

/**
 * Where a number leads. null: there is nothing more to see (no filter), or it doesn't fit into an address. `address`: the
 * page it's on, whose period and comparison go along.
 */
export function detailsHref(of: DetailSetId, filter: unknown, address: AddressReader, options: { home?: DetailsHome; by?: string; all?: boolean } = {}): string | null {
  const set: DetailSet = DETAIL_SETS[of];
  const node = (filter ?? null) as FilterNode | null;
  if (!node && !options.all) return null;
  const params = new URLSearchParams({ of });
  if (node) {
    const text = filterText(node);
    if (!text) return null;
    params.set("filter", text);
  }
  if (options.by) params.set("by", options.by);
  if (!set.timeless) for (const [name, value] of new URLSearchParams(keepPeriod(address))) params.set(name, value);
  return `/insights/${options.home ?? set.homes[0]}/details?${params.toString()}`;
}

const THINGS: Readonly<Record<string, { name: string; href: (id: string) => string }>> = {
  workflow: { name: "workflow", href: (id) => `/flow/${id}` },
  artist: { name: "artist", href: (id) => `/artists/${id}` },
  album: { name: "album", href: (id) => `/albums/${id}` },
  genre: { name: "genre", href: (id) => `/genres/${id}` },
};

/** The page of the one thing these numbers are about, if they are about one that has a page for whoever sees them. */
export function thingOf(filter: FilterNode | null): { name: string; href: string } | null {
  for (const part of partsOf(filter)) {
    if (!isCondition(part) || part.op !== "eq" || typeof part.value !== "string") continue;
    const thing = Object.prototype.hasOwnProperty.call(THINGS, part.field) ? THINGS[part.field] : null;
    if (thing) return { name: thing.name, href: thing.href(encodeURIComponent(part.value)) };
  }
  return null;
}

/** The list of a check, with what can be done about it. */
export function checkHref(check: string, home: "library" | "quality" = "library"): string {
  return `/insights/${home}/tracks?check=${encodeURIComponent(check)}`;
}

/** The library's page is three: what there is, what is missing, what is heard. */
export const LIBRARY_TABS = {
  contents: { href: "/insights/library", label: "Contents" },
  completeness: { href: "/insights/library/completeness", label: "Completeness" },
  played: { href: "/insights/library/played", label: "What you play" },
} as const;
export type LibraryTab = keyof typeof LIBRARY_TABS;
