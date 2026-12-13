/**
 * Sonara Time Machine (Phase 41), W3: approximate dates as life chapters and memories take them (server
 * `services/timemachine/approx.py`): a year (`2015`), a month (`2015-09`) or a day (`2015-09-01`), years 1900–2100.
 * The forms edit a precision and a value; the server stores the days a date covers and answers with its own label,
 * which the pages show. These helpers only check what the person typed and name it the same way while they type.
 * Not desktop-synced; no `next/*` imports.
 */

export type ApproxPrecision = "year" | "month" | "day";

export const APPROX_MIN_YEAR = 1900;
export const APPROX_MAX_YEAR = 2100;

export const PRECISION_LABELS: Record<ApproxPrecision, string> = { year: "Year", month: "Month", day: "Day" };

const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];

export interface ApproxDate {
  precision: ApproxPrecision;
  /** The canonical text: `2015`, `2015-09` or `2015-09-01`. */
  text: string;
  /** The first and last day it covers (`YYYY-MM-DD`). */
  first: string;
  last: string;
}

const pad = (n: number) => String(n).padStart(2, "0");

function lastDayOfMonth(year: number, month: number): number {
  return new Date(Date.UTC(year, month, 0)).getUTCDate();
}

/** The approximate date `value` names, or null when it isn't one. */
export function parseApprox(value: string | null | undefined): ApproxDate | null {
  const text = (value ?? "").trim();
  let m = /^(\d{4})$/.exec(text);
  if (m) {
    const y = Number(m[1]);
    if (y < APPROX_MIN_YEAR || y > APPROX_MAX_YEAR) return null;
    return { precision: "year", text, first: `${text}-01-01`, last: `${text}-12-31` };
  }
  m = /^(\d{4})-(\d{2})$/.exec(text);
  if (m) {
    const [y, mo] = [Number(m[1]), Number(m[2])];
    if (y < APPROX_MIN_YEAR || y > APPROX_MAX_YEAR || mo < 1 || mo > 12) return null;
    return { precision: "month", text, first: `${text}-01`, last: `${text}-${pad(lastDayOfMonth(y, mo))}` };
  }
  m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(text);
  if (m) {
    const [y, mo, d] = [Number(m[1]), Number(m[2]), Number(m[3])];
    if (y < APPROX_MIN_YEAR || y > APPROX_MAX_YEAR || mo < 1 || mo > 12 || d < 1 || d > lastDayOfMonth(y, mo)) return null;
    return { precision: "day", text, first: text, last: text };
  }
  return null;
}

/** The precision of a stored text (`day` for anything else). */
export function precisionOf(text: string | null | undefined): ApproxPrecision {
  return parseApprox(text)?.precision ?? "day";
}

/** How an approximate date reads: "2015", "September 2015", "1 September 2015" (like the server's labels). */
export function approxLabel(value: string | null | undefined): string {
  const date = parseApprox(value);
  if (!date) return "";
  const [y, mo, d] = date.text.split("-");
  if (date.precision === "year") return y;
  if (date.precision === "month") return `${MONTHS[Number(mo) - 1]} ${y}`;
  return `${Number(d)} ${MONTHS[Number(mo) - 1]} ${y}`;
}

/** What to say about a typed date, or null when it's fine (`what` names it: "the start"). */
export function approxError(value: string, what = "the date"): string | null {
  if (!value.trim()) return `Enter ${what}.`;
  return parseApprox(value) ? null : `Enter ${what} as a year, a month or a day from ${APPROX_MIN_YEAR} to ${APPROX_MAX_YEAR}.`;
}

/** Converts a typed value when the precision changes, keeping what still fits ("2015-09-01" → month → "2015-09"). */
export function changePrecision(value: string, precision: ApproxPrecision, fallbackYear: number): string {
  const date = parseApprox(value);
  const year = date ? date.text.slice(0, 4) : String(fallbackYear);
  const month = date && date.precision !== "year" ? date.text.slice(5, 7) : "01";
  const day = date && date.precision === "day" ? date.text.slice(8, 10) : "01";
  if (precision === "year") return year;
  if (precision === "month") return `${year}-${month}`;
  return `${year}-${month}-${day}`;
}

/** Why an end can't follow a start, or null (the end may not finish before the start begins). */
export function rangeError(start: string, end: string): string | null {
  const a = parseApprox(start);
  const b = parseApprox(end);
  if (!a || !b) return null;
  return b.last < a.first ? "The end comes before the start." : null;
}
