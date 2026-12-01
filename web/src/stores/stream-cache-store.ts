import { create } from "zustand";
import {
  DEFAULT_STREAM_CACHE,
  NO_USAGE,
  normalizeStreamCacheConfig,
  readStreamCacheSettings,
  writeStreamCacheSettings,
  type StreamCacheConfig,
  type StreamCacheUsage,
} from "@/lib/offline/stream-cache";

/** Phase 34: the streaming cache's settings on this device for the account signed in, and what it holds. */
interface StreamCacheState {
  account: string | null;
  config: StreamCacheConfig;
  pinned: string[];
  /** The browser can run it (secure context, service worker, Cache Storage). */
  supported: boolean;
  /** The server lets listeners keep music on their devices (features.offline_downloads with library.stream). */
  allowed: boolean;
  usage: StreamCacheUsage;
  /** Reads this device's settings for the account (the defaults, with the cache off, for none). */
  load: (account: string | null) => void;
  update: (patch: Partial<StreamCacheConfig>) => void;
  setPinned: (trackId: string, pinned: boolean) => void;
  set: (patch: Partial<Pick<StreamCacheState, "supported" | "allowed" | "usage">>) => void;
}

export const useStreamCacheStore = create<StreamCacheState>()((set, get) => ({
  account: null,
  config: DEFAULT_STREAM_CACHE,
  pinned: [],
  supported: false,
  allowed: false,
  usage: NO_USAGE,
  load: (account) => {
    const settings = readStreamCacheSettings(account);
    set({ account, config: settings.config, pinned: settings.pinned, usage: account === get().account ? get().usage : NO_USAGE });
  },
  update: (patch) => {
    const { account, pinned } = get();
    const config = normalizeStreamCacheConfig({ ...get().config, ...patch });
    set({ config });
    if (account) writeStreamCacheSettings(account, { config, pinned });
  },
  setPinned: (trackId, on) => {
    const { account, config } = get();
    const id = trackId.toLowerCase();
    const pinned = on ? [...new Set([...get().pinned, id])] : get().pinned.filter((p) => p !== id);
    set({ pinned });
    if (account) writeStreamCacheSettings(account, { config, pinned });
  },
  set: (patch) => set(patch),
}));

/** The streaming cache is on and works here: the browser supports it, the server allows it, the listener turned it on. */
export const selectStreamCacheActive = (s: Pick<StreamCacheState, "account" | "supported" | "allowed" | "config">): boolean =>
  Boolean(s.account && s.supported && s.allowed && s.config.enabled);
