/**
 * Phase 32: what the audio engine lets a music video do, so the song and its video can hand playback to each other
 * without a pause. The engine registers itself here when it mounts; the web app's video stage drives the handoff
 * (lib/videos/handoff). Without a registered engine nothing hands over, and opening a video pauses the song as
 * before. No framework imports: the desktop app copies this file with the engine.
 */

/** A fade's shape: progress 0–1 → share of the way from the start level to the target. Linear when omitted. */
export type FadeShape = (progress: number) => number;

/** A video's sound: its <video> element, or an embedded player's own volume and mute. */
export interface VideoOutput {
  /** The <video> element of a local or server-hosted video, routed through the engine's Web Audio graph when it runs. */
  element: HTMLMediaElement | null;
  /** Mutes or unmutes the video (also when its sound goes through Web Audio, so its own controls show the state). */
  setMuted(muted: boolean): void;
  /** Its volume, 0–1 with the person's volume and normalization in it, when the sound doesn't go through Web Audio. */
  setVolume(level: number): void;
}

/** The video's sound in the engine: levelled like a deck (volume, mute, normalization, the output device). */
export interface VideoSound {
  /** The video's own level, 0–1, reached over `seconds` (0: at once). */
  fade(level: number, seconds: number, shape?: FadeShape, done?: () => void): void;
  /** Keeps the video silent by muting it, which browsers always let play, until released. */
  hold(on: boolean): void;
  disconnect(): void;
}

/** A video that took over from the song: the engine leaves play/pause, seeks and the position to it. */
export interface VideoOwner {
  /** Seconds into the song the video is at (what the lyrics and the player follow). */
  position(): number;
  playing(): boolean;
  /** The engine moved to another track (next, previous, a new queue): the video gives up. */
  released(): void;
}

export interface SongState {
  /** Seconds into the song as the listener sees it (within the span for a part of a compilation). */
  position: number;
  paused: boolean;
  /** The deck has enough data to play on (readyState ≥ HAVE_FUTURE_DATA). */
  ready: boolean;
  /** The person's playback speed for songs. */
  rate: number;
}

export interface VideoEngine {
  song(): SongState;
  /** Fades the song's deck to `level` (0–1). */
  fadeSong(level: number, seconds: number, shape?: FadeShape, done?: () => void): void;
  /** Plays the song's deck, from `at` seconds when given, at its current level. */
  playSong(at: number | null): void;
  /** Pauses the song's deck without telling the player (a video owns playback). */
  pauseSong(): void;
  /** Moves the song's deck to `at` seconds without playing it. */
  seekSong(at: number): void;
  /** A short speed nudge to line the song up with the video; null goes back to the person's speed. */
  nudgeSong(rate: number | null): void;
  /** Sets (or clears, with null) the video that owns playback. */
  setOwner(owner: VideoOwner | null): void;
  /** Routes a video's sound like a deck's; it starts silent (level 0, held). */
  connectVideo(output: VideoOutput): VideoSound;
  /** Buffers the next song now (a video is near its end). */
  preloadNext(): void;
  /**
   * The video reached its end: on to the next song. With `seconds` > 0 it crossfades in over that time, but only
   * when the next song is buffered (false otherwise, nothing done); with 0 it starts at once (gapless when buffered).
   */
  nextFromVideo(seconds: number): boolean;
  /** Counts time watched in a video of the same recording as listening to the song. */
  reportProgress(position: number): void;
}

let engine: VideoEngine | null = null;

export function setVideoEngine(next: VideoEngine | null): void {
  engine = next;
}

export function videoEngine(): VideoEngine | null {
  return engine;
}
