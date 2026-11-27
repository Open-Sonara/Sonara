import type { PlaybackEventRequest, PlaybackEventResponse } from "@/lib/api/types";
import { serverContext, type PlaybackContext } from "./types";

export const REPORT_INTERVAL_MS = 15_000;
/** Larger jumps between two time updates are seeks, not listening. */
export const MAX_COUNTED_STEP_SECONDS = 2;

export interface ReporterDeps {
  send: (body: PlaybackEventRequest, options: { keepalive: boolean }) => Promise<PlaybackEventResponse | void>;
  now?: () => number;
  uuid?: () => string;
  intervalMs?: number;
}

interface Session {
  id: string;
  trackId: string;
  startedAt: number;
  playedMs: number;
  lastPosition: number | null;
  lastReportAt: number;
  lastReportedMs: number;
  context: PlaybackContext | null;
  /** The server said history is off (`recorded: false`). */
  silenced: boolean;
}

function defaultUuid(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") return crypto.randomUUID();
  return `${Date.now().toString(16)}-${Math.random().toString(16).slice(2)}`;
}

/**
 * Turns audio element progress into `POST /playback/events` reports: one
 * client_event_id per play, progress every ~15 s of wall time while time
 * advances, and a final report when the play ends (end, skip, track change,
 * page hide). Only time actually played counts; seeks don't.
 */
export class ListeningReporter {
  private session: Session | null = null;
  private readonly send: ReporterDeps["send"];
  private readonly now: () => number;
  private readonly uuid: () => string;
  private readonly intervalMs: number;

  constructor(deps: ReporterDeps) {
    this.send = deps.send;
    this.now = deps.now ?? Date.now;
    this.uuid = deps.uuid ?? defaultUuid;
    this.intervalMs = deps.intervalMs ?? REPORT_INTERVAL_MS;
  }

  get activeTrackId(): string | null {
    return this.session?.trackId ?? null;
  }

  get playedMs(): number {
    return this.session?.playedMs ?? 0;
  }

  /** A new play of `trackId` begins at `positionSeconds` (finishing any previous play). */
  start(trackId: string, positionSeconds: number, context: PlaybackContext | null = null): void {
    this.finish();
    const now = this.now();
    this.session = {
      id: this.uuid(),
      trackId,
      startedAt: now,
      playedMs: 0,
      lastPosition: positionSeconds,
      lastReportAt: now,
      lastReportedMs: 0,
      context,
      silenced: false,
    };
  }

  /** Media time update while playing. */
  progress(positionSeconds: number): void {
    const s = this.session;
    if (!s) return;
    if (s.lastPosition !== null) {
      const step = positionSeconds - s.lastPosition;
      if (step > 0 && step <= MAX_COUNTED_STEP_SECONDS) s.playedMs += step * 1000;
    }
    s.lastPosition = positionSeconds;
    const now = this.now();
    if (now - s.lastReportAt >= this.intervalMs && s.playedMs > s.lastReportedMs) {
      this.report(s, false, false);
    }
  }

  /** A seek or pause/resume boundary: the next update measures from here. */
  resync(positionSeconds: number | null): void {
    if (this.session) this.session.lastPosition = positionSeconds;
  }

  /** Ends the current play with a final report (if anything was played). */
  finish({ keepalive = false }: { keepalive?: boolean } = {}): void {
    const s = this.session;
    this.session = null;
    if (!s || s.playedMs <= 0) return;
    this.report(s, true, keepalive);
  }

  private report(s: Session, final: boolean, keepalive: boolean): void {
    s.lastReportAt = this.now();
    s.lastReportedMs = s.playedMs;
    if (s.silenced) return;
    const body: PlaybackEventRequest = {
      client_event_id: s.id,
      track_id: s.trackId,
      started_at: new Date(s.startedAt).toISOString(),
      played_ms: Math.round(s.playedMs),
      final,
      context: serverContext(s.context),
    };
    this.send(body, { keepalive })
      .then((result) => {
        if (result && result.recorded === false) s.silenced = true;
      })
      .catch(() => {
        // Listening history is best-effort; never interrupt playback.
      });
  }
}
