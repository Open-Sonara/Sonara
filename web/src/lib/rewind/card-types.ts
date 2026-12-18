/**
 * Rewind's story card types (Phase 13 on), apart from the rest of `rewind.ts` and without runtime imports, so the e2e
 * specs count the story's slides the same way the story draws them.
 */
import type { RewindCardType } from "../api/types";

/** Card types this client draws, in the order the server sends them. Unknown future types are skipped. */
export const CARD_TYPES: RewindCardType[] = [
  "listening_time",
  "share_of_listening",
  "tracks_discovered",
  "first_listen",
  "variety",
  "albums_discovered",
  "top_track",
  "top_artist",
  "top_album",
  "top_genre",
  "top_decade",
  "longest_streak",
  "busiest_day",
  "top_hour",
  "first_track",
  "last_track",
  "repeat_day",
  "rising_artist",
  "new_favorites",
  "genre_shift",
  "top_composition",
  "version_mix",
  "top_original",
  "top_cover",
  "favorite_cover_artist",
  "favorite_remix",
  "favorite_remixer",
  "most_versions",
];
