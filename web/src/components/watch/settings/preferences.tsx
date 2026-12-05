/**
 * Sonara Watch (Phase 37), WX: the person's Watch preferences (`GET/PUT /watch/preferences`): regions and languages, the default sort, the default monitoring profile, personalization and relevance weights, the calendar's view and week start. Owned by WX; set `available` to true once it works.
 */
import type { WatchSettingsPart } from "./types";

function PreferencesPart(): null {
  return null;
}

export const Preferences: WatchSettingsPart = { available: false, heading: "Your preferences", Component: PreferencesPart };
