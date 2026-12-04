/**
 * Migration and replication jobs (contract §9): state labels, which actions a job offers in each state, polling,
 * progress wording and what a selection covers. Pure, so the pages and the tests share it.
 */
import type { Tone } from "@/components/ui/tone-badge";
import { formatBytes } from "@/lib/utils/format";
import type { JobCostEstimate, JobEstimate, JobItem, JobItemState, JobState, MigrationJob, ReplicationJob, Selection, SelectionKind, SelectionMedia } from "./types";

export type JobKind = "migration" | "replication";
export type JobAction = "start" | "pause" | "resume" | "cancel" | "rollback";
type AnyJob = MigrationJob | ReplicationJob;

/** The page of one job. */
export function jobHref(kind: JobKind, id: string): string {
  return `${kind === "migration" ? "/settings/storage/migrations" : "/settings/storage/replications"}/${id}`;
}

export const JOB_STATE_LABELS: Record<JobState, string> = {
  estimating: "Estimating",
  ready: "Ready to start",
  scheduled: "Scheduled",
  running: "Running",
  pausing: "Pausing",
  paused: "Paused",
  completed: "Completed",
  completed_with_errors: "Completed with errors",
  failed: "Failed",
  cancelled: "Cancelled",
  rolling_back: "Rolling back",
  rolled_back: "Rolled back",
};

export function jobStateTone(state: JobState): Tone {
  switch (state) {
    case "completed":
    case "rolled_back":
      return "good";
    case "completed_with_errors":
    case "paused":
    case "pausing":
      return "warning";
    case "failed":
      return "bad";
    default:
      return "neutral";
  }
}

/** States the list's filter offers, in order. */
export const JOB_STATE_FILTERS: { value: "all" | JobState; label: string }[] = [
  { value: "all", label: "All" },
  { value: "running", label: "Running" },
  { value: "ready", label: "Ready" },
  { value: "scheduled", label: "Scheduled" },
  { value: "paused", label: "Paused" },
  { value: "completed", label: "Completed" },
  { value: "completed_with_errors", label: "With errors" },
  { value: "failed", label: "Failed" },
  { value: "cancelled", label: "Cancelled" },
];

/** Something is happening that the page should follow. */
export function isBusyState(state: JobState): boolean {
  return state === "estimating" || state === "running" || state === "pausing" || state === "rolling_back";
}

export function isFinishedState(state: JobState): boolean {
  return state === "completed" || state === "completed_with_errors" || state === "failed" || state === "cancelled" || state === "rolled_back";
}

/** Every 2 seconds while estimating, running, pausing or rolling back; every 30 while scheduled; otherwise not at all. */
export function jobPollInterval(state: JobState | undefined): number | false {
  if (!state) return false;
  if (isBusyState(state)) return 2_000;
  if (state === "scheduled") return 30_000;
  return false;
}

/** The list polls while any job on it is busy. */
export function listPollInterval(jobs: Pick<AnyJob, "state">[] | undefined): number | false {
  return jobs?.some((j) => isBusyState(j.state)) ? 3_000 : false;
}

/**
 * Rollback is offered for migrations only, once something was moved, when the sources were kept (with "delete the
 * source" the old copies are gone, so there's nothing to go back to) and the job isn't still running.
 */
export function canRollback(kind: JobKind, job: Pick<AnyJob, "state" | "items_done"> & { delete_source?: boolean }): boolean {
  if (kind !== "migration" || job.items_done <= 0 || job.delete_source) return false;
  return job.state === "paused" || job.state === "completed" || job.state === "completed_with_errors" || job.state === "failed" || job.state === "cancelled";
}

/** The actions that mean something in the job's state, in the order they're shown. */
export function jobActions(kind: JobKind, job: Pick<AnyJob, "state" | "items_done"> & { delete_source?: boolean }): JobAction[] {
  const actions: JobAction[] = [];
  switch (job.state) {
    case "estimating":
      actions.push("cancel");
      break;
    case "ready":
    case "scheduled":
      actions.push("start", "cancel");
      break;
    case "running":
      actions.push("pause", "cancel");
      break;
    case "pausing":
      actions.push("cancel");
      break;
    case "paused":
      actions.push("resume", "cancel");
      break;
    default:
      break;
  }
  if (canRollback(kind, job)) actions.push("rollback");
  return actions;
}

export const ACTION_LABELS: Record<JobAction, string> = {
  start: "Start",
  pause: "Pause",
  resume: "Resume",
  cancel: "Cancel",
  rollback: "Roll back",
};

export interface ActionConfirm {
  title: string;
  description: string;
  confirmLabel: string;
  destructive: boolean;
}

