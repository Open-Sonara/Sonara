import type { RuleCondition, RuleGroup, RulePeriod, SmartField } from "@/lib/api/types";
import { periodText } from "@/lib/insights/period";
import type { Period } from "@/lib/insights/types";
import { codecName } from "@/lib/library/track-mapping";
import { languageLabel } from "@/lib/metadata/languages";
import { COMPLIANCE_LABELS, TIER_KIND_LABELS } from "@/lib/quality/profiles";
import type { Compliance, TierKind } from "@/lib/quality/types";
import { formatDate } from "@/lib/utils/format";
import { isGroup, opNeedsValue } from "./rules";

export const OP_LABELS: Record<string, string> = {
  eq: "is",
  ne: "is not",
  contains: "contains",
  not_contains: "doesn’t contain",
  gt: "greater than",
  lt: "less than",
  between: "between",
  empty: "is empty",
  not_empty: "is not empty",
  in_last: "in the last … days",
  not_in_last: "not in the last … days",
  before: "before",
  after: "after",
};

/** Plain-language operator label, with wording that fits the field. */
export function opLabel(op: string, field?: Pick<SmartField, "name" | "kind"> & { unit?: string | null }): string {
  if (field?.name === "last_played" || field?.name === "first_played") {
    if (op === "empty") return "never";
    if (op === "not_empty") return "at some point";
  }
  if (field?.unit === "%" && (op === "empty" || op === "not_empty")) return op === "empty" ? "is unknown" : "is known";
  if (field?.kind === "bool" && (op === "empty" || op === "not_empty")) return op === "empty" ? "is unknown" : "is known";
  if (field?.kind === "version" && (op === "empty" || op === "not_empty")) return op === "empty" ? "is none (originals)" : "is any type";
  if (field?.kind === "collection" && (op === "empty" || op === "not_empty")) return op === "empty" ? "is none of yours" : "is any of yours";
  if (field?.kind === "quality_tier" && (op === "empty" || op === "not_empty")) return op === "empty" ? "has no tier" : "has a tier";
  if (field && ["genre", "mood", "language", "tag", "key"].includes(String(field.kind)) && (op === "empty" || op === "not_empty")) {
    return op === "empty" ? "has none" : "has any";
  }
  return OP_LABELS[op] ?? op.replace(/_/g, " ");
}

/** Short operator words for summaries ("in the last 30 days"). */
function opWords(op: string, field?: Pick<SmartField, "name" | "kind" | "unit">): string {
  if (op === "in_last") return "in the last";
  if (op === "not_in_last") return "not in the last";
  return opLabel(op, field);
}

// ---------------------------------------------------------------------------
// Numbers: display units

export type NumberDisplay = "percent" | "duration" | "plain";

export function numberDisplay(field: Pick<SmartField, "name" | "unit">): NumberDisplay {
  if (field.unit === "0-1") return "percent";
  if (field.name === "duration" || field.unit === "seconds") return "duration";
  return "plain";
}

