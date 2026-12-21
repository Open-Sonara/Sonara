/**
 * One `requestAnimationFrame` loop per window for every stage. No stage with something to do → no loop. A hidden page
 * draws nothing; stages marked `keepAlive` (a display or a light is fed from here) get a slow timer instead, for the
 * analysis only.
 */
export interface Ticking {
  /** Frames per second at most. */
  maxFps: number;
  /** `hidden`: nobody sees the page, so don't draw. Return false when there is nothing left to do. */
  tick(now: number, hidden: boolean): boolean;
  keepAlive?: boolean;
  /** The page was hidden or came back: let go of what isn't needed meanwhile. */
  visibility?(hidden: boolean): void;
}

export interface TickerEnv {
  request(callback: (now: number) => void): number;
  cancel(handle: number): void;
  later(callback: () => void, ms: number): number;
  clear(handle: number): void;
  now(): number;
  /** Whether the page is hidden, and when that changes. */
  hidden(): boolean;
  onVisibility(listener: () => void): () => void;
}

export function browserTickerEnv(): TickerEnv {
  return {
    request: (callback) => window.requestAnimationFrame(callback),
    cancel: (handle) => window.cancelAnimationFrame(handle),
    later: (callback, ms) => window.setTimeout(callback, ms),
    clear: (handle) => window.clearTimeout(handle),
    now: () => performance.now(),
    hidden: () => document.hidden,
    onVisibility(listener) {
      document.addEventListener("visibilitychange", listener);
      return () => document.removeEventListener("visibilitychange", listener);
    },
  };
}

/** Frames per second for hidden stages that feed something. */
const HIDDEN_FPS = 30;

interface Entry {
  target: Ticking;
  awake: boolean;
  due: number;
}

export class Ticker {
  private readonly entries = new Set<Entry>();
  private frame = 0;
  private timer = 0;
  private forced: boolean | null = null;
  private stopWatching: (() => void) | null = null;
  private wasHidden = false;

  constructor(private readonly env: TickerEnv = browserTickerEnv()) {}

  get hidden(): boolean {
    return this.forced === null ? this.env.hidden() : !this.forced;
  }

  /** For shells whose page never counts as hidden (Sonara Desktop in the tray): they say it. Null = ask the page. */
  setVisible(visible: boolean | null): void {
    this.forced = visible;
    this.turned();
  }

  private turned(): void {
    const { hidden } = this;
    if (hidden !== this.wasHidden) {
      this.wasHidden = hidden;
      for (const { target } of this.entries) target.visibility?.(hidden);
    }
    this.schedule();
  }

  add(target: Ticking): { wake(): boolean; remove(): void } {
    const entry: Entry = { target, awake: true, due: 0 };
    this.entries.add(entry);
    this.stopWatching ??= this.env.onVisibility(() => this.turned());
    if (this.entries.size === 1) this.wasHidden = this.hidden;
    this.schedule();
    return {
      /** Something changed: draw again, even after a `false`. True when it had been asleep. */
      wake: () => {
        if (!this.entries.has(entry) || entry.awake) return false;
        entry.awake = true;
        entry.due = 0;
        this.schedule();
        return true;
      },
      remove: () => {
        this.entries.delete(entry);
        if (this.entries.size) return;
        this.stopWatching?.();
        this.stopWatching = null;
        this.cancel();
      },
    };
  }

  private cancel(): void {
    if (this.frame) this.env.cancel(this.frame);
    if (this.timer) this.env.clear(this.timer);
    this.frame = this.timer = 0;
  }

  private schedule(): void {
    const { hidden } = this;
    let wanted = false;
    for (const entry of this.entries) if (entry.awake && (!hidden || entry.target.keepAlive)) wanted = true;
    if (!wanted) return this.cancel();
    if (hidden) {
      if (this.frame) this.env.cancel(this.frame);
      this.frame = 0;
      if (!this.timer)
        this.timer = this.env.later(() => {
          this.timer = 0;
          this.run(this.env.now(), true);
        }, 1000 / HIDDEN_FPS);
      return;
    }
    if (this.timer) this.env.clear(this.timer);
    this.timer = 0;
    if (!this.frame)
      this.frame = this.env.request((now) => {
        this.frame = 0;
        this.run(now, false);
      });
  }

  private run(now: number, hidden: boolean): void {
    for (const entry of this.entries) {
      const { target } = entry;
      if (!entry.awake || (hidden && !target.keepAlive)) continue;
      // A 60 Hz screen's frames come 16.6–16.7 ms apart: 2 ms early is still on time.
      if (now < entry.due - 2) continue;
      const gap = 1000 / target.maxFps;
      entry.due = now - entry.due > gap ? now + gap : entry.due + gap;
      try {
        entry.awake = target.tick(now, hidden) !== false;
      } catch {
        // A stage reports its own errors; one that throws out of `tick` is stopped, the others go on.
        entry.awake = false;
      }
    }
    this.schedule();
  }
}

let shared: Ticker | null = null;

/** The window's ticker. */
export function windowTicker(): Ticker {
  shared ??= new Ticker();
  return shared;
}
