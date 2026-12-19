/**
 * Sonara Insights (Phase 43), W1: two to four periods side by side (58.20): which ones the address asks for, the pairs people
 * look at most, and the answer's sections as rows with a column for each period. A change is always the first period's
 * against one of the others, written with its sign and its unit; a percentage stands apart from it.
 * Not desktop-synced; no `next/*` imports.
 */
import { formatListening } from "@/lib/stats/stats";
import { countUnit, formatValue, unitOf, type ChartUnit } from "../chart";
import { type AddressReader, comparable, parseCompare, parsePeriod, periodParts, periodText, samePeriod } from "../period";
import type { CompareRequest, CompareSection, CompareTo, InsightsComparison, InsightsResult, Period, ResultKey, ResultValue, Span, Unit } from "../types";
import type { ListeningFigure, SoundSection, TracksSection } from "./types";
import { listed, within } from "./words";

/** As many periods stand side by side. */
export const MOST_PERIODS = 4;

/** The numbers come first; what there is of artists and the rest follows. */
export const NUMBER_SECTIONS = ["listening", "sessions", "tracks"] as const;
export const OTHER_SECTIONS = ["artists", "albums", "genres", "versions", "sound", "library"] as const;

export type Other = CompareTo | Period;
const isKind = (other: Other): other is CompareTo => typeof other === "string";

// --- the address ------------------------------------------------------------------------------------------------------------

const RANGE = /^(\d{4}-\d{2}-\d{2})\.\.(\d{4}-\d{2}-\d{2})$/;

function otherText(other: Other): string {
  if (isKind(other)) return other;
  const { period, from, to } = periodParts(other);
  return period ?? `${from}..${to}`;
}

function otherFrom(text: string): Other | null {
  if (text === "previous" || text === "year_before") return text;
  const range = RANGE.exec(text);
  return parsePeriod(new URLSearchParams(range ? { from: range[1], to: range[2] } : { period: text }));
}

/** `?with=year:2025,year:2024`: what the period is compared with, at most three. Without it `?compare=`, or the period
 *  before. Only the first can be "the period before": the others name themselves. */
export function othersOf(address: AddressReader): Other[] {
  const named = (address.get("with") ?? "").split(",").flatMap((text) => otherFrom(text.trim()) ?? []);
  const found = named.filter((other, i) => (i === 0 || !isKind(other)) && named.findIndex((o) => otherText(o) === otherText(other)) === i).slice(0, MOST_PERIODS - 1);
  return found.length ? found : [parseCompare(address) ?? "previous"];
}

export const othersText = (others: readonly Other[]): string => others.map(otherText).join(",");

/** The question; null where the period has nothing before it to compare with (all time). */
export function requestOf(period: Period, others: readonly Other[], sections: readonly string[]): CompareRequest | null {
  const [to, ...more] = others;
  if (!to || (isKind(to) && !comparable(period))) return null;
  return { period, to, ...(more.length ? { more: more as Period[] } : {}), sections: [...sections] };
}

/** A span an answer named, as something to ask for: whole months and years by their name, so they stay that. */
export function periodOf(span: Pick<Span, "from" | "to" | "end" | "kind">): Period {
  if (span.kind === "month") return { spec: `month:${span.from.slice(0, 7)}` };
  if (span.kind === "year") return { spec: `year:${span.from.slice(0, 4)}` };
  return { from: span.from, to: span.end };
}

/** The same kind of period, one earlier than the last one that is there: 2024 after 2025. */
export function nextOther(last: Period, today: string): Period {
  const spec = "spec" in last ? last.spec : "";
  const year = /^year:(\d{4})$/.exec(spec);
  if (year) return { spec: `year:${Number(year[1]) - 1}` };
  const month = /^month:(\d{4})-(\d{2})$/.exec(spec);
  if (month) return { spec: month[2] === "01" ? `month:${Number(month[1]) - 1}-12` : `month:${month[1]}-${String(Number(month[2]) - 1).padStart(2, "0")}` };
  const season = /^season:(\d{4})-(\w+)$/.exec(spec);
  if (season) return { spec: `season:${Number(season[1]) - 1}-${season[2]}` };
  return { spec: `year:${Number(today.slice(0, 4)) - 1}` };
}

export interface ComparePreset {
  key: string;
  label: string;
  period: Period;
  others: Other[];
}

