/**
 * Sonara Watch (Phase 37), WM: music video policies (kinds kept, excluded kinds, what happens with a new video) and the default behaviour of watched external playlists. Owned by WM; set `available` to true once it works.
 */
import type { WatchSettingsPart } from "./types";

function MediaPart(): null {
  return null;
}

export const Media: WatchSettingsPart = { available: false, heading: "Music videos and external playlists", Component: MediaPart };
