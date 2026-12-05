/**
 * Sonara Watch (Phase 37), WE: following and monitoring state for this artist (follow, monitor, pause, resume, stop, refresh now), the identity used (MusicBrainz or a provider), the last and next check and the last error, through `/watch/artists`. Owned by WE; set `available` to true once it works.
 */
import type { ArtistWatchPart } from "./types";

function FollowPart(): null {
  return null;
}

export const Follow: ArtistWatchPart = { available: false, heading: "Following", Component: FollowPart };
