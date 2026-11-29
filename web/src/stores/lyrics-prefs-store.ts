import { create } from "zustand";
import { DEFAULT_LYRICS_PREFS, type LyricsPrefs } from "@/lib/player/lyrics-display";

interface LyricsPrefsState {
  /** The listener's lyrics display choices (mirrors preferences.lyrics; changes apply at once). */
  prefs: LyricsPrefs;
  /** A change is waiting to be saved: the server copy mustn't overwrite it meanwhile. */
  dirty: boolean;
  setPrefs: (prefs: LyricsPrefs) => void;
  patch: (patch: Partial<LyricsPrefs>) => void;
  setDirty: (dirty: boolean) => void;
}

export const useLyricsPrefsStore = create<LyricsPrefsState>()((set) => ({
  prefs: DEFAULT_LYRICS_PREFS,
  dirty: false,
  setPrefs: (prefs) => set({ prefs }),
  patch: (patch) => set((s) => ({ prefs: { ...s.prefs, ...patch } })),
  setDirty: (dirty) => set({ dirty }),
}));
