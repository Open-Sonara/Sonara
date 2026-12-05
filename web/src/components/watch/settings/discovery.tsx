/**
 * Sonara Watch (Phase 37), WD: Release Radar (size, age, refresh, per-artist cap, explicit, owned only, suggestions, excluding played, weekly snapshots), the generated playlists to keep, and the Discovery Inbox's defaults. Owned by WD; set `available` to true once it works.
 */
import type { WatchSettingsPart } from "./types";

function DiscoveryPart(): null {
  return null;
}

export const Discovery: WatchSettingsPart = { available: false, heading: "Release Radar and discoveries", Component: DiscoveryPart };
