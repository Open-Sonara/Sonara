/**
 * Sonara Watch (Phase 37), WN: the person's reminder for this release (remind me, the offsets, remove), shown while it's still to come. Owned by WN; set `available` to true once it works.
 */
import type { ReleaseWatchPart } from "./types";

function ReminderPart(): null {
  return null;
}

export const Reminder: ReleaseWatchPart = { available: false, heading: "Reminder", Component: ReminderPart };
