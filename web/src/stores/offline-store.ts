import { create } from "zustand";
import type { OfflineCollection } from "@/lib/offline/bookkeeping";

export interface OfflineState {
  /** The server allows offline downloads (features.offline_downloads). */
  enabled: boolean;
  supported: boolean;
  unsupportedReason: string | null;
  /** The browser can reach the network. */
  online: boolean;
  collections: OfflineCollection[];
  /** Saved tracks: id → size in bytes. */
  sizes: Map<string, number>;
  /** Downloads in progress, per collection key. */
  progress: Record<string, { done: number; total: number }>;
  set: (patch: Partial<Omit<OfflineState, "set">>) => void;
}

export const useOfflineStore = create<OfflineState>()((set) => ({
  enabled: false,
  supported: false,
  unsupportedReason: null,
  online: typeof navigator === "undefined" ? true : navigator.onLine,
  collections: [],
  sizes: new Map(),
  progress: {},
  set: (patch) => set(patch),
}));

/** True when this browser is offline: only saved tracks can play. */
export const selectOffline = (s: OfflineState) => !s.online;

/** Whether a track can play right now (online, or saved for offline). */
export function playableNow(trackId: string): boolean {
  const s = useOfflineStore.getState();
  return s.online || s.sizes.has(trackId);
}
