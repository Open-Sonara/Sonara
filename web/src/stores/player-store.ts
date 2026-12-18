import { create } from "zustand";
import { createJSONStorage, persist } from "zustand/middleware";
import { safeStorage } from "@/lib/utils/safe-storage";
import { indexAfterMove, moveItem, shuffled, toEntries } from "@/lib/player/queue";
import { separateVersionsOn, spreadVersions } from "@/lib/versions/versions";

import type { PlaybackContext, PlaybackStatus, PlaySource, QueueEntry, RepeatMode, Track } from "@/lib/player/types";

/** With the “keep versions apart” preference, recordings of one song are spread out (the current one stays first). */
function keepVersionsApart(order: QueueEntry[]): QueueEntry[] {
  return separateVersionsOn() ? spreadVersions(order, (e) => e.track.composition_id ?? null, 8, 1) : order;
}

/** Pressing "previous" later than this restarts the current track instead. */
export const RESTART_THRESHOLD_SECONDS = 3;

export interface PlayerData {
  /** Entries in play order (shuffled when `shuffle` is on). */
  queue: QueueEntry[];
  /** Entry uids in their un-shuffled order; mirrors `queue` when shuffle is off. */
  baseOrder: string[];
  /** Index into `queue` of the current entry, -1 when the queue is empty. */
  index: number;
  isPlaying: boolean;
  status: PlaybackStatus;
  error: string | null;
  /** Seconds. */
  currentTime: number;
  /** Seconds; 0 until known. */
  duration: number;
  /** Changes whenever the engine should jump to `time`. */
  seekRequest: { time: number; id: number } | null;
  volume: number;
  muted: boolean;
  shuffle: boolean;
  repeat: RepeatMode;
  /** What the queue was started from (album, playlist…). */
  context: PlaybackContext | null;
}

/** Phase 43: what put each track of a remembered queue there, in the tracks' order (nothing for those not known). */
export type EntrySources = readonly (PlaySource | null | undefined)[];

function entriesWithSources(tracks: Track[], sources: EntrySources | undefined): QueueEntry[] {
  return toEntries(tracks).map((entry, i) => (sources?.[i] ? { ...entry, source: sources[i] } : entry));
}

export interface PlayerActions {
  setQueue: (
    tracks: Track[],
    startIndex?: number,
    options?: { autoplay?: boolean; context?: PlaybackContext | null; source?: PlaySource | null },
  ) => void;
  /**
   * Replaces the queue with a remembered one (server queue) without playing:
   * the order is taken as-is (already shuffled if `shuffle`).
   */
  restoreQueue: (
    tracks: Track[],
    index: number,
    options: { positionSeconds: number; shuffle: boolean; repeat: RepeatMode; context: PlaybackContext | null; sources?: EntrySources },
  ) => void;
  /**
   * Takes a remembered queue (another device changed it) without touching playback: `tracks[keepAt]` is the song
   * playing here, and the current entry stays in its place as it is, so the song plays on without loading again.
   * Does nothing when `tracks[keepAt]` isn't the current song.
   */
  rebaseQueue: (
    tracks: Track[],
    keepAt: number,
    options: { shuffle: boolean; repeat: RepeatMode; context: PlaybackContext | null; sources?: EntrySources },
  ) => void;
  playNext: (tracks: Track | Track[], source?: PlaySource | null) => void;
  addToQueue: (tracks: Track | Track[], source?: PlaySource | null) => void;
  removeFromQueue: (uid: string) => void;
  /** New details of tracks in the queue (after an edit): titles, artists, covers change; playback doesn't. */
  updateTracks: (tracks: Track[]) => void;
  moveInQueue: (from: number, to: number) => void;
  /** Empties the queue and stops: nothing is playing afterwards. */
  clearQueue: () => void;
  /** "Clear queue": removes the songs coming up after the current one; the song playing (and what played before it) stays. */
  clearUpcoming: () => void;
  jumpTo: (index: number) => void;
  next: () => void;
  previous: () => void;
  handleEnded: () => void;
  play: () => void;
  pause: () => void;
  togglePlay: () => void;
  seek: (seconds: number) => void;
  seekBy: (deltaSeconds: number) => void;
  setVolume: (volume: number) => void;
  toggleMute: () => void;
  toggleShuffle: () => void;
  setRepeat: (mode: RepeatMode) => void;
  cycleRepeat: () => void;
  /** Engine callbacks */
  setProgress: (currentTime: number, duration?: number) => void;
  setStatus: (status: PlaybackStatus, error?: string | null) => void;
  setPlaying: (playing: boolean) => void;
  /** Clears the queue and playback state (keeps volume and modes). */
  reset: () => void;
}

