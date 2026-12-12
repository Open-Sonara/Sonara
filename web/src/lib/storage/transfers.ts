/**
 * The background transfer manager (Phase 34): which settings apply to which kind, validation of the
 * `storage_background` settings group, and pause wording. Pure, so the page and the tests share it.
 */
import type { StorageBackgroundSettings, TransferKind, TransferLimits, TransferOption } from "./types";
import type { FieldErrors } from "@/lib/utils/validation";

export const TRANSFER_KINDS: { kind: TransferKind; label: string; description: string; options: TransferOption[] }[] = [
  { kind: "replication", label: "Library replication", description: "Copies made by replication jobs and rules.", options: ["mbps", "max_jobs", "window", "pause_streams"] },
  { kind: "migration", label: "Storage migration", description: "Files moved by migration jobs and tiering rules.", options: ["mbps", "max_jobs", "window", "pause_streams"] },
  { kind: "scanning", label: "Remote library scanning", description: "Listing libraries on remote storage.", options: ["mbps", "window", "pause_streams"] },
  { kind: "metadata", label: "Metadata extraction", description: "Tags read from remote files while scanning.", options: ["mbps"] },
  { kind: "fingerprinting", label: "Fingerprinting and recognition", description: "Downloads of remote files to identify them.", options: ["mbps", "window", "pause_streams"] },
  { kind: "analysis", label: "Audio analysis and waveforms", description: "Downloads of remote files for analysis.", options: ["mbps", "window", "pause_streams"] },
  { kind: "backups", label: "Backups", description: "Backups uploaded to a storage location (Sonara Vault’s to local folders and shares too).", options: ["mbps", "max_jobs", "window", "pause_streams"] },
  { kind: "restores", label: "Restores from backups", description: "Downloads from backup destinations: restores, verification and restore tests (Sonara Vault).", options: ["mbps"] },
  { kind: "cache_warming", label: "Cache warming", description: "The cache’s prefetching and what it keeps when music is played.", options: ["mbps", "window", "pause_streams"] },
];

export const EMPTY_LIMITS: TransferLimits = { mbps: null, max_jobs: null, window_start: null, window_end: null, pause_during_remote_streams: false };

export function limitsOf(settings: StorageBackgroundSettings, kind: TransferKind): TransferLimits {
  return { ...EMPTY_LIMITS, ...(settings.kinds[kind] ?? {}) };
}

/** The settings with one kind's limits changed; a kind back at the defaults is left out. */
export function withLimits(settings: StorageBackgroundSettings, kind: TransferKind, change: Partial<TransferLimits>): StorageBackgroundSettings {
  const next = { ...limitsOf(settings, kind), ...change };
  const kinds = { ...settings.kinds };
  if (JSON.stringify(next) === JSON.stringify(EMPTY_LIMITS)) delete kinds[kind];
  else kinds[kind] = next;
  return { ...settings, kinds };
}

const CLOCK = /^([01]\d|2[0-3]):[0-5]\d$/;

/** Client-side checks matching the server's (field keys as the server names them). */
export function validateBackgroundSettings(v: StorageBackgroundSettings): FieldErrors {
  const errors: FieldErrors = {};
  if (!v.timezone.trim()) errors.timezone = "Enter a time zone, such as Europe/Berlin or UTC.";
  if (v.total_mbps !== null && !(v.total_mbps > 0 && v.total_mbps <= 100_000)) errors.total_mbps = "Use a number above 0, or leave it empty.";
  for (const { kind } of TRANSFER_KINDS) {
    const l = limitsOf(v, kind);
    if (l.mbps !== null && !(l.mbps > 0 && l.mbps <= 100_000)) errors[`kinds.${kind}.mbps`] = "Use a number above 0, or leave it empty.";
    if (l.max_jobs !== null && !(Number.isInteger(l.max_jobs) && l.max_jobs >= 1 && l.max_jobs <= 64)) errors[`kinds.${kind}.max_jobs`] = "Use a whole number from 1 to 64, or leave it empty.";
    const start = l.window_start ?? "";
    const end = l.window_end ?? "";
    if ((start === "") !== (end === "")) errors[`kinds.${kind}.window`] = "Set both the start and the end, or neither.";
    else if (start && (!CLOCK.test(start) || !CLOCK.test(end))) errors[`kinds.${kind}.window`] = "Use times like 22:00.";
    else if (start && start === end) errors[`kinds.${kind}.window`] = "The window can’t start and end at the same time.";
  }
  return errors;
}

/** "22:00–06:00 (ends the next day)" or null without a window. */
export function windowText(l: Pick<TransferLimits, "window_start" | "window_end">): string | null {
  if (!l.window_start || !l.window_end) return null;
  return `${l.window_start}–${l.window_end}${l.window_end < l.window_start ? " (ends the next day)" : ""}`;
}

/** A short sentence of what's limited for a kind, or that nothing is. */
export function limitsSummary(l: TransferLimits, options: TransferOption[]): string {
  const parts: string[] = [];
  if (options.includes("mbps") && l.mbps) parts.push(`up to ${l.mbps.toLocaleString("en-US")} Mbps`);
  if (options.includes("max_jobs") && l.max_jobs) parts.push(`${l.max_jobs} ${l.max_jobs === 1 ? "job" : "jobs"} at once`);
  const window = options.includes("window") ? windowText(l) : null;
  if (window) parts.push(`only ${window}`);
  if (options.includes("pause_streams") && l.pause_during_remote_streams) parts.push("waits during remote streams");
  return parts.length ? parts.join(" · ") : "No limits";
}

export type PauseUntil = "resumed" | "hours" | "billing_period";

/** The pause request body for the chosen kinds and duration. */
export function pauseBody(kinds: TransferKind[], until: PauseUntil, hours: number, reason: string, now = Date.now()) {
  return {
    kinds: kinds.length ? kinds : null,
    until: until === "hours" ? new Date(now + Math.max(1, hours) * 3_600_000).toISOString() : null,
    until_next_billing_period: until === "billing_period",
    reason: reason.trim(),
  };
}
