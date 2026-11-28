import { create } from "zustand";
import { DEFAULT_PLAYBACK, type PlaybackPrefs, type SleepTimer } from "@/lib/player/sound";

interface PlaybackSettingsState {
  /** The listener's sound settings (mirrors preferences.playback; changes apply immediately). */
  prefs: PlaybackPrefs;
  /** True once loaded from the server, so the engine doesn't apply defaults over saved values. */
  loaded: boolean;
  /** Codecs this browser can play, sent as `formats=` on stream URLs. */
  formats: string[];
  sleep: SleepTimer;
  /** A local change is waiting to be saved; server copies don't overwrite it meanwhile. */
  dirty: boolean;
  setDirty: (dirty: boolean) => void;
  setPrefs: (prefs: PlaybackPrefs, loaded?: boolean) => void;
  patch: (patch: Partial<PlaybackPrefs>) => void;
  setFormats: (formats: string[]) => void;
  setSleep: (sleep: SleepTimer) => void;
}

export const usePlaybackSettings = create<PlaybackSettingsState>()((set) => ({
  prefs: DEFAULT_PLAYBACK,
  loaded: false,
  formats: [],
  sleep: null,
  dirty: false,
  setDirty: (dirty) => set({ dirty }),
  setPrefs: (prefs, loaded = true) => set({ prefs, loaded }),
  patch: (patch) => set((s) => ({ prefs: { ...s.prefs, ...patch } })),
  setFormats: (formats) => set({ formats }),
  setSleep: (sleep) => set({ sleep }),
}));
