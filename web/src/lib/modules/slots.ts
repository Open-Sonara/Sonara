import type { ModuleSlot, ModuleSlotContext, ModuleSlotName, UiBlock } from "@/lib/api/types";

/** The context each place passes (MODULES.md "Slots"); the server also sends it with each item as `context`. */
export const SLOT_CONTEXT: Record<ModuleSlotName, ModuleSlotContext | null> = {
  "home.top": null,
  "home.bottom": null,
  "library.top": null,
  "search.top": null,
  "stats.top": null,
  "stats.bottom": null,
  "queue.top": null,
  "album.header": "album_id",
  "album.footer": "album_id",
  "artist.header": "artist_id",
  "artist.footer": "artist_id",
  "playlist.header": "playlist_id",
  "playlist.footer": "playlist_id",
  "track.details": "track_id",
  "now_playing.top": "track_id",
  "now_playing.bottom": "track_id",
  "player.extra": "track_id",
  "full_screen.bottom": "track_id",
};

/** `player.extra` is a small space: only these blocks are drawn there. */
export const PLAYER_EXTRA_BLOCKS: readonly UiBlock["type"][] = ["badge", "link", "button"];

/**
 * The query parameters for a slot item: exactly its own context (`{ album_id }`), `{}` for places without one, or
 * null when the place doesn't have the id it needs yet (nothing is asked then).
 */
export function slotContextParams(item: Pick<ModuleSlot, "slot" | "context">, ids: Partial<Record<ModuleSlotContext, string | null | undefined>>): Partial<Record<ModuleSlotContext, string>> | null {
  const wanted = item.context !== undefined ? item.context : (SLOT_CONTEXT[item.slot] ?? null);
  if (!wanted) return {};
  const value = ids[wanted];
  return value ? { [wanted]: value } : null;
}

/** How often to refresh a slot's content: the page's `refresh_s`, else the item's (at least 30 s), else never. */
export function slotRefreshMs(pageRefresh: number | null | undefined, itemRefresh: number | null | undefined): number | false {
  const s = pageRefresh ?? itemRefresh;
  return s && s >= 30 ? s * 1000 : false;
}