/** Actions that ask first, with what happens; null for those that just run (start, pause, resume). */
export function actionConfirm(kind: JobKind, action: JobAction, job: Pick<AnyJob, "items_done"> & { delete_source?: boolean }): ActionConfirm | null {
  const noun = kind === "migration" ? "migration" : "replication";
  if (action === "cancel") {
    const done = job.items_done;
    const kept =
      kind === "migration"
        ? done > 0
          ? `The ${done.toLocaleString("en-US")} ${done === 1 ? "file" : "files"} already moved stay on the destination, and their old copies stay where they were${job.delete_source ? " unless they were already removed after verification" : ""}. You can roll them back afterwards.`
          : "Nothing has been moved yet, so nothing changes."
        : "Copies already made are kept.";
    return { title: `Cancel this ${noun}?`, description: `The file in progress finishes first; the rest are skipped. ${kept}`, confirmLabel: `Cancel ${noun}`, destructive: true };
  }
  if (action === "rollback") {
    return {
      title: "Roll back this migration?",
      description:
        "Each moved file is switched back to its old copy, which is still in place. Copies made on the destination are removed only when this migration created them. Playlists, likes and history don’t change.",
      confirmLabel: "Roll back",
      destructive: false,
    };
  }
  return null;
}

/** 0–100 by bytes when sizes are known, else by files; null before there's anything to count. */
export function jobPercent(job: Pick<AnyJob, "bytes_total" | "bytes_done" | "items_total" | "items_done" | "items_failed" | "items_skipped">): number | null {
  if (job.bytes_total > 0) return clampPercent((job.bytes_done / job.bytes_total) * 100);
  if (job.items_total > 0) return clampPercent(((job.items_done + job.items_failed + job.items_skipped) / job.items_total) * 100);
  return null;
}

function clampPercent(n: number): number {
  return Math.max(0, Math.min(100, Math.floor(n)));
}

const num = (n: number) => n.toLocaleString("en-US");
const files = (n: number) => `${num(n)} ${n === 1 ? "file" : "files"}`;

/** "1,204 of 3,000 files · 1.2 GB of 4.0 GB · 3 failed · 12 skipped". */
export function formatJobProgress(job: Pick<AnyJob, "bytes_total" | "bytes_done" | "items_total" | "items_done" | "items_failed" | "items_skipped">): string {
  const parts = [`${num(job.items_done)} of ${files(job.items_total)}`];
  if (job.bytes_total > 0) parts.push(`${formatBytes(job.bytes_done)} of ${formatBytes(job.bytes_total)}`);
  if (job.items_failed) parts.push(`${num(job.items_failed)} failed`);
  if (job.items_skipped) parts.push(`${num(job.items_skipped)} skipped`);
  return parts.join(" · ");
}

/** The job's name, or what it does: "Move to Archive". */
export function jobTitle(kind: JobKind, job: Pick<AnyJob, "name" | "destination">): string {
  if (job.name?.trim()) return job.name.trim();
  return `${kind === "migration" ? "Move" : "Copy"} to ${job.destination?.name ?? "a removed location"}`;
}

export const TRIGGER_LABELS: Record<AnyJob["trigger"], string> = {
  manual: "Started by hand",
  rule: "From a rule",
  flow: "From an automation",
  on_import: "After an import",
};

export const ITEM_STATE_LABELS: Record<JobItemState, string> = {
  pending: "Waiting",
  copying: "Copying",
  verifying: "Verifying",
  switching: "Switching",
  done: "Done",
  skipped: "Skipped",
  failed: "Failed",
  rolled_back: "Rolled back",
};

export function itemStateTone(state: JobItemState): Tone {
  if (state === "done" || state === "rolled_back") return "good";
  if (state === "failed") return "bad";
  if (state === "skipped") return "warning";
  return "neutral";
}

export const ITEM_STATE_FILTERS: { value: "all" | JobItemState; label: string }[] = [
  { value: "all", label: "All" },
  { value: "failed", label: "Failed" },
  { value: "pending", label: "Waiting" },
  { value: "done", label: "Done" },
  { value: "skipped", label: "Skipped" },
];

// --- selections ---------------------------------------------------------------------------------------------------

export const SELECTION_KINDS: { value: SelectionKind; label: string; one: string; many: string }[] = [
  { value: "tracks", label: "Tracks", one: "track", many: "tracks" },
  { value: "albums", label: "Albums", one: "album", many: "albums" },
  { value: "artists", label: "Artists", one: "artist", many: "artists" },
  { value: "playlists", label: "Playlists", one: "playlist", many: "playlists" },
  { value: "collections", label: "Collections", one: "collection", many: "collections" },
  { value: "library_roots", label: "Library folders", one: "library folder", many: "library folders" },
  { value: "locations", label: "Storage locations", one: "storage location", many: "storage locations" },
  { value: "all", label: "Everything", one: "everything", many: "everything" },
];

/** What a selection's files are (Phase 34): audio, music videos or both. */
export const MEDIA_CHOICES: { value: "audio" | "video" | "both"; label: string; description: string }[] = [
  { value: "audio", label: "Audio files", description: "The music files of what you chose." },
  { value: "video", label: "Music videos", description: "Their confirmed music videos that have a file." },
  { value: "both", label: "Both", description: "Audio files and their music videos." },
];

