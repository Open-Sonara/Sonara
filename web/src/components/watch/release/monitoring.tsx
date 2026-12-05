/**
 * Sonara Watch (Phase 37), WE: monitoring this release on its own (monitor, pause, resume, refresh now; `/watch/releases/{id}/monitor`), whether it's covered by a followed artist, and the last and next check. Owned by WE; set `available` to true once it works.
 */
import type { ReleaseWatchPart } from "./types";

function MonitoringPart(): null {
  return null;
}

export const Monitoring: ReleaseWatchPart = { available: false, heading: "Monitoring", Component: MonitoringPart };