/** "4:05" for 245 seconds. */
export function formatSeconds(total: number): string {
  const s = Math.max(0, Math.round(total));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = String(s % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${sec}` : `${m}:${sec}`;
}

/** "4:05", "1:02:03" or plain seconds → seconds; null when not a duration. */
export function parseDuration(text: string): number | null {
  const t = text.trim();
  if (!t) return null;
  if (/^\d+(\.\d+)?$/.test(t)) return Number(t);
  const parts = t.split(":");
  if (parts.length < 2 || parts.length > 3 || parts.some((p) => !/^\d+$/.test(p))) return null;
  const nums = parts.map(Number);
  if (nums.slice(1).some((n) => n >= 60)) return null;
  return nums.reduce((acc, n) => acc * 60 + n, 0);
}

/** The value as the input shows it: percent for 0–1 estimates, m:ss for durations. */
export function toDisplay(field: Pick<SmartField, "name" | "unit">, value: unknown): string {
  if (typeof value !== "number" || !Number.isFinite(value)) return "";
  const mode = numberDisplay(field);
  if (mode === "percent") return String(Math.round(value * 1000) / 10);
  if (mode === "duration") return formatSeconds(value);
  return String(value);
}

/** Parses the input back to the API value; null for empty/invalid. */
export function fromDisplay(field: Pick<SmartField, "name" | "unit">, text: string): number | null {
  const t = text.trim().replace(",", ".");
  if (!t) return null;
  const mode = numberDisplay(field);
  if (mode === "duration") return parseDuration(t);
  if (!/^-?\d+(\.\d+)?$/.test(t)) return null;
  const n = Number(t);
  return mode === "percent" ? Math.round(n * 10) / 1000 : n;
}

export function unitSuffix(field: Pick<SmartField, "name" | "unit">): string | null {
  const mode = numberDisplay(field);
  if (mode === "percent") return "%";
  if (mode === "duration") return "m:ss";
  if (field.unit === "1-5") return "stars";
  return field.unit && field.unit !== "seconds" ? field.unit : null;
}

/** A number in plain words with its unit ("70%", "4:05", "-9 LUFS", "4 stars"). */
export function formatNumber(field: Pick<SmartField, "name" | "unit">, value: unknown): string {
  if (typeof value !== "number" || !Number.isFinite(value)) return "?";
  const mode = numberDisplay(field);
  if (mode === "percent") return `${Math.round(value * 100)}%`;
  if (mode === "duration") return formatSeconds(value);
  if (field.unit === "1-5") return `${value} star${value === 1 ? "" : "s"}`;
  if (field.unit === "%") return `${value}%`;
  if (field.unit === "Hz") return value >= 1000 ? `${(value / 1000).toLocaleString("en-US")} kHz` : `${value} Hz`;
  return field.unit ? `${value} ${field.unit}` : String(value);
}

// ---------------------------------------------------------------------------
// Musical keys

const CAMELOT: Record<string, string> = {
  "1A": "A♭ minor", "1B": "B major", "2A": "E♭ minor", "2B": "F♯ major", "3A": "B♭ minor", "3B": "D♭ major",
  "4A": "F minor", "4B": "A♭ major", "5A": "C minor", "5B": "E♭ major", "6A": "G minor", "6B": "B♭ major",
  "7A": "D minor", "7B": "F major", "8A": "A minor", "8B": "C major", "9A": "E minor", "9B": "G major",
  "10A": "B minor", "10B": "D major", "11A": "F♯ minor", "11B": "A major", "12A": "D♭ minor", "12B": "E major",
}; // prettier-ignore

/** "8A — A minor" */
export function keyLabel(code: string): string {
  return CAMELOT[code] ? `${code} — ${CAMELOT[code]}` : code;
}

// ---------------------------------------------------------------------------
// Values and summaries

/** Names for reference values (genre, mood, tag, artist, album ids). */
export type Lookup = (kind: string, value: string) => string | undefined;

export function formatValue(field: SmartField | undefined, condition: Pick<RuleCondition, "op" | "value">, lookup?: Lookup, which: "value" | "value2" = "value"): string {
  const value = which === "value" ? condition.value : (condition as RuleCondition).value2;
  if (!field) return String(value ?? "");
  switch (field.kind) {
    case "number":
      return formatNumber(field, value);
    case "date":
      if (condition.op === "in_last" || condition.op === "not_in_last") return `${value} day${value === 1 ? "" : "s"}`;
      return typeof value === "string" && value ? formatDate(value) : "?";
    case "bool":
      return value === true ? "yes" : value === false ? "no" : "?";
    case "key":
      return typeof value === "string" ? keyLabel(value) : "?";
    case "format":
      return typeof value === "string" ? codecName(value) : "?";
    case "language":
      return typeof value === "string" ? languageLabel(value) : "?";
    case "quality_tier":
      return typeof value === "string" ? (TIER_KIND_LABELS[value as TierKind] ?? value).toLowerCase() : "?";
    case "quality_compliance":
      return typeof value === "string" ? (COMPLIANCE_LABELS[value as Compliance] ?? value).toLowerCase() : "?";
    case "genre":
    case "mood":
    case "tag":
    case "version":
    case "artist":
    case "album": {
      const name = typeof value === "string" ? lookup?.(String(field.kind), value) : undefined;
      if (name) return name;
      return { genre: "a genre", mood: "a mood", tag: "a tag", version: "a version type", artist: "a specific artist", album: "a specific album" }[String(field.kind)] ?? "?";
    }
    default:
      return typeof value === "string" ? `“${value}”` : String(value ?? "?");
  }
}

/** "this year", "1 Jan 2026 to 31 Mar 2026" */
export function rulePeriodText(period: RulePeriod): string {
  if ("from" in period) return periodText(period);
  return (periodText(period as Period) ?? period.preset.replace(/_/g, " ")).toLowerCase();
}

export function conditionSummary(fields: Map<string, SmartField>, c: RuleCondition, lookup?: Lookup): string {
  const text = withoutPeriod(fields, c, lookup);
  // "Plays in a period greater than 3 (this year)" says the same twice
  return c.period ? `${text.replace(/ in a period\b/, "")} (${rulePeriodText(c.period)})` : text;
}

function withoutPeriod(fields: Map<string, SmartField>, c: RuleCondition, lookup?: Lookup): string {
  const field = fields.get(c.field);
  const label = field?.label ?? c.field;
  const words = opWords(c.op, field);
  if (!opNeedsValue(c.op)) return `${label} ${words}`;
  if (c.op === "between") return `${label} between ${formatValue(field, c, lookup)} and ${formatValue(field, c, lookup, "value2")}`;
  if (field?.kind === "bool" && c.op === "eq") return c.value === false ? `not ${label.toLowerCase()}` : label;
  return `${label} ${words} ${formatValue(field, c, lookup)}`;
}

/** The rule tree in plain words: "Genre is Rock and (Release year between 1990 and 2000 or Rating greater than 3 stars)". */
export function ruleSummary(tree: RuleGroup, fieldList: SmartField[], lookup?: Lookup): string {
  const fields = new Map(fieldList.map((f) => [f.name, f]));
  const render = (group: RuleGroup, nested: boolean): string => {
    if (group.rules.length === 0) return nested ? "" : "Every track";
    const parts = group.rules.map((node) => (isGroup(node) ? render(node, true) : conditionSummary(fields, node, lookup))).filter(Boolean);
    const joined = parts.join(group.match === "any" ? " or " : " and ");
    return nested && parts.length > 1 ? `(${joined})` : joined;
  };
  const text = render(tree, false);
  return text.charAt(0).toUpperCase() + text.slice(1);
}

export const SORT_LABELS: Record<string, string> = {
  added: "Date added",
  title: "Title",
  artist: "Artist",
  album: "Album",
  year: "Release year",
  release_date: "Release date",
  last_played: "Last played",
  play_count: "Play count",
  plays_in_period: "Plays in the rules’ period",
  rating: "Rating",
  bpm: "BPM",
  energy: "Energy",
  duration: "Duration",
  random: "Random",
};

export function sortLabel(sort: string): string {
  return SORT_LABELS[sort] ?? sort.replace(/_/g, " ");
}

/** "Newest first by date added, up to 100 tracks / 60 minutes" */
export function orderSummary(c: { sort?: string; sort_direction?: string; limit_tracks?: number | null; limit_minutes?: number | null }): string {
  const sort = c.sort ?? "added";
  const order = sort === "random" ? "In random order" : `By ${sortLabel(sort).toLowerCase()}, ${c.sort_direction === "asc" ? "ascending" : "descending"}`;
  const limits = [c.limit_tracks ? `${c.limit_tracks.toLocaleString("en-US")} tracks` : null, c.limit_minutes ? `${c.limit_minutes} minutes` : null].filter(Boolean);
  return limits.length ? `${order}, up to ${limits.join(" and ")}` : order;
}
