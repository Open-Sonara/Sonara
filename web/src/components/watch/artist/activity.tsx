/**
 * Sonara Watch (Phase 37), WS: where this artist appears as a featured artist, remixer, producer, composer or in other credits (`GET /watch/artist-activity?artist_id=`), and targets that watch those roles. Owned by WS; set `available` to true once it works.
 */
import type { ArtistWatchPart } from "./types";

function ActivityPart(): null {
  return null;
}

export const Activity: ArtistWatchPart = { available: false, heading: "Collaborations and credits", Component: ActivityPart };
