import type { AppNotification, ConnectState, Device, RepeatModeApi } from "@/lib/api/types";
import type { VizCommandMessage, VizCommandResult } from "@/lib/viz-app/commands";

/** Sonara Connect wire protocol (docs/API.md, "Devices and Sonara Connect"). */

export const PING_INTERVAL_MS = 25_000;
/** While playing, the state is reported this often so other devices can follow along. */
export const HEARTBEAT_INTERVAL_MS = 10_000;
/** Reports after play, pause, seek or a track change are at least this far apart. */
export const MIN_REPORT_GAP_MS = 1_000;
/** The server closes sockets that send more than 100 messages in 10 s; stay well below. */
export const RATE_WINDOW_MS = 10_000;
export const RATE_LIMIT = 60;

export const CLOSE_UNAUTHENTICATED = 4401;
export const CLOSE_FORBIDDEN = 4403;
export const CLOSE_UNKNOWN_DEVICE = 4404;

export type CommandAction = "play" | "pause" | "toggle" | "next" | "previous" | "seek" | "volume" | "shuffle" | "repeat";

export type ClientMessage =
  | { type: "ping" }
  | { type: "state"; state: ConnectState }
  | { type: "command"; target: string; action: CommandAction; value?: number | boolean | RepeatModeApi | null }
  /** What became of a command for this device's Visualizer (Phase 44). */
  | { type: "visualizer"; id: string; result: VizCommandResult };

export interface Snapshot {
  devices: Device[];
  active_device_id: string | null;
  state: ConnectState | null;
}

export type ServerEvent =
  | ({ type: "hello"; device_id: string } & Snapshot)
  | ({ type: "devices" } & Snapshot)
  | { type: "active"; device_id: string | null }
  | { type: "state"; state: ConnectState }
  | { type: "command"; from: string; action: CommandAction; value: unknown }
  | VizCommandMessage
  | { type: "transfer"; device_id: string; play: boolean; state: ConnectState | null }
  | { type: "error"; code: string; message: string }
  | { type: "notification"; notification: AppNotification; unread: number }
  | { type: "pong" };

const EVENT_TYPES = new Set(["hello", "devices", "active", "state", "command", "visualizer", "transfer", "error", "notification", "pong"]);

export function parseServerEvent(text: unknown): ServerEvent | null {
  if (typeof text !== "string") return null;
  try {
    const value = JSON.parse(text) as { type?: unknown };
    return value && typeof value === "object" && typeof value.type === "string" && EVENT_TYPES.has(value.type) ? (value as ServerEvent) : null;
  } catch {
    return null;
  }
}

/** The socket lives on the same origin as the page (the gateway routes `/ws/*`), so CSP `connect-src 'self'` covers it. */
export function connectSocketUrl(location: Pick<Location, "protocol" | "host">, deviceId: string): string {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  return `${scheme}://${location.host}/ws/connect?device_id=${encodeURIComponent(deviceId)}`;
}

/** Exponential backoff with jitter: about 1 s, 2 s, 4 s … up to 30 s. */
export function reconnectDelay(attempt: number, random: () => number = Math.random): number {
  const base = Math.min(30_000, 1_000 * 2 ** Math.max(0, attempt));
  return Math.round(base * (0.8 + random() * 0.4));
}

/**
 * Where a device's playback is now, from its last report. `receivedAt` is the local time the report
 * was valid at; a playing device's position moves on from there, capped at the track's end.
 */
export function interpolatePosition(state: ConnectState | null, receivedAt: number, now: number): number {
  if (!state) return 0;
  const base = state.position_ms ?? 0;
  const position = state.playing ? base + Math.max(0, now - receivedAt) : base;
  return state.duration_ms ? Math.min(position, state.duration_ms) : position;
}

/**
 * The local time a stored state was valid at. A report seen live is valid when it arrives. For one that
 * comes in a snapshot, its server timestamp is used, trusting at most 15 s of age so clock skew can't
 * push the position far.
 */
export function stateValidAt(state: ConnectState | null, now: number, live: boolean): number {
  if (live || !state?.updated_at) return now;
  const age = now - Date.parse(state.updated_at);
  if (!Number.isFinite(age)) return now;
  return now - Math.min(15_000, Math.max(0, age));
}

/** Fields whose change is worth an immediate report (never the position as it ticks along). */
export function reportKey(state: ConnectState): string {
  return [state.track_id, state.playing, state.shuffle, state.repeat, state.volume, state.duration_ms ? 1 : 0].join("|");
}

/** True when the position moved by more than playback explains (a seek). */
export function isJump(previous: { position_ms: number; at: number; playing: boolean } | null, positionMs: number, now: number): boolean {
  if (!previous) return false;
  const expected = previous.position_ms + (previous.playing ? now - previous.at : 0);
  return Math.abs(positionMs - expected) > 2_000;
}

/** A sliding-window guard on outgoing messages, so a bug can't get the socket closed for flooding. */
export class RateGuard {
  private sent: number[] = [];
  constructor(
    private readonly limit = RATE_LIMIT,
    private readonly windowMs = RATE_WINDOW_MS,
  ) {}

  take(now: number): boolean {
    this.sent = this.sent.filter((t) => now - t < this.windowMs);
    if (this.sent.length >= this.limit) return false;
    this.sent.push(now);
    return true;
  }
}

/**
 * Schedules state reports: changes go out at once, but never closer together than `minGap`
 * (a burst collapses into one trailing report); a heartbeat repeats the state while playing.
 */
export interface SchedulerClock {
  now(): number;
  setTimeout(fn: () => void, ms: number): unknown;
  clearTimeout(handle: unknown): void;
}

export class ReportScheduler {
  private lastSent = Number.NEGATIVE_INFINITY;
  private timer: unknown = null;

  constructor(
    private readonly send: () => void,
    private readonly clock: SchedulerClock = {
      now: () => Date.now(),
      setTimeout: (fn, ms) => setTimeout(fn, ms),
      clearTimeout: (t) => clearTimeout(t as ReturnType<typeof setTimeout>),
    },
    private readonly minGap = MIN_REPORT_GAP_MS,
  ) {}

  /** Something changed: report now, or as soon as the gap allows. */
  changed(): void {
    const wait = this.lastSent + this.minGap - this.clock.now();
    if (wait <= 0) {
      this.flush();
      return;
    }
    if (this.timer === null) this.timer = this.clock.setTimeout(() => this.flush(), wait);
  }

  /** Heartbeat tick: report unless something was sent recently. */
  heartbeat(): void {
    if (this.clock.now() - this.lastSent >= HEARTBEAT_INTERVAL_MS - 500) this.flush();
  }

  flush(): void {
    if (this.timer !== null) {
      this.clock.clearTimeout(this.timer);
      this.timer = null;
    }
    this.lastSent = this.clock.now();
    this.send();
  }

  stop(): void {
    if (this.timer !== null) this.clock.clearTimeout(this.timer);
    this.timer = null;
  }
}
