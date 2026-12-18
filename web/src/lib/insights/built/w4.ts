/**
 * Sonara Insights (Phase 43): the pages W4 has built (dashboards, reports with their schedules, exports). W4 owns this file
 * and turns a page on here once it works; until then `../nav.ts` doesn't list it and nothing links to it.
 * Not desktop-synced; no `next/*` imports.
 */
export const BUILT = {
  dashboards: false,
  reports: false,
  /** `/insights/exports`: linked from pages, not in the section list. */
  exports: false,
};
