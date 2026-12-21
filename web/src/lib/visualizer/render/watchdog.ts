/**
 * Notices presets that this device can't take: long frames while they run, and tabs that died while one was starting
 * (the marker written before the start is still there next time). Three strikes make a preset "problematic" on this
 * device: it isn't started by itself any more.
 */
export interface KeyStore {
  get(key: string): string | null;
  set(key: string, value: string): void;
  remove(key: string): void;
  keys(): string[];
}

/** localStorage, or nothing where it's blocked. */
export function browserStore(): KeyStore {
  const quiet = <T>(work: () => T, otherwise: T): T => {
    try {
      return work();
    } catch {
      return otherwise;
    }
  };
  return {
    get: (key) => quiet(() => localStorage.getItem(key), null),
    set: (key, value) => quiet(() => localStorage.setItem(key, value), undefined),
    remove: (key) => quiet(() => localStorage.removeItem(key), undefined),
    keys: () => quiet(() => Object.keys(localStorage), []),
  };
}

const STRIKES = "sonara.visualizer.strikes";
const RUNNING = "sonara.visualizer.starting.";
export const LONG_FRAME_S = 0.25;
export const MAX_STRIKES = 3;
const WINDOW_S = 10;
/** Frames right after a start don't count: programs are still being finished. */
const GRACE_S = 1;
const HEALTHY_S = 5;
/** A marker this old belongs to a tab that is gone. */
const STALE_MS = 15_000;
const REMEMBERED = 100;

type Strikes = Record<string, { n: number; at: number }>;

function windowId(): string {
  const fresh = () => Math.random().toString(36).slice(2, 10);
  try {
    // A reload keeps it: then a marker of our own means this very tab died.
    const known = sessionStorage.getItem("sonara.visualizer.window") ?? fresh();
    sessionStorage.setItem("sonara.visualizer.window", known);
    return known;
  } catch {
    return fresh();
  }
}

export class Watchdog {
  private ref: string | null = null;
  private age = 0;
  private marked = false;
  private readonly long: number[] = [];
  private readonly marker: string;

  constructor(
    private readonly store: KeyStore = browserStore(),
    private readonly now: () => number = () => Date.now(),
    id = windowId(),
  ) {
    this.marker = RUNNING + id;
    this.collect();
  }

  /** Markers of tabs that died become strikes. */
  private collect(): void {
    for (const key of this.store.keys()) {
      if (!key.startsWith(RUNNING)) continue;
      try {
        const { ref, at } = JSON.parse(this.store.get(key) ?? "") as { ref: string; at: number };
        if (key !== this.marker && this.now() - at < STALE_MS) continue;
        if (typeof ref === "string") this.strike(ref);
      } catch {
        // Not ours to read any more; away with it.
      }
      this.store.remove(key);
    }
  }

  private read(): Strikes {
    try {
      const found = JSON.parse(this.store.get(STRIKES) ?? "{}") as Strikes | null;
      return Object.fromEntries(Object.entries(found ?? {}).filter(([, s]) => typeof s?.n === "number" && typeof s.at === "number"));
    } catch {
      return {};
    }
  }

  strikes(ref: string): number {
    const all = this.read();
    return Object.hasOwn(all, ref) ? all[ref].n : 0;
  }
  problematic(ref: string): boolean {
    return this.strikes(ref) >= MAX_STRIKES;
  }
  /** Every preset that isn't started by itself here, the latest first. */
  list(): string[] {
    return Object.entries(this.read())
      .filter(([, strikes]) => strikes.n >= MAX_STRIKES)
      .sort((a, b) => b[1].at - a[1].at)
      .map(([ref]) => ref);
  }
  /** "Try again": the person wants to give it another chance. */
  forgive(ref: string): void {
    const all = this.read();
    delete all[ref];
    this.store.set(STRIKES, JSON.stringify(all));
  }

  private strike(ref: string): void {
    const all = Object.entries(this.read()).sort((a, b) => b[1].at - a[1].at);
    const n = (all.find(([key]) => key === ref)?.[1].n ?? 0) + 1;
    this.store.set(STRIKES, JSON.stringify(Object.fromEntries([[ref, { n, at: this.now() }], ...all.filter(([key]) => key !== ref).slice(0, REMEMBERED - 1)])));
  }

  /** Before a preset is built. */
  start(ref: string): void {
    this.ref = ref;
    this.age = 0;
    this.long.length = 0;
    this.marked = true;
    this.store.set(this.marker, JSON.stringify({ ref, at: this.now() }));
  }

  /** Nothing runs, or the page goes away in good order. */
  stop(): void {
    if (this.marked) this.store.remove(this.marker);
    this.marked = false;
    this.ref = null;
  }

  /** After each drawn frame, with the time since the last one. True: this preset must go, and has got a strike. */
  frame(interval: number): boolean {
    if (this.ref === null) return false;
    this.age += interval;
    if (this.age > GRACE_S && interval > LONG_FRAME_S) {
      this.long.push(this.age);
      while (this.long.length && this.long[0] < this.age - WINDOW_S) this.long.shift();
      if (this.long.length >= 3) {
        this.strike(this.ref);
        this.stop();
        return true;
      }
    }
    if (this.marked && this.age > HEALTHY_S) {
      this.store.remove(this.marker);
      this.marked = false;
    }
    return false;
  }
}
