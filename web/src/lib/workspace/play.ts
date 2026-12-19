"use client";

import { toast } from "sonner";
import { albumsApi, favoritesApi, playlistsApi, tracksApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import type { ApiTrack, LibraryEntry } from "@/lib/api/types";
import { blendsApi } from "@/lib/blend/api";
import { playTracks } from "@/lib/library/play";
import type { PlaySource } from "@/lib/player/types";

const LIMIT = 500;

async function tracksFor(entry: LibraryEntry): Promise<ApiTrack[]> {
  switch (entry.kind) {
    case "liked":
      return (await favoritesApi.tracks({ limit: LIMIT })).items.map((i) => i.track).filter((t): t is ApiTrack => Boolean(t));
    case "playlist":
    case "smart_playlist":
      return (await playlistsApi.entries(entry.id!, { limit: LIMIT })).items.map((i) => i.track).filter((t): t is ApiTrack => Boolean(t));
    case "blend": // what you may hear of it, in its order (the server lists "play" once the Blend has a playlist)
      return (await blendsApi.tracks(entry.id!)).items.filter((i) => i.playable).map((i) => i.track).filter((t): t is ApiTrack => Boolean(t));
    case "album":
      return (await albumsApi.get(entry.id!)).tracks;
    case "artist":
      return (await tracksApi.list({ artist_id: entry.id!, limit: LIMIT })).items;
    case "genre":
      return (await tracksApi.list({ genre_id: entry.id!, limit: LIMIT } as never)).items;
    default:
      return [];
  }
}

/** The sidebar is on every page, so the page doesn't say what is played from it. */
function sourceOf(entry: LibraryEntry): PlaySource {
  if (entry.kind === "playlist" || entry.kind === "smart_playlist") return { kind: "playlist", ref: entry.id ?? undefined };
  return { kind: entry.kind === "blend" ? "blend" : "library" };
}

/** Plays (or shuffles) a library entry with the normal player. */
export async function playEntry(entry: LibraryEntry, shuffle = false): Promise<void> {
  try {
    const tracks = await tracksFor(entry);
    if (tracks.length === 0) {
      toast.info(`“${entry.title}” has nothing to play.`);
      return;
    }
    const type = entry.kind === "liked" ? "liked" : entry.kind === "smart_playlist" ? "playlist" : entry.kind;
    playTracks(tracks, 0, { context: { type: type as never, id: entry.id }, shuffle, source: sourceOf(entry) });
  } catch (error) {
    toast.error(errorMessage(error, `Couldn’t play “${entry.title}”.`));
  }
}
