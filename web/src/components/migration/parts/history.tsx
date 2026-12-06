/**
 * Sonara Migration (Phase 38), MH: options for listening history and play counts in the wizard (duplicate tolerance,
 * how ambiguous plays are handled, what to do when Sonara already holds history for the period). The statistics and
 * Rewind coverage labels and the exclusion preference live on their own pages, not here. Owned by MH; set `available`
 * to true once it works.
 */
import type { CategoryOptionsPart } from "./types";

function HistoryOptionsPart(): null {
  return null;
}

/** Wizard steps `categories`/`matching`: listening history and play count options. */
export const HistoryOptions: CategoryOptionsPart = { available: false, owner: "MH", heading: "Listening history", categories: ["history", "play_counts"], Component: HistoryOptionsPart };
