import { playbackApi } from "@/lib/api/endpoints";
import { isApiError } from "@/lib/api/errors";
import type { PlaybackQueue } from "@/lib/api/types";
import { preparePlayback } from "@/lib/library/track-mapping";
import { selectCurrentEntry, usePlayerStore } from "@/stores/player-store";
import { richReports } from "./play-reporting";
import { planQueueSync, putBodyFor, serverHolds, snapshotOf, sourcesFromServer, type QueueSnapshot } from "./queue-sync";
import type { PlaySource } from "./types";

export const QUEUE_SYNC_DEBOUNCE_MS = 1000;
export const POSITION_SAVE_INTERVAL_MS = 15_000;

function waitForHydration(): Promise<void> {
  const persist = usePlayerStore.persist;
  if (persist.hasHydrated()) return Promise.resolve();
  return new Promise((resolve) => {
    const unsubscribe = persist.onFinishHydration(() => {
      unsubscribe();
      resolve();
    });
  });
}

/** The parts of the server's queue the local player compares with its own. */
function serverSnapshot(server: PlaybackQueue): QueueSnapshot {
  return { trackIds: server.tracks.map((t) => t.id), index: server.current_index, shuffle: server.shuffle, repeat: server.repeat_mode };
}

/** The controller of the signed-in session, for Sonara Connect (state reports and transfers). */
let current: QueueSyncController | null = null;
const setCurrent = (controller: QueueSyncController | null) => {
  current = controller;
};

/** The server queue version this tab last saw (sent with Connect state reports). */
export function queueSyncVersion(): number | undefined {
  return current?.currentVersion;
}

/** Sends pending queue changes and the position now (before handing playback to another device). */
export function flushQueueSync(): Promise<void> {
  return current?.flushNow() ?? Promise.resolve();
}

/**
 * Loads the server queue into the player (a Connect transfer to this device, or following the device that plays).
 * `trackId` and `positionMs` come from the device that was playing and win over the saved queue, which may lag a few
 * seconds. `claim`: playback moves here, so this device's index goes back to the server; otherwise nothing is written
 * (writing would make the playing device's next save conflict).
 */
export function reloadServerQueue(options: ReloadOptions = {}): Promise<boolean> {
  return current?.reload(options) ?? Promise.resolve(false);
}

export interface ReloadOptions {
  trackId?: string | null;
  positionMs?: number;
  claim?: boolean;
  /** Phase 43: what started `trackId` on the device that played it. */
  source?: PlaySource | null;
}

/**
 * Keeps the server's remembered queue (`/playback/queue`) in step with the local player. Every device of the account
 * shares that queue, and one of them may be playing it, so:
 * - On start this browser takes the server's queue: its own copy may be days old, and writing it back would replace
 *   what another device plays. It keeps its own only when the server has none, holds the same, or it already plays.
 * - Then it PUTs track-list changes and PATCHes index/shuffle/repeat (debounced; a new index goes with the new song's
 *   position), saves the position periodically and on page hide. Requests are serialised.
 * - On a version conflict (another device changed the queue) a paused player takes the server's queue. A playing one
 *   never stops for it: it takes the server's queue around the song it plays (the same entry, so the song isn't
 *   loaded again), or keeps its own when that song is gone from the server's, then saves what it plays.
 * - Taking the server's queue never writes it back.
 */
export class QueueSyncController {
  private synced: QueueSnapshot | null = null;
  private version: number | undefined;
  private debounce: ReturnType<typeof setTimeout> | null = null;
  private positionTimer: ReturnType<typeof setInterval> | null = null;
  private unsubscribe: (() => void) | null = null;
  private chain: Promise<unknown> = Promise.resolve();
  private started = false;
  private stopped = false;
  private lastSavedPositionMs = -1;

  get currentVersion(): number | undefined {
    return this.version;
  }

