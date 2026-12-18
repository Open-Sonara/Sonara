import type { TrackLoudness, TrackLyricsState } from "@/lib/api/types";
import type { Availability } from "@/lib/storage/types";
import type { PlayerSegment } from "./segment";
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
  /** Phase 18: the song this recording performs (keeps versions apart when shuffling). */
  composition_id?: string | null;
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
  /** Marked explicit (the "E" next to the title). */
  explicit?: boolean | null;
  /** Phase 8: position on its album (crossfade skips consecutive album tracks). */
  track_number?: number | null;
  disc_number?: number | null;
  /** Phase 8: normalization gain (null = unknown, play at unity). */
  loudness?: TrackLoudness | null;
  /** Phase 8: the original's bit depth, for the quality badge. */
  bit_depth?: number | null;
  /** Phase 8: stored lyrics state, for the lyrics button. */
  lyrics?: TrackLyricsState;
  /** Phase 20: a part of a compilation; plays this span of the original's stream. */
  segment?: PlayerSegment | null;
  /** Phase 31: whether the file can be read now (absent when the server stores everything locally). */
  availability?: Availability;
  /** Phase 34: the original file's stable media key (absent on older servers). */
  media_key?: string;
}

/** What a queue was started from, reported with queue sync and listening events. */
export interface PlaybackContext {
  type: "album" | "artist" | "playlist" | "liked" | "search" | "history" | "library" | "collection" | string;
  id: string | null;
}

/** Phase 43: what can start a track, as the server knows it (`SOURCE_KINDS` in services/play_reports.py). */
export type PlaySourceKind =
  | "mix"
  | "radio"
  | "autoplay"
  | "discover"
  | "related"
  | "artist_page"
  | "search"
  | "blend"
  | "watch"
  | "time_machine"
  | "flow"
  | "module"
  | "shared_playlist"
  | "playlist"
  | "import"
  | "library"
  | "history"
  | "insights"
  | "other";

/** What put a track into the queue, apart from the list it's in (that's the {@link PlaybackContext}). */
export interface PlaySource {
  kind: PlaySourceKind;
  /** Which one, for kinds with several: a mix, a station ("track:<id>"). At most 96 characters. */
  ref?: string;
}

/** A queue slot. `uid` distinguishes repeated occurrences of the same track. */
export interface QueueEntry {
  uid: string;
  track: Track;
  /** Absent: not known (a queue from an older server or another device). */
  source?: PlaySource;
}

export type RepeatMode = "off" | "all" | "one";

export type PlaybackStatus = "idle" | "loading" | "ready" | "buffering" | "error";

export function artistNames(track: Pick<Track, "artists">): string {
  return track.artists.map((a) => a.name).join(", ");
}

/** Context types the server stores with the queue and plays; anything else (genre, radio, mix…) stays client-side. */
const SERVER_CONTEXT_TYPES = new Set(["album", "artist", "playlist", "liked", "search", "queue", "collection", "blend"]);
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** The context as the API accepts it, or null for client-only contexts. */
export function serverContext(context: PlaybackContext | null | undefined): PlaybackContext | null {
  if (!context || !SERVER_CONTEXT_TYPES.has(context.type)) return null;
  return { type: context.type, id: context.id && UUID.test(context.id) ? context.id : null };
}
