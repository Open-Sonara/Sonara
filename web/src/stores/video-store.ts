import { create } from "zustand";
import type { VideoLink } from "@/lib/api/types";

export interface ActiveVideo {
  trackId: string;
  link: VideoLink;
  /** Seconds into the video to start at. */
  startS: number;
  /** True when it's the same recording, so audio and video line up (sync offset applied). */
  seamless: boolean;
  /**
   * Phase 32: the song keeps playing until the video plays in time, then hands over to it with a crossfade (and back).
   * Set by `openVideo` when the app's video stage can do that; otherwise opening a video pauses the song.
   */
  handoff?: boolean;
  /** Phase 32: the queue entry the video belongs to (the handoff ends when the queue moves to another one). */
  uid?: string;
  /** Set by the store: tells one opening from the next, even of the same video. */
  openId?: number;
}

/**
 * Phase 32: where a handoff is. `loading` and `syncing`: the song plays while the video loads and lines up, muted;
 * `fading`: the song crossfades into the video; `video`: the video owns playback; `returning`: the song comes back
 * and crossfades in; `ending`: the video crossfades into the next song.
 */
export type HandoffPhase = "loading" | "syncing" | "fading" | "video" | "returning" | "ending";

let openings = 0;

interface VideoState {
  active: ActiveVideo | null;
  theater: boolean;
  /** Phase 32: the handoff's phase while one runs, null otherwise. */
  phase: HandoffPhase | null;
  open: (active: ActiveVideo) => void;
  close: () => void;
  setTheater: (theater: boolean) => void;
  setPhase: (phase: HandoffPhase | null) => void;
}

/**
 * The one video surface. The song and its video hand playback to each other (Phase 32: the song keeps playing until
 * the video plays in time); where that isn't possible (a video of another track, an embedded player without the
 * controls it needs, an app without the handoff), opening a video pauses the song, and the two never play together.
 */
export const useVideoStore = create<VideoState>()((set) => ({
  active: null,
  theater: false,
  phase: null,
  open: (active) => {
    openings += 1;
    set({ active: { ...active, openId: openings }, phase: null });
  },
  close: () => set({ active: null, phase: null }),
  setTheater: (theater) => set({ theater }),
  setPhase: (phase) => set({ phase }),
}));
