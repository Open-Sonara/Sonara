/**
 * Sonara Time Machine (Phase 41), W3: taste evolution (`POST /timemachine/compare`). Two to six periods (the page
 * offers up to four) compared on artists, genres, albums, recordings, version types, listening frequency, artist
 * variety, discovery rate, release decades, languages, moods, audio features and delivered quality. Rates are per
 * **covered day** and shares of plays, each period carries its coverage, differences are labelled measured or
 * estimated and trends inferred. Periods Sonara doesn't cover equally get a prominent warning. Query keys sit under
 * `timeMachineKeys.all` (history changes refresh them).
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { ISODateTime, UUID } from "@/lib/api/types";
import { COVERAGE_STATE_LABELS, isCoverageState } from "./coverage";
import type { Basis } from "./eras";
import { timeMachineKeys } from "./realtime";
import type { Period, PeriodCoverage, TimeMachineItem, TimeMachineWarning } from "./types";

export type Dimension =
  | "artists"
  | "genres"
  | "albums"
  | "recordings"
  | "version_types"
  | "frequency"
  | "artist_diversity"
  | "discovery_rate"
  | "decades"
  | "languages"
  | "moods"
  | "audio_features"
  | "quality";

/** Every dimension in the order the page shows them. */
export const DIMENSIONS: { dimension: Dimension; label: string; description: string }[] = [
  { dimension: "frequency", label: "Listening frequency", description: "Plays and listening time per covered day, and the share of covered days with plays." },
  { dimension: "artists", label: "Artists", description: "Each artist’s share of your plays. A duet counts for both performers." },
  { dimension: "genres", label: "Genres", description: "Each genre’s share of the plays of recordings with a known genre." },
  { dimension: "albums", label: "Albums", description: "Each album’s share of your plays." },
  { dimension: "recordings", label: "Recordings", description: "Each recording’s share of your plays." },
  { dimension: "decades", label: "Release decades", description: "When the music you played was released." },
  { dimension: "version_types", label: "Version types", description: "Originals, live, remixes, nightcore and other versions you played." },
  { dimension: "artist_diversity", label: "Artist variety", description: "How evenly your plays were spread over artists: 0 is one artist, 1 is every artist alike." },
  { dimension: "discovery_rate", label: "Discovery rate", description: "First known listens as a share of plays." },
  { dimension: "languages", label: "Languages", description: "Only languages that are known for a recording." },
  { dimension: "moods", label: "Moods", description: "Estimated from audio analysis." },
  { dimension: "audio_features", label: "Audio features", description: "Tempo, energy, danceability and loudness, estimated from audio analysis." },
  { dimension: "quality", label: "Delivered quality", description: "The quality that was played. Sonara records it from version 1.8.0 on." },
];

export const DIMENSION_LABELS: Record<Dimension, string> = Object.fromEntries(DIMENSIONS.map((d) => [d.dimension, d.label])) as Record<Dimension, string>;

/** The dimensions asked for by default (quick to read and the ones people compare most). */
export const DEFAULT_DIMENSIONS: Dimension[] = ["frequency", "artists", "genres", "decades", "artist_diversity", "discovery_rate", "recordings"];

export const MAX_COMPARED = 4;

export interface PeriodScalars {
  plays_per_day: number | null;
  minutes_per_day: number | null;
  active_share: number | null;
  repeat_share: number | null;
  discovery_rate: number | null;
  intensity: number | null;
  artist_diversity: number | null;
}

export interface ComparedPeriod extends Period {
  coverage: PeriodCoverage;
  totals: {
    events: number;
    plays: number;
    listened_ms: number;
    unknown_duration: number;
    active_days: number;
    recordings: number;
    unmatched_plays: number;
    hidden: number;
    library_plays: number;
    discoveries: number | null;
  };
  scalars: PeriodScalars;
}

export interface ShareValue {
  plays: number;
  share: number;
  per_day: number | null;
}

export interface DistributionItem {
  key: string;
  label: string | null;
  values: ShareValue[];
}

export interface DistributionValues {
  plays: number;
  known: number;
  coverage: number | null;
  diversity: number | null;
  values: number;
}

export interface Difference {
  from: number;
  to: number;
  basis: Basis;
  distance?: number | null;
  rising?: { key: string; change: number }[];
  falling?: { key: string; change: number }[];
  change?: number | null;
  ratio?: number | null;
  [feature: string]: unknown;
}

export interface Trend {
  key: string;
  direction: "rising" | "falling";
  basis: "inferred";
}

export interface DistributionComparison {
  dimension: Dimension;
  kind: "distribution";
  basis: Basis;
  values: DistributionValues[];
  items: DistributionItem[];
  differences: Difference[];
  trends: Trend[];
}

export interface ScalarComparison {
  dimension: Dimension;
  kind: "scalar";
  basis: Basis;
  values: Record<string, number | null>[];
  items: never[];
  differences: Difference[];
  trends: Trend[];
}

