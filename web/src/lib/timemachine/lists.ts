/**
 * Sonara Time Machine (Phase 41), W2: what the stored lists share (forgotten favorites, milestones, missing
 * recordings: docs/API.md "Time Machine → Forgotten favorites, first known listens, artists and missing recordings").
 * Those results are computed by jobs and stored; an answer says when they were computed and whether a newer
 * computation is on its way (`pending` with its `job_id`), and shows what's stored meanwhile. Plus the plain words the
 * W2 pages share for months, ages and how precise a date is.
 * Not desktop-synced; no `next/*` imports.
 */
import type { ISODateTime } from "@/lib/api/types";
import { MONTH_NAMES } from "./periods";
import type { Period, TimeMachineWarning } from "./types";

/** A page of a stored list. Offsets restart per page, so positions are renumbered by the page that shows them. */
export interface StoredPage<T> {
  items: T[];
  total: number;
  /** Left out because the person's library restrictions hide them. */
  hidden: number;
  offset: number;
  limit: number;
  computed_at: ISODateTime | null;
  /** A newer computation is queued or running (`job_id`); the stored result answers meanwhile. */
  pending: boolean;
  job_id: string | null;
  period: Period | null;
  warnings: TimeMachineWarning[];
}

/** Items of several pages as one list, numbered from 0 in the order shown (the API restarts positions per page). */
export function renumber<T extends { position: number }>(pages: readonly (readonly T[])[]): T[] {
  return pages.flat().map((item, position) => ({ ...item, position }));
}

/** The next page's offset for `useInfiniteQuery`, or undefined when everything is loaded. */
export function nextOffset(page: Pick<StoredPage<unknown>, "offset" | "limit" | "total" | "items">): number | undefined {
  const next = page.offset + page.items.length;
  return page.items.length > 0 && next < page.total ? next : undefined;
}

const MONTH = /^(\d{4})-(\d{2})$/;

/** "2017-03" → "March 2017" (`long`) or "Mar 2017" (`short`); the value itself when it isn't a month. */
export function monthLabel(month: string | null | undefined, style: "long" | "short" = "long"): string {
  const match = month ? MONTH.exec(month) : null;
  if (!match) return month ?? "—";
  const name = MONTH_NAMES[Number(match[2]) - 1];
  if (!name) return month ?? "—";
  return `${style === "short" ? name.slice(0, 3) : name} ${match[1]}`;
}

/** "March 2017" or "March 2017 to February 2018" for a span of months. */
export function monthSpan(start: string | null | undefined, end: string | null | undefined, style: "long" | "short" = "long"): string {
  if (!start) return "—";
  if (!end || end === start) return monthLabel(start, style);
  return `${monthLabel(start, style)} to ${monthLabel(end, style)}`;
}

/** How long ago a number of days is, roughly: "3 weeks", "5 months", "about 4 years". */
export function agoText(days: number | null | undefined): string | null {
  if (typeof days !== "number" || !Number.isFinite(days) || days < 0) return null;
  if (days < 1) return "today";
  if (days < 14) return days === 1 ? "1 day ago" : `${days} days ago`;
  if (days < 60) return `${Math.floor(days / 7)} weeks ago`;
  if (days < 365) return `${Math.floor(days / 30.44)} months ago`;
  const years = Math.floor(days / 365.25);
  return years === 1 ? "about a year ago" : `about ${years} years ago`;
}

/** What a date's precision means, for dates known only to the day or the minute (null for exact times). */
export function precisionNote(precision: string | null | undefined): string | null {
  if (precision === "day") return "known only to the day";
  if (precision === "minute") return "known to the minute";
  return null;
}

/** "1 play" / "1,234 plays". */
export function playsText(n: number): string {
  return `${n.toLocaleString("en-US")} ${n === 1 ? "play" : "plays"}`;
}

/** "once" / "twice" / "12 times". */
export function timesText(n: number): string {
  if (n === 1) return "once";
  if (n === 2) return "twice";
  return `${n.toLocaleString("en-US")} times`;
}