/** The pairs people look at most, as far back as there is listening. */
export function presetsFor(today: string, first: string | null): ComparePreset[] {
  const year = Number(today.slice(0, 4));
  const reaches = (day: string) => first !== null && first <= day;
  const out: ComparePreset[] = [
    { key: "month", label: "This month with last month", period: { preset: "month" }, others: ["previous"] },
    { key: "days", label: "The last 30 days with the 30 before", period: { preset: "last_30" }, others: ["previous"] },
  ];
  if (reaches(`${year - 1}-12-31`)) out.push({ key: "year", label: "This year with last year", period: { preset: "year" }, others: [{ spec: `year:${year - 1}` }] });
  const summer = today >= `${year}-06-01` ? year : year - 1;
  if (reaches(`${summer - 1}-08-31`)) out.push({ key: "summer", label: `Summer ${summer} with summer ${summer - 1}`, period: { spec: `season:${summer}-summer` }, others: [{ spec: `season:${summer - 1}-summer` }] });
  if (reaches(`${year - 2}-12-31`)) out.push({ key: "years", label: `${year}, ${year - 1} and ${year - 2}`, period: { spec: `year:${year}` }, others: [{ spec: `year:${year - 1}` }, { spec: `year:${year - 2}` }] });
  return out;
}

export function isPresetShown(preset: ComparePreset, period: Period, others: readonly Other[]): boolean {
  return samePeriod(preset.period, period) && othersText(preset.others) === othersText(others);
}

export const otherName = (other: Other): string => (isKind(other) ? (other === "previous" ? "the period before" : "a year earlier") : periodText(other));

// --- the answer -------------------------------------------------------------------------------------------------------------

/** The periods in the order of their columns; the first is the one that is compared. */
export const spansOf = (answer: Pick<InsightsComparison, "period" | "to" | "more">): Span[] => [answer.period, answer.to, ...(answer.more ?? []).map((m) => m.period)];

/** A section's data, one for each of the other periods; null where one couldn't be had. */
export function dataOf<T>(section: CompareSection | undefined): (T | null)[] {
  if (!section) return [];
  return [section, ...(section.more ?? [])].map((s) => (s.status === "ready" ? (s.data as T) : null));
}

export interface Difference {
  /** What the other period had. */
  before: string | null;
  /** "+2 h 5 min", "−3 points". */
  amount: string | null;
  /** "+12%"; null where there is too little to take one of, for rates, and where there was nothing before. */
  percent: string | null;
}

export interface CompareRow {
  key: string;
  label: string;
  definition?: string | null;
  estimated?: boolean;
  value: string | null;
  /** One for each of the other periods. */
  others: Difference[];
  /** What was played behind the number; left out where it isn't about plays. */
  outcome?: "completed" | "skipped" | null;
}

/** "+40", "−2 h 5 min", "+3 points": how much more or less, with its sign. */
export function signedAmount(change: number, unit: ChartUnit): string {
  const u = unitOf(unit);
  const points = u === "percent" || u === "score" || u === "rating" || u === "share";
  const size = Math.abs(u === "share" ? change * 100 : change);
  const text = points ? formatValue(size, "points") : formatValue(size, unit, { noun: false });
  if (change === 0) return "No change";
  // Less than what is shown: "+0 BPM" and "−under a minute" say nothing.
  if (u === "ms" && size < 60_000) return `Under a minute ${change > 0 ? "more" : "less"}`;
  if (/^0(\D|$)/.test(text) && !/^0\.\d*[1-9]/.test(text)) return "About the same";
  return `${change > 0 ? "+" : "−"}${text}`;
}

export function signedPercent(percent: number): string {
  const size = Math.abs(percent);
  return `${percent > 0 ? "+" : "−"}${size < 1 ? "under 1" : Math.round(size).toLocaleString("en-US")}%`;
}

function difference(value: Pick<ResultValue, "value" | "previous" | "percent"> | null | undefined, unit: ChartUnit): Difference {
  const previous = typeof value?.previous === "number" ? value.previous : null;
  const now = typeof value?.value === "number" ? value.value : null;
  return {
    before: previous === null ? null : writtenAs(previous, unit),
    amount: previous === null || now === null ? null : signedAmount(now - previous, unit),
    percent: typeof value?.percent === "number" && value.percent !== 0 ? signedPercent(value.percent) : null,
  };
}

const writtenAs = (value: number, unit: ChartUnit) => formatValue(value, unit, { noun: false });

