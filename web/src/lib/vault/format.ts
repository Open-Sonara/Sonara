/**
 * Sonara Vault (Phase 40): formatting the operations pages share: times in a policy's time zone, durations in
 * minutes, counts, estimated money, and a job's progress (only what the job reported; nothing is invented).
 * Not desktop-synced; no `next/*` imports.
 */
import { formatBytes, formatDateTime } from "@/lib/utils/format";
import { humanize } from "./labels";
import type { VaultJob } from "./types";

/** A date and time in `timeZone` (an IANA name), e.g. "Dec 11, 2026, 3:00 AM"; the browser's zone when it's unknown. */
export function formatInZone(iso: string | null | undefined, timeZone: string | null | undefined): string {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "—";
  if (timeZone) {
    try {
      return new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short", timeZone }).format(date);
    } catch {
      // an unknown zone: fall back to the browser's
    }
  }
  return formatDateTime(iso);
}

/** "45 min", "2 h 5 min", "3 days 4 h". */
export function formatMinutes(minutes: number | null | undefined): string {
  if (minutes == null || !Number.isFinite(minutes) || minutes < 0) return "—";
  const total = Math.round(minutes);
  if (total < 60) return `${total} min`;
  const days = Math.floor(total / 1440);
  const hours = Math.floor((total % 1440) / 60);
  const rest = total % 60;
  if (days > 0) return hours > 0 ? `${days} ${days === 1 ? "day" : "days"} ${hours} h` : `${days} ${days === 1 ? "day" : "days"}`;
  return rest > 0 ? `${hours} h ${rest} min` : `${hours} h`;
}

/** "40 s", "12 min", "1 h 30 min". */
export function formatSeconds(seconds: number | null | undefined): string {
  if (seconds == null || !Number.isFinite(seconds) || seconds < 0) return "—";
  if (seconds < 60) return `${Math.max(1, Math.round(seconds))} s`;
  return formatMinutes(seconds / 60);
}

export function formatCount(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "—";
  return value.toLocaleString("en-US");
}

/** "€1.20" for an estimate (callers label it as one); the amount and currency code when the code isn't known. */
export function formatMoney(amount: number | string | null | undefined, currency: string | null | undefined): string {
  if (amount == null || amount === "") return "—";
  const value = typeof amount === "string" ? Number(amount) : amount;
  if (!Number.isFinite(value)) return "—";
  if (currency) {
    try {
      return new Intl.NumberFormat("en-US", { style: "currency", currency, maximumFractionDigits: 2 }).format(value);
    } catch {
      return `${value.toFixed(2)} ${currency}`;
    }
  }
  return value.toFixed(2);
}

function num(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

/**
 * How far a backup got, from what it reported (`assets_done` counts every destination's files): null while it
 * doesn't know how many files there are, or for other kinds.
 */
export function jobFraction(job: Pick<VaultJob, "kind" | "progress">): number | null {
  if (job.kind !== "backup") return null;
  const total = num(job.progress.assets_total);
  const done = num(job.progress.assets_done);
  const destinations = Math.max(1, num(job.progress.destinations) ?? 1);
  if (total === null || done === null || total <= 0) return null;
  return Math.min(1, done / (total * destinations));
}

const PROGRESS_LABELS: Record<string, string> = {
  phase: "Stage",
  destinations: "Destinations",
  dest_index: "Destination being written",
  assets_total: "Files to back up",
  assets_done: "Files handled",
  bytes_total: "Size",
  bytes_new: "New data stored",
  rows: "Database rows",
  checked: "Checked",
  sampled: "Sampled",
  failed: "Failed",
  deleted: "Removed",
  freed_bytes: "Space freed",
  switched: "Destinations switched",
};

const PHASE_LABELS: Record<string, string> = { plan: "Planning", dump: "Database snapshot", destinations: "Writing to destinations" };

/** The counters a job reported, in words (internal bookkeeping such as cursors is left out). */
export function jobCounters(job: Pick<VaultJob, "progress">): { key: string; label: string; value: string }[] {
  const out: { key: string; label: string; value: string }[] = [];
  for (const [key, value] of Object.entries(job.progress ?? {})) {
    if (key === "cursor" || key === "since" || key === "to_key_id") continue;
    if (key === "phase" && typeof value === "string") {
      out.push({ key, label: PROGRESS_LABELS.phase, value: PHASE_LABELS[value] ?? humanize(value) });
      continue;
    }
    if (key === "dest_index" && typeof value === "number") {
      const of = num(job.progress.destinations);
      out.push({ key, label: PROGRESS_LABELS.dest_index, value: of ? `${value + 1} of ${of}` : String(value + 1) });
      continue;
    }
    const n = num(value);
    if (n === null) continue;
    const bytes = key.endsWith("bytes") || key.startsWith("bytes_");
    out.push({ key, label: PROGRESS_LABELS[key] ?? humanize(key), value: bytes ? formatBytes(n) : formatCount(n) });
  }
  return out;
}

/** The job's own words about what it waits for (`result.waiting_detail`), when it gave some. */
export function waitingDetail(job: Pick<VaultJob, "result">): string | null {
  const detail = job.result?.waiting_detail;
  return typeof detail === "string" && detail.trim() ? detail : null;
}
