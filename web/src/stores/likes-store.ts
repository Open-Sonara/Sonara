import { create } from "zustand";

/**
 * Optimistic, session-wide liked state for tracks. API responses carry
 * `liked`; once the user toggles a track here, this value wins everywhere
 * (rows, player bar, queue) until the page reloads.
 */
interface LikesState {
  tracks: Record<string, boolean>;
  setTrack: (id: string, liked: boolean) => void;
  clear: () => void;
}

export const useLikesStore = create<LikesState>()((set) => ({
  tracks: {},
  setTrack: (id, liked) => set((s) => ({ tracks: { ...s.tracks, [id]: liked } })),
  clear: () => set({ tracks: {} }),
}));

export function useTrackLiked(id: string | null | undefined, fallback = false): boolean {
  return useLikesStore((s) => (id ? (s.tracks[id] ?? fallback) : false));
}