/** One measure of one answer for each of the other periods. */
function rowFrom(results: readonly (InsightsResult | null)[], key: string, more: Partial<CompareRow> = {}): CompareRow[] {
  const column = results.map((r) => r?.columns.find((c) => c.key === key)).find(Boolean);
  if (!column) return [];
  const unit = countUnit(column.unit, column.key);
  const values = results.map((r) => r?.totals?.[key] ?? null);
  const now = values.find((v) => typeof v?.value === "number")?.value;
  if (typeof now !== "number" && values.every((v) => typeof v?.previous !== "number")) return [];
  return [{ key, label: column.label, definition: column.definition, estimated: column.basis === "estimated", value: typeof now === "number" ? writtenAs(now, unit) : null, others: values.map((v) => difference(v, unit)), ...more }];
}

/** Listening time a day, for periods that aren't equally long. */
function perDay(results: readonly (InsightsResult | null)[], spans: readonly Span[]): CompareRow[] {
  const now = results.map((r) => r?.totals?.listened_ms?.value).find((v) => typeof v === "number");
  if (typeof now !== "number" || !spans[0]?.days) return [];
  const mean = now / spans[0].days;
  return [
    {
      key: "per_day",
      label: "Listening time a day",
      value: formatListening(mean),
      others: results.map((r, i) => {
        const before = r?.totals?.listened_ms?.previous;
        const days = spans[i + 1]?.days;
        if (typeof before !== "number" || !days) return { before: null, amount: null, percent: null };
        const then = before / days;
        // As for any amount, a percentage only where the server has one for the listening time itself.
        const percent = typeof r?.totals?.listened_ms?.percent === "number" && then > 0 ? signedPercent((100 * (mean - then)) / then) : null;
        return { before: formatListening(then), amount: signedAmount(mean - then, "ms"), percent };
      }),
    },
  ];
}

/** Some periods are much longer than others: then only averages can be put side by side. */
export function unequal(spans: readonly Span[]): boolean {
  const days = spans.map((s) => s.days);
  return Math.max(...days) > Math.min(...days) * 1.1 + 1;
}

const plain = (value: number | null, previous: number | null): ResultValue => ({ value, previous, percent: null }) as ResultValue;

/** Whether anything is known of each of the other periods: there may have been no history yet. */
export function knownOthers(answer: InsightsComparison): boolean[] {
  return dataOf<InsightsResult>(answer.sections.find((s) => s.key === "listening")).map((r) => typeof r?.totals?.plays?.previous === "number" || typeof r?.totals?.listened_ms?.previous === "number");
}

/** "2014 and 2015 begin before your first known play.": periods that are only partly known, by their names. Null when none is. */
export function partlyKnown(answer: InsightsComparison): string | null {
  const spans = spansOf(answer);
  const all = dataOf<InsightsResult>(answer.sections.find((s) => s.key === "listening"));
  const has = (r: InsightsResult | null, code: string) => Boolean(r?.warnings.some((w) => w.code === code));
  const known = knownOthers(answer);
  const names = [...(all.some((r) => has(r, "before_history")) ? [spans[0].label] : []), ...all.flatMap((r, i) => (known[i] && has(r, "comparison_before_history") ? [spans[i + 1].label] : []))];
  if (!names.length) return null;
  return `${listed(names.map((name, i) => (i ? within(name) : name)))} ${names.length === 1 ? "begins" : "begin"} before your first known play.`;
}

/** The table of numbers: how much, in how many sessions, and how many different songs. */
export function numberRows(answer: InsightsComparison): CompareRow[] {
  const spans = spansOf(answer);
  const find = (key: string) => answer.sections.find((s) => s.key === key);
  const listening = dataOf<InsightsResult>(find("listening"));
  const sessions = dataOf<{ totals: InsightsResult }>(find("sessions")).map((d) => d?.totals ?? null);
  const songs = dataOf<TracksSection>(find("tracks"));
  const known = knownOthers(answer);
  const own = (key: string, label: string, unit: Unit, of: (s: TracksSection) => ResultValue, definition: string | null = null): CompareRow[] => {
    const values = songs.map((s) => (s ? of(s) : null));
    const now = values.find((v) => typeof v?.value === "number")?.value;
    if (typeof now !== "number") return [];
    return [{ key, label, definition, value: writtenAs(now, unit), others: values.map((v, i) => difference(v && !known[i] ? { ...v, previous: null, percent: null } : v, unit)) }];
  };
  return [
    ...rowFrom(listening, "listened_ms", { outcome: null }),
    ...(unequal(spans) ? perDay(listening, spans) : []),
    ...rowFrom(listening, "plays", { outcome: null }),
    ...rowFrom(listening, "completed", { outcome: "completed" }),
    ...rowFrom(listening, "skips", { outcome: "skipped" }),
    ...rowFrom(listening, "active_days"),
    ...rowFrom(sessions, "sessions"),
    ...rowFrom(sessions, "average_length_ms"),
    ...own("different", "Different tracks", "count", (s) => s.different),
    ...own("new", "Heard for the first time", "count", (s) => plain(s.new.value, s.new.previous)),
    ...own("discovery_rate", "Discovery rate", "percent", (s) => s.discovery_rate, "discovery_rate"),
  ];
}

