import type { PlaybackContext, PlaySource, PlaySourceKind } from "@/lib/player/types";
import { sourceOfContext } from "@/lib/player/queue";

/** Pages that say where something was played from (their first matching prefix). */
const PAGES: [prefix: string, kind: PlaySourceKind][] = [
  ["/search", "search"],
  ["/discover", "discover"],
  ["/mixes", "mix"],
  ["/artists", "artist_page"],
  ["/watch", "watch"],
  ["/blends", "blend"],
  ["/time-machine", "time_machine"],
  ["/eras", "time_machine"],
  ["/insights", "insights"],
  ["/stats", "insights"],
  ["/rewind", "insights"],
  ["/recent", "history"],
  ["/playlists", "playlist"],
  ["/smart-playlists", "playlist"],
  ["/imports", "import"],
  ["/migration", "import"],
  ["/modules", "module"],
  ["/library", "library"],
  ["/albums", "library"],
  ["/liked", "library"],
  ["/collections", "library"],
  ["/genres", "library"],
  ["/moods", "library"],
  ["/languages", "library"],
  ["/tags", "library"],
  ["/compositions", "library"],
  ["/versions", "library"],
  ["/compilations", "library"],
  ["/lyrics", "library"],
  ["/quality", "library"],
  ["/downloads", "library"],
  ["/tracks", "library"],
  ["/your-library", "library"],
];

/**
 * What a play is started from (Phase 43): what its context says by itself (a mix, a search…), else the page the
 * listener is on, else nothing: an unknown source stays unknown.
 */
export function sourceHere(context: PlaybackContext | null | undefined, pathname = typeof window === "undefined" ? "" : window.location.pathname): PlaySource | null {
  const said = sourceOfContext(context);
  if (said) return said;
  const page = PAGES.find(([prefix]) => pathname === prefix || pathname.startsWith(`${prefix}/`));
  return page ? { kind: page[1] } : null;
}
