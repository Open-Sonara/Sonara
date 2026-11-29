import type { Download, DownloadState, FailureKind } from "@/lib/api/types";
import { formatBytes } from "@/lib/utils/format";

export const ACTIVE_DOWNLOAD_STATES: ReadonlySet<DownloadState> = new Set(["queued", "resolving", "downloading", "verifying", "importing"]);
export const FINISHED_DOWNLOAD_STATES: ReadonlySet<DownloadState> = new Set(["completed", "skipped", "cancelled"]);

export const DOWNLOAD_STATE_LABELS: Record<DownloadState, string> = {
  queued: "Queued",
  awaiting_approval: "Waiting for approval",
  resolving: "Looking up",
  downloading: "Downloading",
  verifying: "Checking file",
  importing: "Adding to library",
  completed: "Completed",
  failed: "Failed",
  cancelled: "Cancelled",
  skipped: "Skipped",
};

export interface FailureExplanation {
  title: string;
  detail: string;
  /** Whether Sonara retries on its own. */
  retriesAutomatically: boolean;
}

/** Plain-language wording for `failure_kind`. */
export function failureExplanation(kind: FailureKind | null | undefined): FailureExplanation | null {
  switch (kind) {
    case "unavailable":
      return {
        title: "Not available from the source",
        detail: "The source doesn’t allow this download: it may be private, members-only, age- or region-restricted, protected, or removed. Sonara never retries these automatically.",
        retriesAutomatically: false,
      };
    case "policy":
      return {
        title: "Blocked by acquisition rules",
        detail: "The item breaks a limit (file size, duration) or its source isn’t authorized. An administrator can adjust Settings → Acquisition.",
        retriesAutomatically: false,
      };
    case "invalid":
      return {
        title: "Unusable file",
        detail: "The downloaded file couldn’t be verified as audio, so it wasn’t added to your library.",
        retriesAutomatically: false,
      };
    case "transient":
      return {
        title: "Temporary problem",
        detail: "A network or service hiccup. Sonara retries automatically with increasing delays.",
        retriesAutomatically: true,
      };
    case "disk_full":
      return {
        title: "Waiting for disk space",
        detail: "The managed library is low on free space. The job waits and checks again; attempts aren’t used up while waiting.",
        retriesAutomatically: true,
      };
    case "internal":
      return {
        title: "Unexpected error",
        detail: "Something went wrong inside Sonara. Check the server logs, then retry.",
        retriesAutomatically: false,
      };
    case "cancelled":
      return { title: "Cancelled", detail: "This download was cancelled.", retriesAutomatically: false };
    default:
      return null;
  }
}

/** "820 KB/s", "1.4 MB/s". */
export function formatSpeed(bytesPerSecond: number | null | undefined): string | null {
  if (!bytesPerSecond || !Number.isFinite(bytesPerSecond) || bytesPerSecond <= 0) return null;
  return `${formatBytes(bytesPerSecond)}/s`;
}

/** "45 s", "3 min 20 s", "1 h 5 min". */
export function formatEta(seconds: number | null | undefined): string | null {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds) || seconds < 0) return null;
  const s = Math.round(seconds);
  if (s < 60) return `${s} s`;
  if (s < 3600) {
    const minutes = Math.floor(s / 60);
    const rest = s % 60;
    return rest ? `${minutes} min ${rest} s` : `${minutes} min`;
  }
  const hours = Math.floor(s / 3600);
  const minutes = Math.round((s % 3600) / 60);
  return minutes ? `${hours} h ${minutes} min` : `${hours} h`;
}

export function progressPercent(progress: number | null | undefined): number | null {
  if (progress === null || progress === undefined || !Number.isFinite(progress)) return null;
  return Math.max(0, Math.min(100, Math.round(progress * 100)));
}

/** "3.2 MB of 8.1 MB", "3.2 MB" when the total is unknown. */
export function sizeLabel(done: number | null | undefined, total: number | null | undefined): string | null {
  if (!done && !total) return null;
  if (total) return `${formatBytes(done ?? 0)} of ${formatBytes(total)}`;
  return formatBytes(done ?? 0);
}

/** "retrying in 3 min", "retrying in 40 s", "retrying now". */
export function retryCountdown(nextAttemptAt: string | null | undefined, now: number = Date.now()): string | null {
  if (!nextAttemptAt) return null;
  const at = Date.parse(nextAttemptAt);
  if (Number.isNaN(at)) return null;
  const seconds = Math.round((at - now) / 1000);
  if (seconds <= 5) return "retrying now";
  if (seconds < 60) return `retrying in ${seconds} s`;
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `retrying in ${minutes} min`;
  return `retrying in ${Math.round(minutes / 60)} h`;
}

/** Fast polling while anything is moving; slow otherwise (approvals, retries). Takes the server's totals by state. */
export function downloadsPollInterval(counts: Partial<Record<DownloadState, number>>): number {
  return [...ACTIVE_DOWNLOAD_STATES].some((s) => (counts[s] ?? 0) > 0) ? 2000 : 15_000;
}

export function canCancel(state: DownloadState): boolean {
  return ACTIVE_DOWNLOAD_STATES.has(state) || state === "awaiting_approval";
}

export function canRetry(state: DownloadState): boolean {
  return state === "failed" || state === "cancelled";
}

export function jobTitle(job: Pick<Download, "title" | "source_id" | "source_url">): string {
  return job.title || job.source_id || job.source_url;
}
