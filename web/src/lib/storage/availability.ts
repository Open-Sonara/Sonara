/**
 * Availability indicators (contract §11): what a track row and the track storage panel say about where its file is.
 * Absent on servers that store everything locally, so every function takes `undefined` and shows nothing for it.
 */
import type { Availability, CopyOut, CopyRole, CopyState } from "./types";

export interface AvailabilityMark {
  kind: "unavailable" | "archived";
  /** Short text for screen readers, appended to the row's name. */
  label: string;
  tooltip: string;
  /** The row is shown dimmed (it stays in the list and can still be tried). */
  dim: boolean;
}

/**
 * The marker a track row shows. Only `unavailable` and `archived` get one: a cached file plays like any other, so
 * rows don't mark it (administrators see the cache on the track's Storage panel), and `missing` keeps today's rows.
 */
export function availabilityMark(availability: Availability | null | undefined): AvailabilityMark | null {
  if (availability === "unavailable") {
    return { kind: "unavailable", label: "unavailable right now", tooltip: "Stored on a location that’s unavailable right now", dim: true };
  }
  if (availability === "archived") {
    return { kind: "archived", label: "archived", tooltip: "Archived: restore it to play", dim: true };
  }
  return null;
}

export const AVAILABILITY_LABELS: Record<Availability, string> = {
  available: "Available",
  cached: "Playing from this server’s cache",
  unavailable: "Unavailable right now",
  archived: "Archived",
  missing: "Missing",
};

export const AVAILABILITY_HELP: Record<Availability, string> = {
  available: "A copy can be read now.",
  cached: "A copy is kept in this server’s cache, so it plays even while its storage location is unavailable.",
  unavailable: "Every copy is on a location that can’t be reached right now. Nothing is deleted; it plays again when the location is back.",
  archived: "The only copy is in archive storage. Restore it to play it.",
  missing: "The file wasn’t found where it was stored.",
};

export type SkipReason = "unavailable" | "archived";

/** The toast when the player skips a track it can't read. */
export function skipToast(title: string, reason: SkipReason, skipped: boolean): { message: string; description: string } {
  const then = skipped ? "Skipped to the next track." : "Playback stopped.";
  if (reason === "archived") return { message: `“${title}” is archived`, description: `Restore it to play it. ${then}` };
  return { message: `“${title}” is unavailable right now`, description: `It’s stored on a location that can’t be reached. ${then}` };
}

// --- the copies of one track (GET /tracks/{id}/storage) -----------------------------------------------------------

export const COPY_ROLE_LABELS: Record<CopyRole, string> = {
  primary: "Primary copy",
  secondary: "Secondary copy",
  backup: "Backup copy",
  replica: "Read replica",
  archive: "Archive copy",
  cache: "Server cache",
};

export const COPY_STATE_LABELS: Record<CopyState, string> = {
  copying: "Copying",
  present: "Present",
  missing: "Missing",
  archived: "Archived",
  restoring: "Restoring",
  failed: "Failed",
  deleted: "Deleted",
};

export interface CopyActions {
  /** "Prefer for streaming" (or "Stop preferring" when it already is). */
  prefer: "prefer" | "unprefer" | null;
  /** Removing is for extra copies only, never the primary. */
  remove: boolean;
  /** An archived copy that isn't being restored can be restored. */
  restore: boolean;
}

/** What the track storage panel offers for one copy. */
export function copyActions(copy: Pick<CopyOut, "id" | "role" | "state" | "preferred" | "archived" | "restore">): CopyActions {
  const extra = copy.id !== null && copy.role !== "primary" && copy.role !== "cache";
  const restoring = copy.state === "restoring" || Boolean(copy.restore?.in_progress);
  let prefer: CopyActions["prefer"] = null;
  if (extra && copy.preferred) prefer = "unprefer";
  else if (extra && copy.state === "present" && !copy.archived && copy.role !== "backup") prefer = "prefer";
  return { prefer, remove: extra && copy.state !== "copying", restore: copy.archived && !restoring };
}

/** "Restoring", "Restored until 3 Dec 2026", or null when the provider doesn't report it. */
export function restoreStatus(copy: Pick<CopyOut, "restore">, formatDate: (iso: string) => string): string | null {
  if (!copy.restore) return null;
  if (copy.restore.in_progress) return "Restoring: the provider is bringing it back from archive storage";
  return copy.restore.expires_at ? `Restored until ${formatDate(copy.restore.expires_at)}` : "Restored";
}