export interface FeaturesComparison {
  dimension: "audio_features";
  kind: "features";
  basis: Basis;
  values: { basis: Basis; bpm: number | null; energy: number | null; danceability: number | null; loudness_lufs: number | null; plays: number; known: number; coverage: number | null }[];
  items: never[];
  differences: Difference[];
  trends: Trend[];
}

export interface RecordingsComparison {
  dimension: "recordings";
  kind: "recordings";
  basis: Basis;
  values: { plays: number; recordings: number; hidden: number }[];
  items: (TimeMachineItem & { values: ShareValue[] })[];
  differences: Difference[];
  trends: Trend[];
}

export type DimensionComparison = DistributionComparison | ScalarComparison | FeaturesComparison | RecordingsComparison;

/** `POST /timemachine/compare`. `id` is the share subject `comparison`. */
export interface Comparison {
  id: UUID;
  cached: boolean;
  computed_at: ISODateTime;
  expires_at: ISODateTime;
  tz: string;
  data_version: number;
  algorithm_version: number;
  periods: ComparedPeriod[];
  dimensions: Partial<Record<Dimension, DimensionComparison>>;
  basis_labels: Record<string, string>;
  warnings: TimeMachineWarning[];
}

export const compareKeys = {
  compare: (periods: readonly string[], dimensions: readonly Dimension[]) => [...timeMachineKeys.all, "compare", periods.join(","), [...dimensions].sort().join(",")] as const,
};

export const compareApi = {
  compare: (periods: string[], dimensions?: Dimension[], top = 10) => api.post<Comparison>("/timemachine/compare", { periods, ...(dimensions?.length ? { dimensions } : {}), top }),
};

/** "Now": the last 12 months, as the compare route reads it. */
export const NOW_SPEC = "now";

// --- coverage -------------------------------------------------------------------------------------------------------

/** The share of a period's days that some source of the history covers (null when unknown). */
export function coveredShare(period: Pick<ComparedPeriod, "coverage" | "days">): number | null {
  const days = period.coverage?.days ?? period.days;
  const covered = period.coverage?.covered_days;
  if (typeof covered !== "number" || !days) return null;
  return Math.min(1, covered / days);
}

/**
 * Whether the periods are covered unequally enough to warn: a coverage state that differs between them, a period
 * that isn't fully covered, or covered shares more than 10 points apart. The sentence names each period's cover.
 */
export function unequalCoverage(periods: readonly ComparedPeriod[]): string | null {
  if (periods.length < 2) return null;
  const shares = periods.map(coveredShare);
  const states = periods.map((p) => p.coverage?.state);
  const known = shares.filter((s): s is number => s !== null);
  const spread = known.length ? Math.max(...known) - Math.min(...known) : 0;
  const mixed = new Set(states).size > 1;
  const short = states.some((s) => s && s !== "sufficient");
  if (!mixed && !short && spread <= 0.1) return null;
  const parts = periods.map((p, i) => {
    const share = shares[i];
    const state = isCoverageState(states[i]) ? COVERAGE_STATE_LABELS[states[i]].toLowerCase() : "unknown";
    const days = p.coverage ? `${p.coverage.covered_days.toLocaleString("en-US")} of ${p.coverage.days.toLocaleString("en-US")} days` : null;
    return `${p.label}: ${state}${days ? `, ${days}` : ""}${share !== null && share < 1 && !days ? `, ${Math.round(share * 100)}% of days` : ""}`;
  });
  return `Sonara’s history doesn’t cover these periods equally (${parts.join("; ")}). Rates are per covered day, but differences may come from missing data rather than from your listening.`;
}

// --- values ---------------------------------------------------------------------------------------------------------

/** A number with up to `digits` decimals ("2.4"); "—" when unknown. */
export function decimal(value: number | null | undefined, digits = 1): string {
  if (typeof value !== "number" || !Number.isFinite(value)) return "—";
  return value.toLocaleString("en-US", { maximumFractionDigits: digits, minimumFractionDigits: 0 });
}

/** "+4 points", "−2 points" for a change of shares (0–1). */
export function pointsChange(change: number | null | undefined): string {
  if (typeof change !== "number" || !Number.isFinite(change)) return "—";
  const points = Math.round(change * 1000) / 10;
  if (points === 0) return "no change";
  return `${points > 0 ? "+" : "−"}${Math.abs(points).toLocaleString("en-US")} points`;
}

/** "×1.5", "×0.8" for a ratio; "—" when unknown. */
export function ratioText(ratio: number | null | undefined): string {
  if (typeof ratio !== "number" || !Number.isFinite(ratio)) return "—";
  return `×${ratio.toLocaleString("en-US", { maximumFractionDigits: 2 })}`;
}

/** A distribution item's label (the key when the server has no name for it). */
export function itemLabel(item: { key: string; label: string | null }): string {
  if (item.label) return item.label;
  if (item.key === "none") return "No version type";
  return item.key;
}

