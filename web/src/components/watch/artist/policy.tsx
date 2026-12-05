/**
 * Sonara Watch (Phase 37), WX: this artist's monitoring settings: release types and secondary types, the monitoring profile and its overrides, acquisition mode (opt-in), and the effective result with where each value comes from (`GET /collection-profiles/effective`). Owned by WX; set `available` to true once it works.
 */
import type { ArtistWatchPart } from "./types";

function PolicyPart(): null {
  return null;
}

export const Policy: ArtistWatchPart = { available: false, heading: "Monitoring settings", Component: PolicyPart };
