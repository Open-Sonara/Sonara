/**
 * A steady tick for sending frames, also from a tab in the background.
 *
 * Measured in Chromium 159 (`p44/s3/hidden.mjs`, a page that plays music through Web Audio): while the tab is hidden,
 * the page's `setInterval(33)` keeps 30 a second only as long as the tab is audible; muted (or with the sound off) it
 * falls to 1 a second. A dedicated worker's `setInterval(33)` keeps 30 a second either way, longest gap 48 ms. So the
 * tick comes from a tiny worker made from a Blob (CSP `worker-src 'self' blob:`), and from the page's own timer where
 * there are no workers. The worker only counts time: the frame is still made on the page.
 */

export interface Ticker {
  /** Ticks a second, 0 to pause. */
  setRate(hz: number): void;
  stop(): void;
  /** Where the ticks come from now. */
  readonly kind: "worker" | "timer" | "none";
}

export interface WorkerLike {
  postMessage(data: unknown): void;
  terminate(): void;
  onmessage: ((event: { data: unknown }) => void) | null;
  onerror: ((event: unknown) => void) | null;
}

export interface TickerEnv {
  /** Null: no worker, use the page's timer. */
  worker?: (() => WorkerLike | null) | null;
  setInterval?: (fn: () => void, ms: number) => unknown;
  clearInterval?: (id: unknown) => void;
}

const WORKER_SOURCE = "let id=0;onmessage=function(e){clearInterval(id);id=e.data>0?setInterval(function(){postMessage(0)},e.data):0};";

/** A worker that ticks every `ms` it's sent (0: stops), or null where that isn't possible. */
export function blobWorker(): WorkerLike | null {
  if (typeof Worker === "undefined" || typeof Blob === "undefined" || typeof URL === "undefined" || typeof URL.createObjectURL !== "function") return null;
  let url: string | null = null;
  try {
    url = URL.createObjectURL(new Blob([WORKER_SOURCE], { type: "text/javascript" }));
    const worker = new Worker(url) as unknown as WorkerLike;
    const address = url;
    // The script is fetched after the constructor returns: let the address go once it runs (or failed).
    setTimeout(() => URL.revokeObjectURL(address), 10_000);
    return worker;
  } catch {
    if (url) URL.revokeObjectURL(url);
    return null;
  }
}

export function createTicker(onTick: () => void, env: TickerEnv = {}): Ticker {
  const makeWorker = env.worker === undefined ? blobWorker : env.worker;
  const every = env.setInterval ?? ((fn: () => void, ms: number) => setInterval(fn, ms));
  const cancel = env.clearInterval ?? ((id: unknown) => clearInterval(id as ReturnType<typeof setInterval>));
  let hz = 0;
  let worker: WorkerLike | null = null;
  let workerFailed = makeWorker === null;
  let timer: unknown = null;
  let stopped = false;

  const tick = () => {
    if (stopped || hz <= 0) return;
    try {
      onTick();
    } catch {
      // A frame that can't be made is skipped; the next tick tries again.
    }
  };

  const clearTimer = () => {
    if (timer !== null) cancel(timer);
    timer = null;
  };

  const dropWorker = () => {
    if (!worker) return;
    worker.onmessage = worker.onerror = null;
    try {
      worker.terminate();
    } catch {
      // gone already
    }
    worker = null;
  };

  const apply = () => {
    clearTimer();
    if (stopped || hz <= 0) {
      worker?.postMessage(0);
      return;
    }
    const ms = Math.round(1000 / hz);
    if (!worker && !workerFailed && makeWorker) {
      worker = makeWorker();
      if (worker) {
        worker.onmessage = tick;
        worker.onerror = () => {
          workerFailed = true;
          dropWorker();
          apply();
        };
      } else workerFailed = true;
    }
    if (worker) worker.postMessage(ms);
    else timer = every(tick, ms);
  };

  return {
    setRate(next) {
      const value = Number.isFinite(next) ? Math.max(0, Math.min(60, next)) : 0;
      if (value === hz || stopped) return;
      hz = value;
      apply();
    },
    stop() {
      stopped = true;
      clearTimer();
      dropWorker();
    },
    get kind() {
      return stopped || hz <= 0 ? "none" : worker ? "worker" : "timer";
    },
  };
}