export type PlayerState = PlayerData & PlayerActions;

export const initialPlayerData: PlayerData = {
  queue: [],
  baseOrder: [],
  index: -1,
  isPlaying: false,
  status: "idle",
  error: null,
  currentTime: 0,
  duration: 0,
  seekRequest: null,
  volume: 0.8,
  muted: false,
  shuffle: false,
  repeat: "off",
  context: null,
};

let seekCounter = 0;
function seekTo(time: number): PlayerData["seekRequest"] {
  seekCounter += 1;
  return { time, id: seekCounter };
}

function asArray(tracks: Track | Track[]): Track[] {
  return Array.isArray(tracks) ? tracks : [tracks];
}

/** State changes when switching to another entry. */
function moveTo(index: number, isPlaying: boolean): Partial<PlayerData> {
  return { index, isPlaying, currentTime: 0, duration: 0, status: "loading", error: null, seekRequest: null };
}

const clamp = (value: number, min: number, max: number) => Math.min(Math.max(value, min), max);

export const createPlayerStore = (random: () => number = Math.random) =>
  create<PlayerState>()(
    persist(
      (set, get) => ({
        ...initialPlayerData,

        setQueue: (tracks, startIndex = 0, options = {}) => {
          if (tracks.length === 0) {
            get().clearQueue();
            return;
          }
          const autoplay = options.autoplay ?? true;
          const context = options.context ?? null;
          const entries = toEntries(tracks, options.source);
          const start = clamp(Math.trunc(startIndex), 0, entries.length - 1);
          const baseOrder = entries.map((e) => e.uid);
          if (get().shuffle) {
            const current = entries[start];
            const rest = shuffled(entries.filter((_, i) => i !== start), random);
            set({ queue: keepVersionsApart([current, ...rest]), baseOrder, context, ...moveTo(0, autoplay) });
          } else {
            set({ queue: entries, baseOrder, context, ...moveTo(start, autoplay) });
          }
        },

        restoreQueue: (tracks, index, { positionSeconds, shuffle, repeat, context, sources }) => {
          if (tracks.length === 0) {
            set({ ...resetPlayback(), queue: [], baseOrder: [], shuffle, repeat, context: null });
            return;
          }
          const entries = entriesWithSources(tracks, sources);
          const start = clamp(Math.trunc(index), 0, entries.length - 1);
          const time = Math.max(0, positionSeconds);
          set({
            queue: entries,
            baseOrder: entries.map((e) => e.uid),
            shuffle,
            repeat,
            context,
            ...moveTo(start, false),
            currentTime: time,
            seekRequest: time > 0 ? seekTo(time) : null,
          });
        },

        rebaseQueue: (tracks, keepAt, { shuffle, repeat, context, sources }) => {
          const { queue, index } = get();
          const current = index >= 0 ? queue[index] : undefined;
          if (!current || keepAt < 0 || keepAt >= tracks.length || tracks[keepAt].id !== current.track.id) return;
          // It's the queue this device plays, changed elsewhere: what put its tracks there is still known here.
          const known = new Map(queue.filter((e) => e.source).map((e) => [e.track.id, e.source]));
          const entries = entriesWithSources(tracks, tracks.map((t, i) => sources?.[i] ?? known.get(t.id)));
          entries[keepAt] = current;
          set({ queue: entries, baseOrder: entries.map((e) => e.uid), index: keepAt, shuffle, repeat, context });
        },

        playNext: (tracks, source) => {
          const entries = toEntries(asArray(tracks), source);
          if (entries.length === 0) return;
          const { queue, baseOrder, index } = get();
          if (queue.length === 0) {
            set({ queue: entries, baseOrder: entries.map((e) => e.uid), ...moveTo(0, false) });
            return;
          }
          const uids = entries.map((e) => e.uid);
          const nextQueue = [...queue.slice(0, index + 1), ...entries, ...queue.slice(index + 1)];
          const currentUid = queue[index]?.uid;
          const basePos = currentUid ? baseOrder.indexOf(currentUid) : -1;
          const nextBase =
            basePos === -1
              ? [...baseOrder, ...uids]
              : [...baseOrder.slice(0, basePos + 1), ...uids, ...baseOrder.slice(basePos + 1)];
          set({ queue: nextQueue, baseOrder: nextBase });
        },

        addToQueue: (tracks, source) => {
          const entries = toEntries(asArray(tracks), source);
          if (entries.length === 0) return;
          const { queue, baseOrder } = get();
          const uids = entries.map((e) => e.uid);
          if (queue.length === 0) {
            set({ queue: entries, baseOrder: uids, ...moveTo(0, false) });
            return;
          }
          set({ queue: [...queue, ...entries], baseOrder: [...baseOrder, ...uids] });
        },

        updateTracks: (tracks) => {
          const byId = new Map(tracks.map((t) => [t.id, t]));
          const { queue } = get();
          if (!queue.some((e) => byId.has(e.track.id))) return;
          set({
            queue: queue.map((e) => {
              const fresh = byId.get(e.track.id);
              // The stream (and a compilation part's place in its file) stay as they are: the queue entry keeps playing.
              return fresh ? { ...e, track: { ...e.track, ...fresh, stream_url: e.track.stream_url, segment: e.track.segment } } : e;
            }),
          });
        },

        removeFromQueue: (uid) => {
          const { queue, baseOrder, index, isPlaying } = get();
          const removeAt = queue.findIndex((e) => e.uid === uid);
          if (removeAt === -1) return;
          const nextQueue = queue.filter((e) => e.uid !== uid);
          const nextBase = baseOrder.filter((u) => u !== uid);
          if (nextQueue.length === 0) {
            set({ ...resetPlayback(), queue: [], baseOrder: [] });
            return;
          }
          if (removeAt < index) {
            set({ queue: nextQueue, baseOrder: nextBase, index: index - 1 });
          } else if (removeAt === index) {
            const atEnd = index >= nextQueue.length;
            set({
              queue: nextQueue,
              baseOrder: nextBase,
              ...moveTo(atEnd ? nextQueue.length - 1 : index, atEnd ? false : isPlaying),
            });
          } else {
            set({ queue: nextQueue, baseOrder: nextBase });
          }
        },

        moveInQueue: (from, to) => {
          const { queue, index, shuffle } = get();
          if (from === to || from < 0 || to < 0 || from >= queue.length || to >= queue.length) return;
          const nextQueue = moveItem(queue, from, to);
          set({
            queue: nextQueue,
            index: indexAfterMove(index, from, to),
            ...(shuffle ? {} : { baseOrder: nextQueue.map((e) => e.uid) }),
          });
        },

        clearQueue: () => set({ ...resetPlayback(), queue: [], baseOrder: [], context: null }),

        clearUpcoming: () => {
          const { queue, baseOrder, index } = get();
          // Nothing is current (an empty queue): nothing can keep playing either.
          if (index < 0 || index >= queue.length) return get().clearQueue();
          if (index === queue.length - 1) return;
          const kept = queue.slice(0, index + 1);
          const uids = new Set(kept.map((e) => e.uid));
          set({ queue: kept, baseOrder: baseOrder.filter((uid) => uids.has(uid)) });
        },

        jumpTo: (target) => {
          const { queue } = get();
          if (target < 0 || target >= queue.length) return;
          set(moveTo(target, true));
        },

        next: () => {
          const { queue, index, repeat } = get();
          if (queue.length === 0) return;
          if (index < queue.length - 1) {
            set(moveTo(index + 1, get().isPlaying));
          } else if (repeat !== "off") {
            set(moveTo(0, get().isPlaying));
          } else {
            // End of the queue: stay on the last track, stopped at its start.
            set({ isPlaying: false, currentTime: 0, seekRequest: seekTo(0) });
          }
        },

        previous: () => {
          const { queue, index, repeat, currentTime } = get();
          if (queue.length === 0) return;
          if (currentTime > RESTART_THRESHOLD_SECONDS) {
            set({ currentTime: 0, seekRequest: seekTo(0) });
          } else if (index > 0) {
            set(moveTo(index - 1, get().isPlaying));
          } else if (repeat === "all") {
            set(moveTo(queue.length - 1, get().isPlaying));
          } else {
            set({ currentTime: 0, seekRequest: seekTo(0) });
          }
        },

        handleEnded: () => {
          const { queue, index, repeat } = get();
          if (queue.length === 0) return;
          if (repeat === "one") {
            set({ currentTime: 0, isPlaying: true, seekRequest: seekTo(0) });
          } else if (index < queue.length - 1) {
            set(moveTo(index + 1, true));
          } else if (repeat === "all") {
            set(moveTo(0, true));
          } else {
            set({ isPlaying: false, currentTime: 0, seekRequest: seekTo(0) });
          }
        },

        play: () => {
          if (get().queue.length === 0) return;
          set({ isPlaying: true });
        },
        pause: () => set({ isPlaying: false }),
        togglePlay: () => {
          const { queue, isPlaying } = get();
          if (queue.length === 0) return;
          set({ isPlaying: !isPlaying });
        },

        seek: (seconds) => {
          const { queue, duration } = get();
          if (queue.length === 0 || !Number.isFinite(seconds)) return;
          const max = duration > 0 ? duration : Number.POSITIVE_INFINITY;
          const time = clamp(seconds, 0, max);
          set({ currentTime: time, seekRequest: seekTo(time) });
        },
        seekBy: (delta) => get().seek(get().currentTime + delta),

        setVolume: (volume) => {
          if (!Number.isFinite(volume)) return;
          const v = clamp(volume, 0, 1);
          set({ volume: v, muted: v === 0 ? get().muted : false });
        },
        toggleMute: () => set({ muted: !get().muted }),

        toggleShuffle: () => {
          const { shuffle, queue, index, baseOrder } = get();
          if (queue.length === 0) {
            set({ shuffle: !shuffle });
            return;
          }
          const current = queue[index];
          if (!shuffle) {
            const rest = shuffled(queue.filter((_, i) => i !== index), random);
            set({ shuffle: true, queue: keepVersionsApart([current, ...rest]), index: 0 });
          } else {
            const byUid = new Map(queue.map((e) => [e.uid, e]));
            const restored = baseOrder.map((uid) => byUid.get(uid)).filter((e): e is QueueEntry => Boolean(e));
            // Entries missing from baseOrder (should not happen) are kept at the end.
            const known = new Set(baseOrder);
            const extras = queue.filter((e) => !known.has(e.uid));
            const nextQueue = [...restored, ...extras];
            set({
              shuffle: false,
              queue: nextQueue,
              baseOrder: nextQueue.map((e) => e.uid),
              index: Math.max(0, nextQueue.findIndex((e) => e.uid === current?.uid)),
            });
          }
        },

        setRepeat: (mode) => set({ repeat: mode }),
        cycleRepeat: () => {
          const order: RepeatMode[] = ["off", "all", "one"];
          set({ repeat: order[(order.indexOf(get().repeat) + 1) % order.length] });
        },

        setProgress: (currentTime, duration) =>
          set((state) => ({
            currentTime: Number.isFinite(currentTime) ? currentTime : state.currentTime,
            duration: duration !== undefined && Number.isFinite(duration) ? duration : state.duration,
          })),
        setStatus: (status, error = null) => set({ status, error }),
        setPlaying: (playing) => set({ isPlaying: playing && get().queue.length > 0 }),

        reset: () => set({ ...resetPlayback(), queue: [], baseOrder: [], context: null }),
      }),
      {
        name: "sonara.player",
        version: 1,
        storage: createJSONStorage(() => safeStorage),
        // Rehydrated explicitly on the client (see AudioEngine) to keep
        // server and first client render identical.
        skipHydration: true,
        partialize: (state) => ({
          queue: state.queue,
          baseOrder: state.baseOrder,
          index: state.index,
          volume: state.volume,
          muted: state.muted,
          shuffle: state.shuffle,
          repeat: state.repeat,
          context: state.context,
          // Where the current track was: reopening Sonara puts the listener back there (paused).
          currentTime: state.currentTime,
        }),
        merge: (persisted, current) => {
          const p = (persisted ?? {}) as Partial<PlayerData>;
          const queue = Array.isArray(p.queue) ? p.queue.filter(isValidEntry) : [];
          const uids = new Set(queue.map((e) => e.uid));
          const baseOrder = Array.isArray(p.baseOrder) ? p.baseOrder.filter((u) => uids.has(u)) : [];
          const index = queue.length === 0 ? -1 : clamp(Number(p.index) || 0, 0, queue.length - 1);
          const resumeAt = queue.length > 0 && typeof p.currentTime === "number" && Number.isFinite(p.currentTime) && p.currentTime > 0 ? p.currentTime : 0;
          return {
            ...current,
            queue,
            baseOrder: baseOrder.length === queue.length ? baseOrder : queue.map((e) => e.uid),
            index,
            volume: typeof p.volume === "number" ? clamp(p.volume, 0, 1) : current.volume,
            muted: typeof p.muted === "boolean" ? p.muted : current.muted,
            shuffle: typeof p.shuffle === "boolean" ? p.shuffle : current.shuffle,
            repeat: p.repeat === "all" || p.repeat === "one" || p.repeat === "off" ? p.repeat : current.repeat,
            context: queue.length > 0 && p.context && typeof p.context === "object" ? p.context : null,
            isPlaying: false,
            status: queue.length > 0 ? "loading" : "idle",
            // The engine seeks there once the track has loaded.
            currentTime: resumeAt,
            seekRequest: resumeAt > 0 ? seekTo(resumeAt) : current.seekRequest,
          };
        },
      },
    ),
  );

