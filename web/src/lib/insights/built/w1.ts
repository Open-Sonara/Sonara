/**
 * Sonara Insights (Phase 43): the pages W1 has built (overview, listening with the heatmap and sessions, history, two
 * periods side by side). W1 owns this file and turns a page on here once it works; until then `../nav.ts` doesn't list it
 * and nothing links to it.
 * Not desktop-synced; no `next/*` imports.
 */
export const BUILT = {
  /** The foundation's first version: listening time, plays and active days. */
  overview: true,
  /** With the heatmaps, what stands out, sessions and sessions side by side. */
  listening: true,
  history: false,
  /** `/insights/compare`: linked from pages, not in the section list. */
  compare: false,
};

/** True once the overview shows everything the Statistics page does. `/stats` then goes to `/insights`. */
export const OVERVIEW = false;
