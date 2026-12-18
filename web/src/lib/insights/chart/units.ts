/**
 * Values in words and on axes, by unit. One place, so the axis, the tooltip, the table and the summary of a chart never
 * disagree. Listening time, counts and bytes use the helpers the rest of the website uses.
 */
import { formatDay, formatListening } from "@/lib/stats/stats";
import { formatBytes } from "@/lib/utils/format";
import { formatMoney } from "@/lib/vault/format";
import type { ChartUnit } from "./types";

/** Units that count things: [one, many]. */
const NOUNS: Record<string, [string, string]> = {
  plays: ["play", "plays"],
  starts: ["start", "starts"],
  skips: ["skip", "skips"],
  tracks: ["track", "tracks"],
  recordings: ["recording", "recordings"],
  artists: ["artist", "artists"],
  albums: ["album", "albums"],
  genres: ["genre", "genres"],
  playlists: ["playlist", "playlists"],
  sessions: ["session", "sessions"],
  days: ["day", "days"],
  hours: ["hour", "hours"],
  years: ["year", "years"],
  files: ["file", "files"],
  versions: ["version", "versions"],
  streams: ["stream", "streams"],
  requests: ["request", "requests"],
  downloads: ["download", "downloads"],
  runs: ["run", "runs"],
  errors: ["error", "errors"],
  events: ["event", "events"],
  people: ["person", "people"],
  devices: ["device", "devices"],
};

/** Other names the engine or a page may use for the same unit. */
const ALIASES: Record<string, string> = {
  duration: "ms",
  duration_ms: "ms",
  listening_ms: "ms",
  time: "ms",
  fraction: "share",
  play: "plays",
  track: "tracks",
  artist: "artists",
  album: "albums",
  genre: "genres",
  session: "sessions",
  day: "days",
  number: "count",
  integer: "count",
  decimal: "index",
  ratio: "index",
  tempo: "bpm",
};

export const NOT_RECORDED = "Not recorded";

export function unitOf(unit: ChartUnit | null | undefined): string {
  const key = (unit ?? "").trim();
  const lower = key.toLowerCase();
  return lower.startsWith("money") ? key : (ALIASES[lower] ?? lower);
}

/** Units that can share an axis have the same family: everything that is counted does. */
export function unitFamily(unit: ChartUnit | null | undefined): string {
  const u = unitOf(unit ?? "count");
  return u in NOUNS ? "count" : u;
}

/** Measures of work and waiting, which the engine has in "ms" like listening time: there, a second matters. */
const WAITS = new Set(["average_time", "longest_time", "step_time", "transcode_time", "task_time", "start_time", "stall_time"]);

/** The engine counts everything in "count"; what is counted says more ("31 plays"). Money gets its currency, and waiting isn't listening. */
export function countUnit(unit: string | null | undefined, key: string, currency?: string | null): ChartUnit {
  const u = unitOf(unit ?? "count");
  if (u === "count" && key in NOUNS) return key;
  if (u === "ms" && WAITS.has(key)) return "latency_ms";
  return u === "money" && currency ? `money:${currency}` : (unit ?? "count");
}

/** Values of these units may be summed ("Other", totals); averages, shares, levels and dates may not. */
export function isAdditive(unit: ChartUnit): boolean {
  const u = unitOf(unit);
  return u in NOUNS || u === "ms" || u === "count" || u === "bytes" || u.startsWith("money");
}

/** Levels whose zero means nothing (tempo, loudness, years): their line charts don't start at 0. */
export function startsAtZero(unit: ChartUnit): boolean {
  return !["bpm", "lufs", "db", "year", "date", "khz", "hz", "rating"].includes(unitOf(unit));
}

/** Whole things: their axis never shows 0.5. */
function isWhole(unit: string): boolean {
  return unit in NOUNS || unit === "count" || unit === "year" || unit === "score" || unit === "bpm" || unit === "kbps";
}

function plain(value: number, digits: number): string {
  return value.toLocaleString("en-US", { maximumFractionDigits: digits });
}

/** A minus sign that lines up with digits and is read as "minus". */
function signed(value: number, write: (abs: number) => string): string {
  return value < 0 ? `−${write(-value)}` : write(value);
}

function percentText(percent: number): string {
  if (percent > 0 && percent < 0.1) return "under 0.1%";
  // 6 failures in 8,766 aren't "100%" that worked
  if (percent > 99.9 && percent < 100) return "over 99.9%";
  return `${plain(percent, percent < 10 || (percent > 99 && percent < 100) ? 1 : 0)}%`;
}

