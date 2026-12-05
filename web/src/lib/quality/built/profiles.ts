/**
 * Sonara Quality (Phase 36): the Quality center pages QP has built. QP owns this file and adds a page's key
 * here once the page works (its entries in `../nav.ts`: profiles, settings); until then the page isn't listed.
 */
import type { QualityPageKey } from "../nav";

export const BUILT: readonly QualityPageKey[] = ["profiles", "settings"];
