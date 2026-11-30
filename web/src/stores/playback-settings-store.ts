import { create } from "zustand";
import { DEFAULT_PLAYBACK, applyPlaybackPatch, type PlaybackPrefs, type SleepTimer } from "@/lib/player/sound";

interface PlaybackSettingsState {
  /** The listener's sound settings (mirrors preferences.playback; changes apply immediately). */
  prefs: PlaybackPrefs;
  /** True once loaded from the server, so the engine doesn't apply defaults over saved values. */
  loaded: boolean;
  /** Codecs this browser can play, sent as `formats=` on stream URLs. */
  formats: string[];
  sleep: SleepTimer;
  /** A speed for the moment (the lyrics sync editor slows the song down), over `prefs.speed`; never saved. */
  speedOverride: number | null;
  /** A local change is waiting to be saved; server copies don't overwrite it meanwhile. */
  dirty: boolean;
  setDirty: (dirty: boolean) => void;
  setPrefs: (prefs: PlaybackPrefs, loaded?: boolean) => void;
  patch: (patch: Partial<PlaybackPrefs>) => void;
  setFormats: (formats: string[]) => void;
  setSleep: (sleep: SleepTimer) => void;
  setSpeedOverride: (speed: number | null) => void;
}

export const usePlaybackSettings = create<PlaybackSettingsState>()((set) => ({
  prefs: DEFAULT_PLAYBACK,
  loaded: false,
  formats: [],
  sleep: null,
  speedOverride: null,
  dirty: false,
  setDirty: (dirty) => set({ dirty }),
  setPrefs: (prefs, loaded = true) => set({ prefs, loaded }),
  patch: (patch) => set((s) => ({ prefs: applyPlaybackPatch(s.prefs, patch) })),
  setFormats: (formats) => set({ formats }),
  setSleep: (sleep) => set({ sleep }),
  setSpeedOverride: (speedOverride) => set({ speedOverride }),
}));

/** The speed playing now: a temporary override, else the listener's setting. */
export function effectiveSpeed(state: Pick<PlaybackSettingsState, "prefs" | "speedOverride"> = usePlaybackSettings.getState()): number {
  return state.speedOverride ?? state.prefs.speed;
}