/** Whether a name already says what's counted ("Plays"): its numbers then don't have to. */
export function saysUnit(label: string, unit: ChartUnit): boolean {
  const noun = NOUNS[unitOf(unit)];
  return noun !== undefined && label.toLowerCase().includes(noun[1]);
}

/** A value in full: "12 h 5 min", "1,204 plays", "37.2%", "124 BPM", "€3.20"; "Not recorded" for null. */
export function formatValue(value: number | null | undefined, unit: ChartUnit, opts: { noun?: boolean } = {}): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return NOT_RECORDED;
  const u = unitOf(unit);
  const noun = NOUNS[u];
  if (noun) {
    const n = signed(value, (v) => plain(v, 1));
    return opts.noun === false ? n : `${n} ${Math.abs(value) === 1 ? noun[0] : noun[1]}`;
  }
  if (u.startsWith("money")) {
    const write = (v: number) => formatMoney(v, u.split(/[:_]/)[1]?.toUpperCase() ?? null);
    return signed(value, (v) => (v > 0 && v < 0.005 ? `under ${write(0.01)}` : write(v)));
  }
  return signed(value, (v) => {
    switch (u) {
      case "ms":
        return formatListening(v);
      case "seconds":
        return formatListening(v * 1000);
      case "latency_ms":
        return v >= 120_000 ? formatListening(v) : v >= 10_000 ? `${plain(v / 1000, 0)} s` : v >= 1000 ? `${plain(v / 1000, 1)} s` : `${plain(v, v < 10 ? 1 : 0)} ms`;
      case "bytes":
        return formatBytes(Math.round(v));
      case "share":
        return percentText(v * 100);
      case "percent":
        return percentText(v);
      case "points":
        return `${plain(v, 1)} ${v === 1 ? "point" : "points"}`;
      case "score":
        return `${plain(v, 0)} of 100`;
      case "bpm":
        return `${plain(v, 0)} BPM`;
      case "kbps":
        return `${plain(v, 0)} kbps`;
      case "khz":
        return `${plain(v, 1)} kHz`;
      case "hz":
        return v >= 1000 ? `${plain(v / 1000, 1)} kHz` : `${plain(v, 0)} Hz`;
      case "bytes_per_second":
        return `${formatBytes(Math.round(v))}/s`;
      case "rating":
        return `${plain(v, 1)} of 5`;
      case "lufs":
        return `${plain(v, 1)} LUFS`;
      case "lu":
        return `${plain(v, 1)} LU`;
      case "db":
        return `${plain(v, 1)} dB`;
      case "year":
        return String(Math.round(v));
      case "date":
        return formatDay(new Date(v).toISOString().slice(0, 10));
      default:
        return plain(v, Number.isInteger(v) ? 0 : v < 10 ? 2 : 1);
    }
  });
}

/** How an axis of this unit counts: what one tick unit is worth, what follows the number, and whether it's whole. */
export interface AxisUnit {
  divisor: number;
  suffix: string;
  whole: boolean;
  prefix?: string;
  /** Written as is ("2019", not "2,019"). */
  raw?: boolean;
  /** Counts in sixties: steps of 15 and 30, not 25 and 50. */
  sixties?: boolean;
}

export function axisUnit(unit: ChartUnit, largest: number): AxisUnit {
  const u = unitOf(unit);
  const max = Math.abs(largest);
  const ms = u === "seconds" ? 1000 : 1;
  if (u === "ms" || u === "seconds") {
    if (max * ms >= 3 * 3_600_000) return { divisor: 3_600_000 / ms, suffix: " h", whole: false };
    if (max * ms >= 60_000) return { divisor: 60_000 / ms, suffix: " min", whole: false, sixties: true };
    return { divisor: 1000 / ms, suffix: " s", whole: false, sixties: true };
  }
  if (u === "latency_ms" && max >= 180_000) return axisUnit("ms", largest);
  if (u === "latency_ms") return max >= 2000 ? { divisor: 1000, suffix: " s", whole: false } : { divisor: 1, suffix: " ms", whole: false };
  if (u === "bytes" || u === "bytes_per_second") {
    const units = ["B", "KB", "MB", "GB", "TB", "PB"];
    const i = max < 1024 ? 0 : Math.min(units.length - 1, Math.floor(Math.log(max) / Math.log(1024)));
    return { divisor: 1024 ** i, suffix: ` ${units[i]}${u === "bytes" ? "" : "/s"}`, whole: i === 0 };
  }
  if (u === "share") return { divisor: 0.01, suffix: "%", whole: false };
  if (u === "percent") return { divisor: 1, suffix: "%", whole: false };
  if (u.startsWith("money")) {
    const sample = formatMoney(0, u.split(/[:_]/)[1]?.toUpperCase() ?? null);
    const symbol = /^[^\d]+/.exec(sample)?.[0] ?? "";
    return { divisor: 1, suffix: "", whole: false, prefix: symbol };
  }
  if (u === "year") return { divisor: 1, suffix: "", whole: true, raw: true };
  if (u === "hz") return max >= 1000 ? { divisor: 1000, suffix: " kHz", whole: false } : { divisor: 1, suffix: " Hz", whole: true };
  const suffixes: Record<string, string> = { db: " dB", lufs: " LUFS", lu: " LU" };
  return { divisor: 1, suffix: suffixes[u] ?? "", whole: isWhole(u) };
}

