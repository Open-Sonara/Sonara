/**
 * Sonara Insights (Phase 43): what W5 has built (cards, shares and links, the public page, embeds, settings with privacy and
 * retention, scrobbling). W5 owns this file and turns a page on here once it works; until then `../nav.ts` doesn't list it,
 * nothing links to it and the settings that belong to it aren't offered.
 * Not desktop-synced; no `next/*` imports.
 */
export const BUILT = {
  /** The foundation's first version: your preferences and, for administrators, the server's settings. */
  settings: true,
  /** `/insights/shared`: your shares and links, linked from pages, not in the section list. */
  shared: false,
  /** How long data is kept, deleting and exporting it (a part of the settings). */
  retention: false,
};
