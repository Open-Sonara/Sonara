/**
 * Sonara Insights (Phase 43): the period and the comparison in the address, so a page can be shared, reloaded and left with
 * the back button: `?period=last_30`, `?period=year:2015` (a Time Machine period) or `?from=2026-01-01&to=2026-01-31`, and
 * `?compare=previous`. Which days a period has is the server's business (it knows the person's time zone and week).
 * Not desktop-synced; no `next/*` imports.
 */
import { formatDay, monthName, parsePeriodKey, type PeriodChoice } from "@/lib/stats/stats";
import type { CompareTo, Grain, Period, Preset } from "./types";

/** The presets in the order of the list, in groups, with the server's words (`GET /insights/datasets` has the same). */
export const PRESET_GROUPS: readonly { label: string; presets: readonly Preset[] }[] = [
  { label: "Recent", presets: ["today", "yesterday", "last_7", "last_30", "last_90", "last_365"] },
  { label: "Not over yet", presets: ["week", "month", "quarter", "year"] },
  { label: "The last whole", presets: ["last_week", "last_month", "last_quarter", "last_year"] },
  { label: "Everything", presets: ["lifetime"] },
];

export const PRESET_LABELS: Record<Preset, string> = {
  today: "Today",
  yesterday: "Yesterday",
  last_7: "Last 7 days",
  last_30: "Last 30 days",
  last_90: "Last 90 days",
  last_365: "Last 365 days",
  week: "This week",
  month: "This month",
  quarter: "This quarter",
  year: "This year",
  last_week: "Last week",
  last_month: "Last month",
  last_quarter: "Last quarter",
  last_year: "Last year",
  lifetime: "All time",
};

export const COMPARE_LABELS: Record<CompareTo, string> = { previous: "The period before", year_before: "A year earlier" };

export const DEFAULT_PERIOD: Period = { preset: "last_30" };

/** What `URLSearchParams` has and tests can fake. */
export interface AddressReader {
  get(name: string): string | null;
}

const DAY = /^\d{4}-\d{2}-\d{2}$/;
/** A Time Machine period: a kind and its value (the server checks both). */
const SPEC = /^[a-z][a-z-]{1,20}(:[A-Za-z0-9._-]{1,78})?$/;
const BARE_SPECS = new Set(["first-year", "earliest"]);

/** Whether `text` is a day that exists, written like 2026-03-02. */
export function isDay(text: string | null | undefined): text is string {
  if (!text || !DAY.test(text)) return false;
  const date = new Date(`${text}T00:00:00Z`);
  return !Number.isNaN(date.getTime()) && date.toISOString().slice(0, 10) === text;
}

export function isPreset(text: string | null | undefined): text is Preset {
  return Boolean(text) && Object.prototype.hasOwnProperty.call(PRESET_LABELS, text as string);
}

/** The period a Statistics address means (`30d`, `2026`, `2026-03`), so its links keep working. */
export function periodFromStats(choice: PeriodChoice): Period {
  if (choice.kind === "year") return { spec: `year:${choice.year}` };
  if (choice.kind === "month") return { spec: `month:${choice.year}-${String(choice.month).padStart(2, "0")}` };
  const same: Record<string, Preset> = { "7d": "last_7", "30d": "last_30", "90d": "last_90", "365d": "last_365", all: "lifetime" };
  return { preset: same[choice.range] ?? "last_30" };
}

/** The period in an address; null when there is none, or none that makes sense. */
export function parsePeriod(address: AddressReader): Period | null {
  const from = address.get("from");
  const to = address.get("to");
  if (from || to) return isDay(from) && isDay(to) && from <= to ? { from, to } : null;
  const text = address.get("period");
  if (!text) return null;
  if (isPreset(text)) return { preset: text };
  const stats = parsePeriodKey(text);
  if (stats) return periodFromStats(stats);
  return SPEC.test(text) && (text.includes(":") || BARE_SPECS.has(text)) ? { spec: text } : null;
}