  async start(): Promise<void> {
    if (this.started) return;
    this.started = true;
    setCurrent(this);
    await waitForHydration();
    if (this.stopped) return;
    let pushLocal = false;

    try {
      const server = await playbackApi.queue();
      if (this.stopped) return;
      this.version = server.version;
      const local = usePlayerStore.getState();
      const remote = serverSnapshot(server);
      const same = serverHolds(remote, snapshotOf(local));
      if (server.tracks.length > 0 && !same && !local.isPlaying) {
        this.adopt(server);
      } else {
        this.synced = remote;
        // A queue made here that the server doesn't have yet (it had none, or this browser started playing before the
        // server answered) goes out now.
        pushLocal = !same && local.queue.length > 0;
      }
    } catch {
      // Offline or no permission: keep playing locally; retry on the next change.
    }
    if (this.stopped) return;

    this.unsubscribe = usePlayerStore.subscribe((state, previous) => {
      if (state.queue !== previous.queue || state.index !== previous.index || state.shuffle !== previous.shuffle || state.repeat !== previous.repeat) {
        this.schedule();
      }
    });
    this.positionTimer = setInterval(() => {
      if (usePlayerStore.getState().isPlaying) this.savePosition();
    }, POSITION_SAVE_INTERVAL_MS);
    window.addEventListener("pagehide", this.onPageHide);
    if (pushLocal) this.schedule();
  }

  stop(): void {
    this.stopped = true;
    if (current === this) setCurrent(null);
    this.unsubscribe?.();
    if (this.debounce) clearTimeout(this.debounce);
    if (this.positionTimer) clearInterval(this.positionTimer);
    window.removeEventListener("pagehide", this.onPageHide);
  }

  flushNow(): Promise<void> {
    if (this.stopped) return Promise.resolve();
    if (this.debounce) {
      clearTimeout(this.debounce);
      this.debounce = null;
    }
    this.enqueue(() => this.flush(false));
    this.savePosition();
    return this.chain.then(
      () => undefined,
      () => undefined,
    );
  }

  reload(options: ReloadOptions): Promise<boolean> {
    if (this.stopped) return Promise.resolve(false);
    if (this.debounce) {
      clearTimeout(this.debounce);
      this.debounce = null;
    }
    let ok = false;
    this.enqueue(async () => {
      try {
        const server = await playbackApi.queue();
        if (this.stopped) return;
        this.version = server.version;
        this.adopt(server, options);
        // Playback moves here: the server learns this device's index (the debounced sync compares with the server's).
        if (options.claim) {
          this.synced = serverSnapshot(server);
          this.schedule();
        }
        ok = true;
      } catch {
        ok = false;
      }
    });
    return this.chain.then(
      () => ok,
      () => ok,
    );
  }

  private schedule(): void {
    if (this.debounce) clearTimeout(this.debounce);
    this.debounce = setTimeout(() => {
      this.debounce = null;
      this.enqueue(() => this.flush(false));
    }, QUEUE_SYNC_DEBOUNCE_MS);
  }

  private enqueue(task: () => Promise<void>): void {
    this.chain = this.chain.then(task, task);
  }

  private async flush(keepalive: boolean): Promise<void> {
    if (this.stopped && !keepalive) return;
    const state = usePlayerStore.getState();
    const snapshot = snapshotOf(state);
    const plan = planQueueSync(this.synced, snapshot);
    if (plan.kind === "none") return;
    try {
      const result =
        plan.kind === "put"
          ? await playbackApi.putQueue(
              putBodyFor(snapshot, state.currentTime * 1000, { context: state.context, expectedVersion: this.version, withSources: richReports() }),
              { keepalive },
            )
          : await playbackApi.patchQueue({ ...plan.fields, ...this.positionWithIndex(plan.fields.current_index, state.currentTime), expected_version: this.version }, { keepalive });
      this.version = result.version;
      this.synced = snapshot;
    } catch (error) {
      if (isApiError(error) && error.status === 409) await this.adoptLatest();
      // Other failures: leave `synced` as-is so the next change retries.
    }
  }

  /**
   * The position to send with a new index: the new song's. Without it the server would keep the last song's position,
   * and a device restoring the queue would seek the new song there (past its end when it's shorter).
   */
  private positionWithIndex(index: number | undefined, seconds: number): { position_ms?: number } {
    if (index === undefined) return {};
    const positionMs = Math.max(0, Math.round(seconds * 1000));
    this.lastSavedPositionMs = positionMs;
    return { position_ms: positionMs };
  }

