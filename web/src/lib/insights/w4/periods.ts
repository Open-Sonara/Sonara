/**
 * Sonara Insights (Phase 43): periods of things that are asked again and again (reports, playlists, dashboards).
 * Not desktop-synced; no `next/*` imports.
 */
import type { Period, Span } from "../types";

/** Whether a period is another one later ("last week"), rather than days that stay ("2015", two dates). */
export function moving(period: Period): boolean {
  return "preset" in period && period.preset !== "lifetime";
}

const day = (iso: string) => new Date(`${iso}T00:00:00Z`);

/** "7 to 13 December 2026". */
export function daysText(from: string, to: string): string {
  const write = (iso: string, options: Intl.DateTimeFormatOptions) => new Intl.DateTimeFormat("en-GB", { ...options, timeZone: "UTC" }).format(day(iso));
  const full = write(to, { day: "numeric", month: "long", year: "numeric" });
  if (from === to) return full;
  const sameYear = from.slice(0, 4) === to.slice(0, 4);
  const start = from.slice(0, 7) === to.slice(0, 7) ? write(from, { day: "numeric" }) : write(from, { day: "numeric", month: "long", ...(sameYear ? {} : { year: "numeric" }) });
  return `${start} to ${full}`;
}

/** What a stored answer is about, for later: "Last week, 7 to 13 December 2026". A name with its year in it says enough. */
export function spanText(span: Pick<Span, "label" | "from" | "to">): string {
  return /\d{4}/.test(span.label) ? span.label : `${span.label}, ${daysText(span.from, span.to)}`;
}
