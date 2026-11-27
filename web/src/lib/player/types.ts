export interface TrackArtist {
  id: string;
  name: string;
}

export interface TrackAlbum {
  id: string;
  title: string;
}

export type TrackPlayability = "native" | "some_browsers" | "requires_transcoding";

export interface Track {
  id: string;
  title: string;
  artists: TrackArtist[];
  album: TrackAlbum | null;
  duration_ms: number;
  artwork_url: string | null;
  stream_url: string;
  /** How browsers can play the original file (absent = native). */
  playability?: TrackPlayability;
  /** Liked state when the track was queued; the likes store has the live value. */
  liked?: boolean;
}

/** What a queue was started from, reported with queue sync and listening events. */
export interface PlaybackContext {
  type: "album" | "artist" | "playlist" | "liked" | "search" | "history" | "library" | string;
  id: string | null;
}

/** A queue slot. `uid` distinguishes repeated occurrences of the same track. */
export interface QueueEntry {
  uid: string;
  track: Track;
}

export type RepeatMode = "off" | "all" | "one";

export type PlaybackStatus = "idle" | "loading" | "ready" | "buffering" | "error";

export function artistNames(track: Pick<Track, "artists">): string {
  return track.artists.map((a) => a.name).join(", ");
}

/** Context types the server stores with the queue and plays; anything else (genre, radio, mix…) stays client-side. */
const SERVER_CONTEXT_TYPES = new Set(["album", "artist", "playlist", "liked", "search", "queue"]);
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** The context as the API accepts it, or null for client-only contexts. */
export function serverContext(context: PlaybackContext | null | undefined): PlaybackContext | null {
  if (!context || !SERVER_CONTEXT_TYPES.has(context.type)) return null;
  return { type: context.type, id: context.id && UUID.test(context.id) ? context.id : null };
}
