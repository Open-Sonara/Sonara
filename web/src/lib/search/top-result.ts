import type { Album, ApiTrack, Artist, SearchResults } from "@/lib/api/types";

export type TopResult = { kind: "track"; track: ApiTrack } | { kind: "album"; album: Album } | { kind: "artist"; artist: Artist };

/** The search's top result with its item, or null (no top result, or it isn't in the lists the page got). */
export function topResultOf(data: Pick<SearchResults, "tracks" | "albums" | "artists" | "top">): TopResult | null {
  const top = data.top;
  if (!top) return null;
  if (top.kind === "track") {
    const track = data.tracks.find((t) => t.id === top.id);
    return track ? { kind: "track", track } : null;
  }
  if (top.kind === "album") {
    const album = data.albums.find((a) => a.id === top.id);
    return album ? { kind: "album", album } : null;
  }
  const artist = data.artists.find((a) => a.id === top.id);
  return artist ? { kind: "artist", artist } : null;
}
