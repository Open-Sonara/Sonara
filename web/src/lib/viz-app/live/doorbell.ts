/**
 * In the shell's first load, so it stays small: it only hears that somebody wants this device's picture (the realtime
 * event `visualizer.session.updated` with `what: "wanted"`, or a display in this browser saying hello) and then loads the
 * source link with the engine. No codec, no engine, no socket here.
 */
import { TabChannel, type ChannelFactory } from "./channel";
import { idOf, newId } from "./protocol";

export interface Wakeable {
  wake(): void;
  stop(): void;
}

export interface DoorbellOptions {
  userId: string;
  deviceId: () => string | null;
  /** This tab plays for the device (Connect's playback tab): only that one answers. */
  owner: () => boolean;
  /** Loads and makes the source link, the first time somebody rings. */
  load: () => Promise<Wakeable>;
  channel?: ChannelFactory | null;
  /** After a failed load, the next ring tries again this much later at the earliest. */
  retryMs?: number;
  wall?: () => number;
}

export interface Doorbell {
  /** Every realtime event of the `visualizer` channel may come here; only `wanted` for this device rings. */
  heard(event: { type: string; payload?: Record<string, unknown> | null }): void;
  /** Ownership may have moved to another tab: let go of the link then. */
  check(): void;
  stop(): void;
}

const bells = new Set<Doorbell>();

/** Realtime events of the `visualizer` channel come here (`lib/viz-app/realtime.ts`), for every running doorbell. */
export function heardLive(event: { type: string; payload?: Record<string, unknown> | null }): void {
  for (const bell of [...bells]) bell.heard(event);
}

export function startDoorbell(options: DoorbellOptions): Doorbell {
  const wall = options.wall ?? Date.now;
  const channel = new TabChannel(options.userId, newId(), options.channel === undefined ? undefined : options.channel);
  let link: Wakeable | null = null;
  let loading = false;
  let failedAt = -Infinity;
  let stopped = false;

  const owner = () => {
    try {
      return options.owner();
    } catch {
      return false;
    }
  };

  const ring = () => {
    if (stopped || !owner()) return;
    if (link) {
      link.wake();
      return;
    }
    if (loading || wall() - failedAt < (options.retryMs ?? 30_000)) return;
    loading = true;
    options
      .load()
      .then((loaded) => {
        loading = false;
        if (stopped || !owner()) {
          loaded.stop();
          return;
        }
        link = loaded;
        loaded.wake();
      })
      .catch(() => {
        loading = false;
        failedAt = wall();
      });
  };

  const unlisten = channel.listen(({ m }) => {
    if (m.type === "hello" && m.role === "display") ring();
  });

  const bell: Doorbell = {
    heard(event) {
      try {
        const payload = event.payload ?? {};
        if (event.type !== "visualizer.session.updated" || payload.what !== "wanted") return;
        const mine = idOf(options.deviceId());
        if (mine && idOf(payload.device_id) === mine && (typeof payload.receivers !== "number" || payload.receivers > 0)) ring();
      } catch {
        // a doorbell never fails its caller
      }
    },
    check() {
      if (link && !owner()) {
        link.stop();
        link = null;
      }
    },
    stop() {
      stopped = true;
      bells.delete(bell);
      unlisten();
      channel.close();
      link?.stop();
      link = null;
    },
  };
  bells.add(bell);
  return bell;
}