/** The sound's averages, as rows. */
export function soundRows(section: CompareSection | undefined): CompareRow[] {
  const all = dataOf<SoundSection>(section);
  const first = all.find(Boolean);
  return (first?.figures ?? []).flatMap((figure): CompareRow[] => {
    const each = all.map((d) => d?.figures.find((f: ListeningFigure) => f.key === figure.key) ?? null);
    if (each.every((f) => f === null || (f.value === null && f.previous === null))) return [];
    return [{ key: figure.key, label: figure.label, definition: figure.definition, estimated: figure.basis === "estimated", value: typeof figure.value === "number" ? formatValue(figure.value, figure.unit) : null, others: each.map((f) => ({ ...difference(f, figure.unit), before: typeof f?.previous === "number" ? formatValue(f.previous, figure.unit) : null })) }];
  });
}

export function libraryRows(section: CompareSection | undefined): CompareRow[] {
  const growth = dataOf<{ growth: InsightsResult }>(section).map((d) => d?.growth ?? null);
  return ["added", "tracks", "albums", "artists"].flatMap((key) => rowFrom(growth, key).map((r) => ({ ...r, label: key === "added" ? "Tracks added" : `${r.label} at the end` })));
}

export interface TopRow {
  id: string;
  name: ResultKey;
  plays: CompareRow["value"];
  others: Difference[];
}

/** The most played of the first period, with how much they were played in the others. */
export function topRows(section: CompareSection | undefined, dimension: string): TopRow[] {
  const tops = dataOf<{ top: InsightsResult }>(section).map((d) => d?.top ?? null);
  const first = tops.find(Boolean);
  return (first?.rows ?? []).flatMap((row): TopRow[] => {
    const name = row.keys[dimension];
    if (!name) return [];
    const same = (r: InsightsResult | null) => r?.rows.find((x) => x.keys[dimension]?.id === name.id)?.values.plays ?? null;
    const now = row.values.plays?.value;
    return [{ id: name.id ?? name.label, name, plays: typeof now === "number" ? writtenAs(now, "count") : null, others: tops.map((t) => difference(same(t), "count")) }];
  });
}

// --- in words ---------------------------------------------------------------------------------------------------------------

/** What came out, in a sentence or two: "This month: 6 h 10 min of listening. That is 2 h 42 min more than November 2026
 *  (+78%)." */
export function leadOf(answer: InsightsComparison): string | null {
  const spans = spansOf(answer);
  const all = dataOf<InsightsResult>(answer.sections.find((s) => s.key === "listening"));
  const now = all.map((r) => r?.totals?.listened_ms?.value).find((v) => typeof v === "number");
  if (typeof now !== "number") return null;
  const parts = all.flatMap((r, i): string[] => {
    const total = r?.totals?.listened_ms;
    const than = spans[i + 1];
    if (typeof total?.previous !== "number" || !than) return [];
    const change = now - total.previous;
    if (Math.abs(change) < 60_000) return [`about as much as ${within(than.label)}`];
    return [`${formatListening(Math.abs(change))} ${change > 0 ? "more" : "less"} than ${within(than.label)}${typeof total.percent === "number" ? ` (${signedPercent(total.percent)})` : ""}`];
  });
  const said = listed(parts);
  const unknown = knownOthers(answer).flatMap((known, i) => (known ? [] : [within(spans[i + 1].label)]));
  return `${spans[0].label}: ${formatListening(now)} of listening.${said ? ` That is ${said}.` : ""}${unknown.length ? ` Nothing is known of ${listed(unknown)}.` : ""}`;
}

/** Nothing was played in any of them. */
export function nothingIn(answer: InsightsComparison): boolean {
  const all = dataOf<InsightsResult>(answer.sections.find((s) => s.key === "listening"));
  return all.length > 0 && all.every((r) => r !== null && !r.totals?.starts?.value && !r.totals?.starts?.previous);
}