/** Scalar rows the page shows, per scalar dimension: label, value field, formatter. */
export const SCALAR_ROWS: Record<"frequency" | "artist_diversity" | "discovery_rate", { field: string; label: string; format: (v: number | null) => string }[]> = {
  frequency: [
    { field: "plays_per_day", label: "Plays per covered day", format: (v) => decimal(v, 1) },
    { field: "minutes_per_day", label: "Minutes per covered day", format: (v) => decimal(v, 0) },
    { field: "active_share", label: "Covered days with plays", format: (v) => (v === null ? "—" : `${Math.round(v * 100)}%`) },
    { field: "unknown_duration", label: "Plays without a known length", format: (v) => decimal(v, 0) },
  ],
  artist_diversity: [{ field: "artist_diversity", label: "Artist variety (0–1)", format: (v) => decimal(v, 2) }],
  discovery_rate: [
    { field: "discovery_rate", label: "First known listens per play", format: (v) => (v === null ? "—" : `${(v * 100).toFixed(1)}%`) },
    { field: "discoveries", label: "First known listens", format: (v) => decimal(v, 0) },
  ],
};

export const FEATURE_ROWS: { field: "bpm" | "energy" | "danceability" | "loudness_lufs"; label: string; format: (v: number | null) => string }[] = [
  { field: "bpm", label: "Tempo (BPM)", format: (v) => decimal(v, 0) },
  { field: "energy", label: "Energy (0–1)", format: (v) => decimal(v, 2) },
  { field: "danceability", label: "Danceability (0–1)", format: (v) => decimal(v, 2) },
  { field: "loudness_lufs", label: "Loudness (LUFS)", format: (v) => decimal(v, 1) },
];

/** "Rising across the periods" / "Falling across the periods". */
export function trendText(direction: Trend["direction"]): string {
  return direction === "rising" ? "Rising across the periods" : "Falling across the periods";
}

/** The `--chart-*` token per compared period, in an order whose neighbours stay apart for colour-blind readers. */
export const PERIOD_TOKENS = ["--chart-3", "--chart-1", "--chart-4", "--chart-2"] as const;

/** The CSS colour of the period at `index`: its chart token, a step darker in the dark theme (`--chart-mix`). */
export function periodColor(index: number): string {
  const token = PERIOD_TOKENS[index % PERIOD_TOKENS.length];
  return `color-mix(in oklab, var(${token}) var(--chart-mix, 100%), black)`;
}

// --- the page's address ---------------------------------------------------------------------------------------------

/** The periods of `?periods=` (comma-separated specs or `now`), at most four; empty when there aren't two. */
export function periodsFromParam(param: string | null | undefined): string[] {
  const specs = (param ?? "")
    .split(",")
    .map((s) => s.trim())
    .filter((s) => s && s.length <= 120 && /^[a-z-]+(:[A-Za-z0-9.:_-]+)?$/.test(s))
    .slice(0, MAX_COMPARED);
  return specs.length >= 2 ? specs : [];
}

/** The dimensions of `?dimensions=`, in the page's order; the defaults when there are none. */
export function dimensionsFromParam(param: string | null | undefined): Dimension[] {
  const asked = new Set((param ?? "").split(",").map((s) => s.trim()));
  const known = DIMENSIONS.map((d) => d.dimension).filter((d) => asked.has(d));
  return known.length ? known : [...DEFAULT_DIMENSIONS];
}

/** "From 2019 to Now: more Synthwave (+12 points), less Rock (−8 points). Measured." for a distribution difference. */
export function differenceText(diff: Difference, labels: readonly string[], names: ReadonlyMap<string, string>): string | null {
  const from = labels[diff.from] ?? `Period ${diff.from + 1}`;
  const to = labels[diff.to] ?? `Period ${diff.to + 1}`;
  const basis = diff.basis === "estimated" ? "Estimated." : "Measured.";
  const name = (key: string) => names.get(key) ?? (key === "none" ? "No version type" : key);
  if (diff.rising || diff.falling) {
    const up = (diff.rising ?? []).slice(0, 3).map((r) => `${name(r.key)} (${pointsChange(r.change)})`);
    const down = (diff.falling ?? []).slice(0, 3).map((r) => `${name(r.key)} (${pointsChange(r.change)})`);
    const parts = [up.length ? `more ${up.join(", ")}` : null, down.length ? `less ${down.join(", ")}` : null].filter(Boolean);
    if (!parts.length) return `From ${from} to ${to}: about the same. ${basis}`;
    return `From ${from} to ${to}: ${parts.join("; ")}. ${basis}`;
  }
  if (typeof diff.change === "number" || typeof diff.ratio === "number") {
    const ratio = typeof diff.ratio === "number" ? ` (${ratioText(diff.ratio)})` : "";
    return `From ${from} to ${to}: ${diff.change !== null && diff.change !== undefined ? `${diff.change > 0 ? "+" : diff.change < 0 ? "−" : ""}${decimal(Math.abs(diff.change), 2)}` : "a change"}${ratio}. ${basis}`;
  }
  return null;
}
