/**
 * Sonara Watch (Phase 37), WD: the person's open Discovery Inbox items about this artist, with their reasons and actions. Owned by WD; set `available` to true once it works.
 */
import type { ArtistWatchPart } from "./types";

function DiscoveriesPart(): null {
  return null;
}

export const Discoveries: ArtistWatchPart = { available: false, heading: "Discoveries", Component: DiscoveriesPart };