function resetPlayback(): Partial<PlayerData> {
  return {
    index: -1,
    isPlaying: false,
    status: "idle",
    error: null,
    currentTime: 0,
    duration: 0,
    seekRequest: null,
  };
}

function isValidEntry(value: unknown): value is QueueEntry {
  const entry = value as QueueEntry | null;
  return Boolean(
    entry &&
      typeof entry.uid === "string" &&
      entry.track &&
      typeof entry.track.id === "string" &&
      typeof entry.track.title === "string" &&
      typeof entry.track.stream_url === "string" &&
      Array.isArray(entry.track.artists),
  );
}

export const usePlayerStore = createPlayerStore();

// Selectors
export const selectCurrentEntry = (s: PlayerData): QueueEntry | null => (s.index >= 0 ? (s.queue[s.index] ?? null) : null);
export const selectHasQueue = (s: PlayerData): boolean => s.queue.length > 0;
export const selectCanNext = (s: PlayerData): boolean =>
  s.queue.length > 0 && (s.index < s.queue.length - 1 || s.repeat !== "off");
export const selectCanPrevious = (s: PlayerData): boolean => s.queue.length > 0;
export const selectUpNext = (s: PlayerData): QueueEntry[] => (s.index >= 0 ? s.queue.slice(s.index + 1) : []);
