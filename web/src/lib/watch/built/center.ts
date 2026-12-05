/**
 * Sonara Watch (Phase 37): the Watch center pages WX has built. WX owns this file and adds a page's key here
 * once the page works (its entries in `../nav.ts`: overview, artists, releases, activity, settings); until then the page isn't listed.
 */
import type { WatchPageKey } from "../nav";

export const BUILT: readonly WatchPageKey[] = ["overview", "artists", "releases", "activity", "settings"];
