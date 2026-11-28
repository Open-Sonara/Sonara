import { playbackApi } from "@/lib/api/endpoints";
import { isApiError } from "@/lib/api/errors";
import type { PlaybackQueue } from "@/lib/api/types";
import { preparePlayback } from "@/lib/library/track-mapping";
import { usePlayerStore } from "@/stores/player-store";
import { planQueueSync, putBodyFor, snapshotOf, type QueueSnapshot } from "./queue-sync";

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

/**
 * Keeps the server's remembered queue (`/playback/queue`) in step with the
 * local player: restores it on start when the local queue is empty, PUTs
 * track-list changes and PATCHes index/shuffle/repeat (debounced), saves the
 * position periodically and on page hide, and adopts the server state on a
 * version conflict. Requests are serialised.
 */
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
 * Loads the server queue into the player (Connect transfer to this device). `trackId` and `positionMs`
 * come from the device that was playing and win over the saved queue, which may lag a few seconds.
 */
export function reloadServerQueue(options: { trackId?: string | null; positionMs?: number } = {}): Promise<boolean> {
  return current?.reload(options) ?? Promise.resolve(false);
}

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

    try {
      const server = await playbackApi.queue();
      if (this.stopped) return;
      this.version = server.version;
      const local = usePlayerStore.getState();
      if (local.queue.length === 0 && server.tracks.length > 0) {
        this.adopt(server);
      } else {
        this.synced = {
          trackIds: server.tracks.map((t) => t.id),
          index: server.current_index,
          shuffle: server.shuffle,
          repeat: server.repeat_mode,
        };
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

  reload(options: { trackId?: string | null; positionMs?: number }): Promise<boolean> {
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
              putBodyFor(snapshot, state.currentTime * 1000, { context: state.context, expectedVersion: this.version }),
              { keepalive },
            )
          : await playbackApi.patchQueue({ ...plan.fields, expected_version: this.version }, { keepalive });
      this.version = result.version;
      this.synced = snapshot;
    } catch (error) {
      if (isApiError(error) && error.status === 409) await this.adoptLatest();
      // Other failures: leave `synced` as-is so the next change retries.
    }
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

  private async adoptLatest(): Promise<void> {
    try {
      const server = await playbackApi.queue();
      this.version = server.version;
      this.adopt(server);
    } catch {
      // ignore; the next change retries
    }
  }

  private adopt(server: PlaybackQueue, override: { trackId?: string | null; positionMs?: number } = {}): void {
    const preferred = override.trackId ? server.tracks.findIndex((t) => t.id === override.trackId) : -1;
    const prepared = preparePlayback(server.tracks, preferred >= 0 ? preferred : server.current_index);
    usePlayerStore.getState().restoreQueue(prepared.tracks, Math.max(0, prepared.startIndex), {
      positionSeconds: (override.positionMs ?? server.position_ms) / 1000,
      shuffle: server.shuffle,
      repeat: server.repeat_mode,
      context: server.context,
    });
    // What we now hold matches the server (minus tracks we can't play).
    this.synced = {
      trackIds: server.tracks.map((t) => t.id),
      index: server.current_index,
      shuffle: server.shuffle,
      repeat: server.repeat_mode,
    };
  }
}
