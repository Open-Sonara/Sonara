/**
 * Sonara Watch (Phase 37): the Watch center pages WS has built. WS owns this file and adds a page's key here
 * once the page works (its entries in `../nav.ts`: compositions, searches, targets); until then the page isn't listed.
 */
import type { WatchPageKey } from "../nav";

export const BUILT: readonly WatchPageKey[] = ["compositions", "searches", "targets"];
