/**
 * Sonara Watch (Phase 37): the Watch center pages WM has built. WM owns this file and adds a page's key here
 * once the page works (its entries in `../nav.ts`: playlists, videos); until then the page isn't listed.
 */
import type { WatchPageKey } from "../nav";

export const BUILT: readonly WatchPageKey[] = ["playlists", "videos"];
