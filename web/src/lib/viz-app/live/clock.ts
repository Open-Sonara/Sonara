/**
 * The server's clock, by round trip, and the position of a player elsewhere moved on by itself between two states
 * (dead reckoning). Every `at` on the socket is server time; in one browser it's `Date.now()` and the offset is 0.
 */
import type { Clock } from "@/lib/visualizer/analysis/sources/types";
import { positionAt, type WireState } from "./protocol";

/** Pings at the start, so the offset is good within a second … */
export const PING_BURST = 5;
export const PING_GAP_MS = 200;
/** … then now and then, to follow a drifting clock. */
export const PING_EVERY_MS = 20_000;
/** The quickest of this many round trips counts: a slow one says more about the way than about the clock. */
const KEEP = 8;
const MAX_ROUND_TRIP_MS = 30_000;

interface Sample {
  roundTrip: number;
  offset: number;
}

export class ServerClock {
  private readonly samples: Sample[] = [];
  /** From the server's `hello` until a round trip was measured: off by the way there, at most. */
  private rough: number | null = null;

  constructor(private readonly wall: () => number = Date.now) {}

  /** A `pong`: `t` is what we sent (our clock), `server` the server's time, `received` our clock when it came. */
  sample(t: unknown, server: unknown, received = this.wall()): void {
    if (typeof t !== "number" || typeof server !== "number" || !Number.isFinite(t) || !Number.isFinite(server)) return;
    const roundTrip = received - t;
    if (roundTrip < 0 || roundTrip > MAX_ROUND_TRIP_MS) return;
    this.samples.push({ roundTrip, offset: server - (t + received) / 2 });
    if (this.samples.length > KEEP) this.samples.shift();
  }

  /** The `server_time` of a hello, until pongs say better. */
  hint(server: unknown, received = this.wall()): void {
    if (typeof server === "number" && Number.isFinite(server)) this.rough = server - received;
  }

  /** A round trip was measured. */
  get ready(): boolean {
    return this.samples.length > 0;
  }

  /** Server minus ours, milliseconds. */
  get offset(): number {
    if (!this.samples.length) return this.rough ?? 0;
    let best = this.samples[0];
    for (const s of this.samples) if (s.roundTrip < best.roundTrip) best = s;
    return best.offset;
  }

  get roundTrip(): number | null {
    return this.samples.length ? Math.min(...this.samples.map((s) => s.roundTrip)) : null;
  }

  /** The server's time now. */
  now(): number {
    return this.wall() + this.offset;
  }

  /** Our clock for a server time. */
  local(server: number): number {
    return server - this.offset;
  }

  reset(): void {
    this.samples.length = 0;
    this.rough = null;
  }
}

/**
 * A `Clock` for the engine's hub on a page that shows another player: what that player said last, moved on by its
 * speed. `now` is the clock the states' `at` are on (the server's, or `Date.now` in one browser).
 * The engine's `createFollowClock` (sources/remote.ts) does the same with its `Playback`; either one fits.
 */
export function followClock(now: () => number): Clock & { set(state: WireState | null): void; state(): WireState | null } {
  let current: WireState | null = null;
  return {
    set(state) {
      current = state;
    },
    state: () => current,
    position: () => (current && current.track_id !== null ? positionAt(current, now()) : null),
    duration: () => current?.duration ?? 0,
    playing: () => current?.playing ?? false,
    rate: () => current?.rate ?? 1,
    trackId: () => current?.track_id ?? null,
  };
}
