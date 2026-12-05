/**
 * Sonara Watch (Phase 37), WE: how followed artists are monitored: automatic enrollment from listening and favourites (off by default; candidates listed for approval), the release types and secondary types monitored by default, refresh priority. Owned by WE; set `available` to true once it works.
 */
import type { WatchSettingsPart } from "./types";

function EnginePart(): null {
  return null;
}

export const Engine: WatchSettingsPart = { available: false, heading: "Monitoring", Component: EnginePart };
