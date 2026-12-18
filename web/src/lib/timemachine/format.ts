/**
 * Sonara Time Machine (Phase 41): plain words for the foundation's values. Days are the person's local days
 * (`YYYY-MM-DD`) and are formatted as calendar dates, never shifted through a time zone.
 * Not desktop-synced; no `next/*` imports.
 */
import type { JobSnapshot, JobStatus } from "./types";

const DAY = /^(\d{4})-(\d{2})-(\d{2})$/;

/** A local day as a calendar date ("Mar 1, 2025"); "—" for nothing or a malformed value. */
export function formatDay(day: string | null | undefined, style: "medium" | "long" = "medium"): string {
  const match = day ? DAY.exec(day) : null;
  if (!match) return "—";
  const date = new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]));
  return new Intl.DateTimeFormat(undefined, { dateStyle: style }).format(date);
}

/**
 * An instant (ISO-8601 in UTC, ending in `Z`, as every Time Machine answer writes it) as the calendar day it was where
 * the reader is ("Mar 1, 2025"), through the same `Intl` formatting as `formatDate`; "—" for nothing or a malformed
 * value. Never cut an instant's text at its "T": that's the UTC day.
 */
export function formatInstantDay(iso: string | null | undefined, style: "medium" | "long" = "medium"): string {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "—";
  return new Intl.DateTimeFormat(undefined, { dateStyle: style }).format(date);
}

/** A count with grouping ("1,234 plays"). */
export function countLabel(n: number, one: string, many = `${one}s`): string {
  return `${n.toLocaleString("en-US")} ${n === 1 ? one : many}`;
}

/** The most active day's listening: "3 h 20 min, 48 plays"; the plays alone when no duration is known. */
export function busiestDetail(day: { plays: number; listened_ms?: number }): string {
  const plays = countLabel(day.plays, "play");
  return day.listened_ms ? `${formatListening(day.listened_ms)}, ${plays}` : plays;
}

/** Listening time from milliseconds: "45 min", "12 h 5 min", "3 days 4 h". */
export function formatListening(ms: number): string {
  const minutes = Math.floor(Math.max(0, ms) / 60_000);
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  if (hours < 48) return minutes % 60 ? `${hours} h ${minutes % 60} min` : `${hours} h`;
  const days = Math.floor(hours / 24);
  return hours % 24 ? `${days} days ${hours % 24} h` : `${days} days`;
}

export const JOB_KIND_LABELS: Record<string, string> = {
  aggregate: "Counting your listening history",
  eras: "Finding listening eras",
  mix: "Making a soundtrack",
  forgotten: "Finding forgotten favorites",
  milestones: "Finding milestones",
  missing: "Finding missing recordings",
  rewind: "Making a historical Rewind",
  daily: "Today’s memories",
  delete_data: "Deleting Time Machine data",
};

export const JOB_STATUS_LABELS: Record<JobStatus, string> = {
  queued: "Waiting to start",
  running: "Running",
  waiting: "Waiting",
  completed: "Done",
  failed: "Failed",
  cancelled: "Cancelled",
};

/** What a job is doing, in words ("Running · 14 months counted"). */
export function jobProgressText(job: Pick<JobSnapshot, "kind" | "status" | "progress" | "waiting_for">): string {
  const parts = [JOB_STATUS_LABELS[job.status] ?? job.status];
  if (job.status === "waiting" && job.waiting_for === "slot") parts[0] = "Waiting for another job to finish";
  if (job.status === "waiting" && job.waiting_for === "retry") parts[0] = "Trying again soon";
  const months = job.progress?.months;
  if (job.kind === "aggregate" && typeof months === "number" && months > 0) parts.push(countLabel(months, "month") + " counted");
  return parts.join(" · ");
}
