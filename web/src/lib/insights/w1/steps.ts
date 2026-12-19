/**
 * Sonara Insights (Phase 43), W1: into which steps of time somebody can split a period, so a chart neither has two bars nor
 * five thousand; and which year of a long period a calendar shows. Not desktop-synced; no `next/*` imports.
 */
import type { Grain, Span } from "../types";

export const GRAIN_NAMES: Record<Grain, string> = { day: "Days", week: "Weeks", month: "Months", quarter: "Quarters", year: "Years" };

export function stepsFor(days: number): Grain[] {
  const out: Grain[] = [];
  if (days < 1000) out.push("day");
  if (days >= 14 && days <= 3700) out.push("week");
  if (days >= 59) out.push("month");
  if (days >= 360) out.push("quarter");
  if (days >= 720) out.push("year");
  return out;
}

/** A calendar longer than this is shown a year at a time: twelve years of days are neither counted nor read at once. */
const LONG_CALENDAR = 400;

/** The years of a long period, newest first; none where the calendar fits as a whole. */
export function yearsOf(span: Pick<Span, "from" | "to" | "days">): string[] {
  if (span.days <= LONG_CALENDAR) return [];
  const [first, last] = [Number(span.from.slice(0, 4)), Number(span.to.slice(0, 4))];
  return Array.from({ length: last - first + 1 }, (_, i) => String(last - i));
}

/** The days of one year that are in the period. */
export function yearIn(span: Pick<Span, "from" | "to">, year: string): { from: string; to: string } {
  const [from, to] = [`${year}-01-01`, `${year}-12-31`];
  return { from: from > span.from ? from : span.from, to: to < span.to ? to : span.to };
}

/** The steps somebody chose, where this period has them; otherwise the ones the server suggests. */
export function stepOf(chosen: string | null, days: number, suggested: Grain): Grain {
  return stepsFor(days).find((s) => s === chosen) ?? suggested;
}
