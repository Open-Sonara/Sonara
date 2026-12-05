/**
 * Sonara Quality (Phase 36): the Quality center pages QX has built. QX owns this file and adds a page's key
 * here once the page works (its entries in `../nav.ts`: overview, history); until then the page isn't listed.
 * The comparison (`/quality/compare`) is reached from a recording or a list, never from the nav.
 */
import type { QualityPageKey } from "../nav";

export const BUILT: readonly QualityPageKey[] = ["overview", "history"];