export function mediaChoice(selection: Pick<Selection, "media">): "audio" | "video" | "both" {
  const media = selection.media ?? ["audio"];
  if (media.includes("audio") && media.includes("video")) return "both";
  return media.includes("video") ? "video" : "audio";
}

export function mediaFor(choice: "audio" | "video" | "both"): SelectionMedia[] | undefined {
  return choice === "audio" ? undefined : choice === "video" ? ["video"] : ["audio", "video"];
}

/** "3 albums", "Everything", "1 playlist, filtered", "Everything, music videos only". */
export function selectionSummary(selection: Selection | null | undefined): string {
  if (!selection) return "Nothing selected";
  const kind = SELECTION_KINDS.find((k) => k.value === selection.kind);
  const filtered = selection.filters ? ", filtered" : "";
  const media = mediaChoice(selection);
  const extras = `${media === "video" ? ", music videos only" : media === "both" ? ", with music videos" : ""}${selection.variants ? ", with streaming variants" : ""}`;
  if (selection.kind === "all") return `Everything${filtered}${extras}`;
  const n = selection.ids?.length ?? 0;
  return `${num(n)} ${n === 1 ? (kind?.one ?? selection.kind) : (kind?.many ?? selection.kind)}${filtered}${extras}`;
}

/** Whether a selection names something to work on. */
export function selectionComplete(selection: Selection): boolean {
  return selection.kind === "all" || (selection.ids?.length ?? 0) > 0;
}

// --- estimates ----------------------------------------------------------------------------------------------------

/** Whether the destination has room, in words, from the estimate. */
export function destinationVerdict(estimate: JobEstimate): { ok: boolean; text: string } {
  const { destination, bytes } = estimate;
  const room: string[] = [];
  if (destination.free_bytes !== null) room.push(`${formatBytes(destination.free_bytes)} free`);
  if (destination.quota_left !== null) room.push(`${formatBytes(destination.quota_left)} left in the quota`);
  if (!destination.ok) return { ok: false, text: `Not enough room: needs ${formatBytes(bytes)}${room.length ? `, has ${room.join(" and ")}` : ""}.` };
  if (room.length === 0) return { ok: true, text: `Needs ${formatBytes(bytes)}. This provider doesn’t report free space.` };
  return { ok: true, text: `Needs ${formatBytes(bytes)}; ${room.join(" and ")}.` };
}

/** "About 2 h 30 min at 8 Mbps" from the estimate, or why there's no duration (no bandwidth limit). */
export function durationText(estimate: Pick<JobEstimate, "duration_s" | "rate_mbps">): string {
  const seconds = estimate.duration_s;
  if (seconds === null || seconds === undefined || !estimate.rate_mbps) return "Depends on the connection: no background bandwidth limit is set.";
  const h = Math.floor(seconds / 3600);
  const m = Math.ceil((seconds % 3600) / 60);
  const time = h > 0 ? `${h} h${m > 0 && m < 60 ? ` ${m} min` : ""}` : `${Math.max(1, m)} min`;
  return `About ${time} at ${estimate.rate_mbps.toLocaleString("en-US")} Mbps.`;
}

/** "1.23 EUR" (or "1.23" without a currency); small amounts keep four decimals. */
export function money(amount: number, currency: string | null): string {
  const text = amount !== 0 && Math.abs(amount) < 0.01 ? amount.toFixed(4) : amount.toFixed(2);
  return currency ? `${text} ${currency}` : text;
}

/** The estimated cost in words: once (uploads, downloads, requests) and per month for storing the copies. */
export function costText(cost: JobCostEstimate): string {
  return `About ${money(cost.one_time, cost.currency)} once and ${money(cost.storage_per_month, cost.currency)} a month to keep.`;
}

/** Where an item comes from: its location, or the videos folder. */
export function itemSource(item: Pick<JobItem, "source" | "asset_type">): string {
  return item.source?.name ?? (item.asset_type === "video" ? "Videos folder" : "A removed location");
}

/** A job's error that only says it waits (the background transfer manager), not that something went wrong. */
export function isWaitingNote(error: string | null | undefined): boolean {
  return Boolean(error?.startsWith("Waiting: "));
}

/** A job that's ready can start unless its estimate found nothing to do or no room on the destination. */
export function canStart(job: Pick<AnyJob, "state" | "estimate">): boolean {
  if (job.state !== "ready" && job.state !== "scheduled") return false;
  if (!job.estimate) return true;
  return job.estimate.destination.ok && job.estimate.items > 0;
}

/** Why Start is unavailable for a ready job, or null. */
export function startBlocker(job: Pick<AnyJob, "state" | "estimate">): string | null {
  if (job.state !== "ready" && job.state !== "scheduled") return null;
  if (!job.estimate) return null;
  if (job.estimate.items === 0) return job.estimate.already_there > 0 || (job.estimate.identical ?? 0) > 0 ? "Everything selected is already there." : "The selection has no files to work on.";
  if (!job.estimate.destination.ok) return "The destination doesn’t have room for this.";
  return null;
}