/** The parts of an address that say `period` (null: not in it). */
export function periodParts(period: Period): { period: string | null; from: string | null; to: string | null } {
  if ("preset" in period) return { period: period.preset, from: null, to: null };
  if ("spec" in period) return { period: period.spec, from: null, to: null };
  return { period: null, from: period.from, to: period.to };
}

export function parseCompare(address: AddressReader): CompareTo | null {
  const text = address.get("compare");
  return text === "previous" || text === "year_before" ? text : null;
}

/** `compare=none`: somebody turned the comparison off on a page that compares by itself. */
export function comparesWithNothing(address: AddressReader): boolean {
  return address.get("compare") === "none";
}

/** `search` with the period and the comparison of another address, and nothing else: for links from page to page. */
export function keepPeriod(address: AddressReader): string {
  const out = new URLSearchParams();
  const period = parsePeriod(address);
  if (period) for (const [name, value] of Object.entries(periodParts(period))) if (value) out.set(name, value);
  const compare = parseCompare(address);
  if (compare) out.set("compare", compare);
  else if (comparesWithNothing(address)) out.set("compare", "none");
  const text = out.toString();
  return text ? `?${text}` : "";
}

export function samePeriod(a: Period, b: Period): boolean {
  const [x, y] = [periodParts(a), periodParts(b)];
  return x.period === y.period && x.from === y.from && x.to === y.to;
}

const SEASONS: Record<string, string> = { spring: "Spring", summer: "Summer", autumn: "Autumn", winter: "Winter" };

/** What a period is called before an answer says so (an era or a chapter has no name here: the answer's has it). */
export function periodText(period: Period): string {
  if ("preset" in period) return PRESET_LABELS[period.preset];
  if ("from" in period) return period.from === period.to ? formatDay(period.from) : `${formatDay(period.from)} to ${formatDay(period.to)}`;
  const at = period.spec.indexOf(":");
  const [kind, value] = at < 0 ? [period.spec, ""] : [period.spec.slice(0, at), period.spec.slice(at + 1)];
  if (kind === "year") return value;
  if (kind === "decade") return `${value.replace(/s$/, "")}s`;
  if (kind === "day" && isDay(value)) return formatDay(value);
  if (kind === "month") {
    const [year, month] = value.split("-");
    return Number(month) >= 1 && Number(month) <= 12 ? `${monthName(Number(month))} ${year}` : value;
  }
  if (kind === "season") {
    const [year, name = ""] = value.split("-");
    return SEASONS[name] ? `${SEASONS[name]} ${year}` : value;
  }
  if (kind === "ago") return `${value.replace(/y$/, "")} years ago`;
  if (kind === "first-year") return "Your first year";
  if (kind === "earliest") return "Your earliest plays";
  if (kind === "era") return "An era of yours";
  if (kind === "chapter") return "A chapter of yours";
  return value || period.spec;
}

/** Into which steps of time a period is best split: at most about 60 rows. */
export function grainFor(days: number): Grain {
  if (days <= 45) return "day";
  if (days <= 200) return "week";
  if (days <= 1900) return "month";
  return "year";
}

/** Whether there is an earlier period to compare with. */
export function comparable(period: Period): boolean {
  return !("preset" in period && period.preset === "lifetime");
}

/** The Statistics page for the same period, or with its usual one when it has no such period. */
export function statsHref(period: Period | null): string {
  if (!period || "from" in period) return "/stats";
  if ("spec" in period) {
    const found = /^(?:year:(\d{4})|month:(\d{4}-\d{2}))$/.exec(period.spec);
    return found ? `/stats?period=${found[1] ?? found[2]}` : "/stats";
  }
  const same: Partial<Record<Preset, string>> = { last_7: "7d", last_30: "30d", last_90: "90d", last_365: "365d", lifetime: "all" };
  return same[period.preset] ? `/stats?period=${same[period.preset]}` : "/stats";
}
