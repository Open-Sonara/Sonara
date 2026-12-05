/**
 * Sonara Watch (Phase 37), WR: this artist's release groups with lifecycle, date and confidence, and the latest catalog changes (`/watch/releases?artist_id=`). Owned by WR; set `available` to true once it works.
 */
import type { ArtistWatchPart } from "./types";

function ReleasesPart(): null {
  return null;
}

export const Releases: ArtistWatchPart = { available: false, heading: "Releases", Component: ReleasesPart };
