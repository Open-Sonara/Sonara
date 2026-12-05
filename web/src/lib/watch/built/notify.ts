/**
 * Sonara Watch (Phase 37): the Watch center pages WN has built. WN owns this file and adds a page's key here
 * once the page works (its entries in `../nav.ts`: upcoming, calendar, notifications); until then the page isn't listed.
 */
import type { WatchPageKey } from "../nav";

export const BUILT: readonly WatchPageKey[] = ["upcoming", "calendar", "notifications"];
