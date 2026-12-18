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
  ["/subscriptions", "library"],
  ["/review", "library"],
  ["/manage", "library"],
  ["/wishlist", "library"],
  ["/tracks", "library"],
  ["/your-library", "library"],
];

const ID = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;

/** An artist's page opened from the related artists of another one's. */
export function relatedArtistHref(artistId: string, from: string): string {
  return `/artists/${artistId}?from=${encodeURIComponent(from)}`;
}

/**
 * What a list says by itself (its context): a mix, a station, a search, a module's list, or the suggestions of Time Machine
 * (`recommendations:<period>:<mode>`, with the mode as their name). Null for a list that can be played from anywhere.
 */
export function sourceOfList(context: PlaybackContext | null | undefined): PlaySource | null {
  if (context?.type === "timemachine") {
    const mode = /^recommendations:.*:([a-z_]+)$/.exec(context.id ?? "")?.[1];
    if (mode && mode !== "authentic") return { kind: "time_machine", ref: mode }; // authentic: what you played then
  }
  if (context?.type === "module") return { kind: "module" };
  return sourceOfContext(context);
}

/** Which of the pages with a kind of their own it is, where Insights tells them apart. */
function sourceOfPage(kind: PlaySourceKind, name: string | undefined, search: string): PlaySource {
  if (kind === "artist_page") {
    const from = new URLSearchParams(search).get("from");
    if (name && from && ID.test(from)) return { kind: "related", ref: `artist:${from}` };
  }
  if (name && (kind === "mix" || (kind === "playlist" && ID.test(name)))) return { kind, ref: name.slice(0, 96) };
  return { kind };
}

function decoded(part: string): string {
  try {
    return decodeURIComponent(part);
  } catch {
    return part;
  }
}

/**
 * What a play is started from (Phase 43): what its context says by itself (a mix, a search…), else the page the
 * listener is on, else nothing: an unknown source stays unknown.
 */
export function sourceHere(
  context: PlaybackContext | null | undefined,
  pathname = typeof window === "undefined" ? "" : window.location.pathname,
  search = typeof window === "undefined" ? "" : window.location.search,
): PlaySource | null {
  const said = sourceOfList(context);
  if (said) return said;
  const page = PAGES.find(([prefix]) => pathname === prefix || pathname.startsWith(`${prefix}/`));
  if (!page) return null;
  const name = pathname.slice(page[0].length + 1).split("/")[0];
  return sourceOfPage(page[1], name ? decoded(name) : undefined, search);
}

/** Every page `sourceHere` knows, for the test that no page is forgotten. */
export const SOURCE_PAGES: readonly string[] = PAGES.map(([prefix]) => prefix);
