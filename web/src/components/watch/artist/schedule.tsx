/**
 * Sonara Watch (Phase 37), WN: this artist's upcoming releases with their dates at their real precision, and the person's reminders for them. Owned by WN; set `available` to true once it works.
 */
import type { ArtistWatchPart } from "./types";

function SchedulePart(): null {
  return null;
}

export const Schedule: ArtistWatchPart = { available: false, heading: "Upcoming", Component: SchedulePart };
