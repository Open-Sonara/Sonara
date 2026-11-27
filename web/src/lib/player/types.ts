export interface TrackArtist {
  id: string;
  name: string;
}

export interface TrackAlbum {
  id: string;
  title: string;
}

export interface Track {
  id: string;
  title: string;
  artists: TrackArtist[];
  album: TrackAlbum | null;
  duration_ms: number;
  artwork_url: string | null;
  stream_url: string;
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
