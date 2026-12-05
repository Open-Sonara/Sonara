/**
 * Sonara Watch (Phase 37), WR: the release's lifecycle (announced, scheduled, released, delayed, cancelled…), its date at its real precision with the confidence and time zone, the date history and catalog changes (`/watch/releases/{id}/history`), editions and regional availability (`/availability`). Owned by WR; set `available` to true once it works.
 */
import type { ReleaseWatchPart } from "./types";

function LifecyclePart(): null {
  return null;
}

export const Lifecycle: ReleaseWatchPart = { available: false, heading: "Release status", Component: LifecyclePart };