/** A tick's number (already divided): in full under 10,000, "10K" and "1.5M" where the axis reaches it. */
export function tickText(value: number, axis: AxisUnit, largest: number): string {
  const text = signed(value, (v) => {
    if (axis.raw) return String(v);
    const compact = Math.abs(largest) >= 10_000 && v > 0;
    const cents = Boolean(axis.prefix) && !Number.isInteger(v);
    const n = compact
      ? new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 }).format(v)
      : cents
        ? v.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 3 })
        : plain(v, 3);
    return `${axis.prefix ?? ""}${n}`;
  });
  return value === 0 && !axis.prefix && axis.suffix !== "%" ? "0" : `${text}${axis.suffix}`;
}

/** A short form for a tight place (a heatmap cell, the middle of a donut): "3.2 h", "48 min", "12K", "37%". */
export function shortValue(value: number | null, unit: ChartUnit): string {
  if (value === null) return "";
  const u = unitOf(unit);
  if (u === "ms" || u === "seconds" || u === "bytes" || u === "bytes_per_second") {
    if (value === 0) return "0";
    const axis = axisUnit(u, value);
    const v = value / axis.divisor;
    return signed(v, (n) => `${plain(n, n < 10 ? 1 : 0)}${axis.suffix}`);
  }
  if (u === "share" || u === "percent" || u === "points") return formatValue(value, u).replace(/ points?$/, "");
  if (Math.abs(value) >= 10_000) return new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 }).format(value).replace("-", "−");
  return formatValue(value, unit, { noun: false }).replace(/ (BPM|kbps|k?Hz|LUFS|LU|dB|of 100|of 5)$/, "");
}

// --- comparing with an earlier period --------------------------------------------------------------------------------

export type ChangeDirection = "up" | "down" | "same" | "new" | "unknown";

export interface Change {
  direction: ChangeDirection;
  /** The absolute change, null when either side isn't known. */
  amount: number | null;
  /** The change in percent; null when there's nothing to take a percent of (0 before: "new"). */
  percent: number | null;
}

export function changeOf(value: number | null, previous: number | null | undefined): Change {
  if (value === null || previous === null || previous === undefined) return { direction: "unknown", amount: null, percent: null };
  const amount = value - previous;
  if (amount === 0) return { direction: "same", amount: 0, percent: 0 };
  if (previous === 0) return { direction: "new", amount, percent: null };
  return { direction: amount > 0 ? "up" : "down", amount, percent: (amount / Math.abs(previous)) * 100 };
}

/** Shares and scores change by points, everything else by its own unit. */
function amountText(amount: number, unit: ChartUnit): string {
  const u = unitOf(unit);
  if (u === "share") return formatValue(amount * 100, "points");
  if (u === "percent" || u === "score" || u === "rating") return formatValue(amount, "points");
  return formatValue(amount, unit);
}

/**
 * "Up 12%" / "Down 2 points" / "No change" / "New": the change in words, short. `percentages` false: there's too little
 * data to take a percentage of, so the amount itself ("Up 4 plays").
 */
export function changeText(change: Change, unit: ChartUnit, percentages = true): string {
  const u = unitOf(unit);
  if (change.direction === "unknown") return "Nothing to compare with";
  if (change.direction === "same") return "No change";
  if (change.direction === "new") return "New";
  const word = change.direction === "up" ? "Up" : "Down";
  const inPoints = u === "share" || u === "percent" || u === "score" || u === "rating";
  if (inPoints || !percentages || change.percent === null) return `${word} ${amountText(Math.abs(change.amount ?? 0), unit)}`;
  const percent = Math.abs(change.percent);
  return `${word} ${percent < 1 ? "under 1%" : `${Math.round(percent).toLocaleString("en-US")}%`}`;
}

/** "Up 3" / "Down 2" / "Same place" / "New" for a ranking. */
export function rankChangeText(change: number | null | undefined): string {
  if (change === null || change === undefined) return "New";
  if (change === 0) return "Same place";
  return change > 0 ? `Up ${change}` : `Down ${-change}`;
}
