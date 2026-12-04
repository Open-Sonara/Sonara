import type { InSonara } from "@/lib/api/types";

/**
 * What a listed playlist already in Sonara says ("Imported as …") and where its name links: the Sonara playlist, or the
 * import or subscription while there is no playlist (an import not finished, a subscription whose playlist was deleted).
 */
export function inSonaraLink(value: InSonara): { prefix: string; href: string } {
  if (value.status === "importing") return { prefix: "Import not finished:", href: `/imports/${value.import_id}` };
  const prefix = value.status === "monitored" ? "Monitored as" : "Imported as";
  if (value.playlist_id) return { prefix, href: `/playlists/${value.playlist_id}` };
  return { prefix, href: value.subscription_id ? `/subscriptions/${value.subscription_id}` : `/imports/${value.import_id}` };
}

/**
 * The playlists to list: those not in Sonara yet, or every one when imported ones are shown; and how many are already in
 * Sonara (imported, being imported or monitored).
 */
export function listedPlaylists<T extends { in_sonara?: InSonara | null }>(items: T[], showImported: boolean): { shown: T[]; imported: number } {
  const imported = items.filter((p) => p.in_sonara).length;
  return { shown: showImported ? items : items.filter((p) => !p.in_sonara), imported };
}
