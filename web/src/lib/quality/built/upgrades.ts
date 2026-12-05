/**
 * Sonara Quality (Phase 36): the Quality center pages QU has built. QU owns this file and adds a page's key
 * here once the page works (its entries in `../nav.ts`: upgrades, fallbacks, watchlist, mastering); until then the page isn't listed.
 * The review queue (`/quality/reviews`) isn't a section of its own: Available upgrades links to it.
 */
import type { QualityPageKey } from "../nav";

export const BUILT: readonly QualityPageKey[] = ["upgrades", "fallbacks", "watchlist", "mastering"];
