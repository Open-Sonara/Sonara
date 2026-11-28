import { create } from "zustand";
import type { VideoLink } from "@/lib/api/types";

export interface ActiveVideo {
  trackId: string;
  link: VideoLink;
  /** Seconds into the video to start at. */
  startS: number;
  /** True when it's the same recording, so audio and video line up (sync offset applied). */
  seamless: boolean;
}

interface VideoState {
  active: ActiveVideo | null;
  theater: boolean;
  open: (active: ActiveVideo) => void;
  close: () => void;
  setTheater: (theater: boolean) => void;
}

/** The one video surface. Audio and video never play at the same time: opening a video pauses audio. */
export const useVideoStore = create<VideoState>()((set) => ({
  active: null,
  theater: false,
  open: (active) => set({ active }),
  close: () => set({ active: null }),
  setTheater: (theater) => set({ theater }),
}));