  private savePosition(keepalive = false): void {
    const state = usePlayerStore.getState();
    if (state.queue.length === 0 || !this.synced) return;
    const positionMs = Math.round(state.currentTime * 1000);
    if (positionMs === this.lastSavedPositionMs) return;
    this.lastSavedPositionMs = positionMs;
    const run = async () => {
      try {
        const result = await playbackApi.patchQueue({ position_ms: positionMs, expected_version: this.version }, { keepalive });
        this.version = result.version;
      } catch (error) {
        if (!keepalive && isApiError(error) && error.status === 409) await this.adoptLatest();
      }
    };
    if (keepalive) void run();
    else this.enqueue(run);
  }

  private onPageHide = () => {
    // Fire-and-forget: pending queue changes, then the latest position.
    if (this.debounce) {
      clearTimeout(this.debounce);
      this.debounce = null;
      void this.flush(true);
    }
    this.savePosition(true);
  };

  /** Another device changed the queue (a version conflict): take its queue, without stopping playback here. */
  private async adoptLatest(): Promise<void> {
    try {
      const server = await playbackApi.queue();
      if (this.stopped) return;
      this.version = server.version;
      if (usePlayerStore.getState().isPlaying) this.rebase(server);
      else this.adopt(server);
    } catch {
      // ignore; the next change retries
    }
  }

  /** Replaces the local queue with the server's (paused, at the saved position). Writes nothing back. */
  private adopt(server: PlaybackQueue, override: Pick<ReloadOptions, "trackId" | "positionMs" | "source"> = {}): void {
    const preferred = override.trackId ? server.tracks.findIndex((t) => t.id === override.trackId) : -1;
    const start = preferred >= 0 ? preferred : server.current_index;
    const prepared = preparePlayback(server.tracks, start);
    // The saved position belongs to the server's current song; another song starts from its beginning.
    const positionMs = override.positionMs ?? (start === server.current_index ? server.position_ms : 0);
    const sources = this.sourcesOf(server, prepared.tracks.length);
    if (override.source && preferred >= 0 && prepared.startIndex >= 0) sources[prepared.startIndex] = override.source;
    usePlayerStore.getState().restoreQueue(prepared.tracks, Math.max(0, prepared.startIndex), {
      positionSeconds: positionMs / 1000,
      shuffle: server.shuffle,
      repeat: server.repeat_mode,
      context: server.context,
      sources,
    });
    // What this browser holds now came from the server: nothing to send back (sending it would make the playing
    // device's next save conflict, for nothing).
    this.synced = snapshotOf(usePlayerStore.getState());
  }

  /** The tracks' sources as the server kept them; none when some tracks can't be played here (the two lists differ). */
  private sourcesOf(server: PlaybackQueue, playable: number): (PlaySource | null)[] {
    return server.sources?.length === playable ? sourcesFromServer(server.sources) : [];
  }

  /**
   * Another device changed the queue while this one plays. Playback isn't touched: the server's queue is taken around
   * the song playing here when it still has that song (its current entry stays, so the song plays on without loading
   * again); otherwise this device keeps its own queue. Either way the server then gets what plays here (the index, or
   * the whole queue).
   */
  private rebase(server: PlaybackQueue): void {
    const player = usePlayerStore.getState();
    const playing = selectCurrentEntry(player);
    this.synced = serverSnapshot(server);
    if (playing) {
      const prepared = preparePlayback(server.tracks, server.current_index);
      const keepAt =
        prepared.tracks[prepared.startIndex]?.id === playing.track.id
          ? prepared.startIndex
          : prepared.tracks.findIndex((t) => t.id === playing.track.id);
      if (keepAt >= 0) player.rebaseQueue(prepared.tracks, keepAt, { shuffle: server.shuffle, repeat: server.repeat_mode, context: server.context, sources: this.sourcesOf(server, prepared.tracks.length) });
    }
    this.schedule();
  }
}
