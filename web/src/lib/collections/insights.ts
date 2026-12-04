/**
 * Sonara Collections (Phase 35): the collection insights Rewind reports carry under `collection_insights`, apart
 * from the listening cards. They're about collecting, never listening, and stay off share cards unless the person
 * adds them. Not desktop-synced; no `next/*` imports.
 */

export interface CollectionInsight {
  type: string;
  [key: string]: unknown;
}

/** Collection insights a person can turn off one by one (`preferences.rewind.hidden_cards`), with what each shows. */
export const COLLECTION_INSIGHTS: { type: string; label: string; description: string }[] = [
  { type: "collection_albums_completed", label: "Albums completed", description: "Albums you completed collecting in the period." },
  { type: "collection_artists_monitored", label: "Artists monitored", description: "Artists you started monitoring." },
  { type: "collection_recordings_acquired", label: "Recordings acquired", description: "Missing recordings acquired and verified for your collections." },
  { type: "collection_largest_completed", label: "Largest completed collection", description: "The biggest collection you completed." },
  { type: "collection_top_artist", label: "Most collected artist", description: "The artist with the most recordings that joined your collections." },
  { type: "collection_top_genre", label: "Most collected genre", description: "The genre most of those recordings share." },
  { type: "collection_alternative_type", label: "Favorite kind of version", description: "The kind of alternative recording you collected most." },
  { type: "collection_duplicates_avoided", label: "Duplicates avoided", description: "Downloads skipped because the library already had the recording." },
  { type: "collection_growth", label: "Collection growth", description: "Recordings that joined your collections, month by month." },
  { type: "collection_new_favorites", label: "New favorites", description: "Recordings that joined your collections and that you then liked." },
];

const n = (value: unknown): number => (typeof value === "number" ? value : 0);
const plural = (count: number, word: string, many = `${word}s`) => `${count.toLocaleString("en-US")} ${count === 1 ? word : many}`;

/** One insight in words: a title, the main value and a detail line. Unknown types are left out (null). */
export function insightText(card: CollectionInsight): { title: string; value: string; detail: string } | null {
  switch (card.type) {
    case "collection_albums_completed": {
      const examples = Array.isArray(card.examples) ? (card.examples as { name?: string }[]).map((e) => e.name).filter(Boolean) : [];
      return { title: "Albums you completed collecting", value: plural(n(card.count), "album"), detail: examples.join(", ") };
    }
    case "collection_artists_monitored":
      return { title: "Artists you started monitoring", value: plural(n(card.count), "artist"), detail: "" };
    case "collection_recordings_acquired":
      return { title: "Missing recordings found", value: plural(n(card.count), "recording"), detail: "Acquired and verified for your collections" };
    case "collection_largest_completed":
      return { title: "Largest collection completed", value: String(card.name ?? "A collection"), detail: plural(n(card.recordings), "recording") };
    case "collection_top_artist":
      return { title: "Most collected artist", value: String((card.artist as { name?: string } | undefined)?.name ?? "An artist"), detail: plural(n(card.recordings), "recording") };
    case "collection_top_genre":
      return { title: "Most collected genre", value: String(card.genre ?? ""), detail: plural(n(card.recordings), "recording") };
    case "collection_alternative_type":
      return { title: "Favorite kind of version to collect", value: String(card.name ?? card.slug ?? ""), detail: plural(n(card.recordings), "recording") };
    case "collection_duplicates_avoided":
      return { title: "Duplicate downloads avoided", value: plural(n(card.count), "download"), detail: "The library already had them" };
    case "collection_growth": {
      const months = Array.isArray(card.months) ? (card.months as { month: string; recordings: number }[]) : [];
      return { title: "Your collections grew", value: plural(n(card.total), "recording"), detail: months.map((m) => `${m.month}: ${m.recordings}`).join(" · ") };
    }
    case "collection_new_favorites": {
      const tracks = Array.isArray(card.tracks) ? (card.tracks as { title?: string }[]).map((t) => t.title).filter(Boolean) : [];
      return { title: "Collected, then loved", value: plural(n(card.count), "recording"), detail: tracks.join(", ") };
    }
    default:
      return null;
  }
}

/** The line a share card may add when its owner chooses to include what they collected (never by default). */
export function collectionShareLine(cards: readonly CollectionInsight[] | null | undefined): string | null {
  const albums = cards?.find((c) => c.type === "collection_albums_completed");
  if (albums && n(albums.count) > 0) return `${plural(n(albums.count), "album")} completed collecting`;
  const acquired = cards?.find((c) => c.type === "collection_recordings_acquired");
  if (acquired && n(acquired.count) > 0) return `${plural(n(acquired.count), "recording")} collected`;
  return null;
}
