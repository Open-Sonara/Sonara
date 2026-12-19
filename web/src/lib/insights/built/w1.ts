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
  history: true,
  /** `/insights/compare`: linked from pages, not in the section list. */
  compare: false,
};

/**
 * Removing single plays from the history page. It needs `GET /me/history/preview` and the selection of `DELETE /me/history`
 * (decisions §17): on once the server has them.
 */
export const REMOVE_PLAYS: boolean = false;

/** True once the overview shows everything the Statistics page does. `/stats` then goes to `/insights`. */
export const OVERVIEW = false;
