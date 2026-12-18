import type { PlaybackEventRequest, PlaybackEventResponse } from "@/lib/api/types";
import { serverContext, type PlaybackContext, type PlaySource } from "./types";

export const REPORT_INTERVAL_MS = 15_000;
/** Larger jumps between two time updates are seeks, not listening (unless that much time went by: see `progress`). */
export const MAX_COUNTED_STEP_SECONDS = 2;
/** What the reports of this player say (`features.playback_events`, docs/API.md). */
export const REPORT_SCHEMA = 2;
/** A play cut off by a reload or a hand-over goes on when the song continues within this time… */
export const CONTINUE_WITHIN_MS = 24 * 3_600_000;
/** …at about the same place: the remembered position may lag behind what was heard. */
const CONTINUE_BEHIND_S = 20;
const CONTINUE_AHEAD_S = 5;
/** Seeks in quick succession (holding an arrow key, dragging) are one. */
const ONE_SEEK_MS = 1_000;
const MAX_SPANS = 200;

/** What the player knows when a report goes out. */
export interface PlayDetails {
  /** "web", "desktop", or another client's short name. */
  client?: string;
  device_id?: string | null;
  offline?: boolean;
  shuffle?: boolean;
  repeat_mode?: "off" | "all" | "one";
}

/** A play that was cut off here or on another device, to go on from. */
export interface CutOffPlay {
  id: string;
  trackId: string;
  /** Seconds. */
  position: number;
  at: number;
}

/** Remembers the play that was cut off across a reload. */
export interface PlayMemory {
  load(): CutOffPlay | null;
  save(play: CutOffPlay | null): void;
}

export interface ReporterDeps {
  send: (body: PlaybackEventRequest, options: { keepalive: boolean }) => Promise<PlaybackEventResponse | void>;
  now?: () => number;
  uuid?: () => string;
  intervalMs?: number;
  /** `features.playback_events`: below 2 (older servers) only the original fields are sent. */
  version?: () => number;
  describe?: () => PlayDetails;
  memory?: PlayMemory;
}

type Span = [from: number, to: number];

interface Session {
  id: string;
  trackId: string;
  startedAt: number;
  /** Media time heard, replayed parts again. */
  playedMs: number;
  /** Time at the clock while it played: media time at its speed, so pauses and buffering aren't in it. */
  wallMs: number;
  speed: number;
  /** Seconds. */
  startPosition: number;
  endPosition: number;
  lastPosition: number | null;
  lastStepAt: number;
  /** When the play last moved. */
  movedAt: number;
  /** The distinct parts heard (seconds), in order, never touching each other. */
  spans: Span[];
  lastReportAt: number;
  lastReportedMs: number;
  context: PlaybackContext | null;
  source: PlaySource | null;
  /** The player when it started: offline, shuffle and repeat belong to the play, whatever changes meanwhile. */
  began: PlayDetails;
  continues: string | null;
  pauses: number;
  seeks: number;
  lastSeekAt: number;
  /** The server doesn't want to hear about this play (history is off, or it was deleted). */
  silenced: boolean;
}

function defaultUuid(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") return crypto.randomUUID();
  return `${Date.now().toString(16)}-${Math.random().toString(16).slice(2)}`;
}

/** Adds a heard part, joined with those it touches. */
export function addSpan(spans: Span[], from: number, to: number): void {
  // Nearly always the last one grows.
  const last = spans[spans.length - 1];
  if (last && from >= last[0] && from <= last[1] + 0.05) {
    if (to > last[1]) last[1] = to;
    return;
  }
  spans.push([from, to]);
  spans.sort((a, b) => a[0] - b[0]);
  for (let i = 1; i < spans.length; ) {
    if (spans[i][0] <= spans[i - 1][1] + 0.05) {
      spans[i - 1][1] = Math.max(spans[i - 1][1], spans[i][1]);
      spans.splice(i, 1);
    } else i += 1;
  }
  if (spans.length > MAX_SPANS) {
    // Someone scrubbing for an hour: close the smallest gap.
    let at = 1;
    for (let i = 2; i < spans.length; i += 1) if (spans[i][0] - spans[i - 1][1] < spans[at][0] - spans[at - 1][1]) at = i;
    spans[at - 1][1] = spans[at][1];
    spans.splice(at, 1);
  }
}

export function coveredSeconds(spans: readonly Span[]): number {
  return spans.reduce((sum, [from, to]) => sum + to - from, 0);
}

/** The fields servers before 1.15 know (they refuse a body with others). */
export function originalFields(body: PlaybackEventRequest): PlaybackEventRequest {
  const { client_event_id, track_id, started_at, played_ms, final, context } = body;
  return { client_event_id, track_id, started_at, played_ms, final, ...(context !== undefined ? { context } : {}) };
}

/**
 * Turns audio element progress into `POST /playback/events` reports: one client_event_id per play, progress every ~15 s
 * while time advances, and a final report when the play ends (end, skip, track change, page hide).
 *
 * Only what was heard counts: not pauses, buffering or what a seek jumped over. Besides the time (`played_ms`), servers
 * that understand it learn how long that took at the clock (they differ at other speeds), how much of the song it
 * covers, where it began and ended, and whether it went on from a play that was cut off.
 *
 * Nothing here may stop playback: sending fails silently (the outbox, lib/player/play-outbox, keeps what couldn't go).
 */
export class ListeningReporter {
  private session: Session | null = null;
  /** The play that fades out under the current one. */
  private tail: { session: Session; from: number; position: number; at: number } | null = null;
  private expected: CutOffPlay | null = null;
  private readonly send: ReporterDeps["send"];
  private readonly now: () => number;
  private readonly uuid: () => string;
  private readonly intervalMs: number;
  private readonly version: () => number;
  private readonly describe: () => PlayDetails;
  private readonly memory: PlayMemory | null;

  constructor(deps: ReporterDeps) {
    this.send = deps.send;
    this.now = deps.now ?? Date.now;
    this.uuid = deps.uuid ?? defaultUuid;
    this.intervalMs = deps.intervalMs ?? REPORT_INTERVAL_MS;
    this.version = deps.version ?? (() => 1);
    this.describe = deps.describe ?? (() => ({}));
    this.memory = deps.memory ?? null;
  }

  get activeTrackId(): string | null {
    return this.session?.trackId ?? null;
  }

  /** The client_event_id of the play in progress (the device that takes over goes on with it). */
  get activeId(): string | null {
    return this.session?.id ?? null;
  }

  get playedMs(): number {
    return this.session?.playedMs ?? 0;
  }

  /** A new play of `trackId` begins at `positionSeconds` (finishing any previous play). */
  start(trackId: string, positionSeconds: number, context: PlaybackContext | null = null, options: { source?: PlaySource | null; speed?: number } = {}): void {
    this.finish();
    const now = this.now();
    this.session = {
      id: this.uuid(),
      trackId,
      startedAt: now,
      playedMs: 0,
      wallMs: 0,
      speed: validSpeed(options.speed),
      startPosition: positionSeconds,
      endPosition: positionSeconds,
      lastPosition: positionSeconds,
      lastStepAt: now,
      movedAt: now,
      spans: [],
      lastReportAt: now,
      lastReportedMs: 0,
      context,
      source: options.source ?? null,
      began: this.describe(),
      continues: this.cutOffAt(trackId, positionSeconds, now),
      pauses: 0,
      seeks: 0,
      lastSeekAt: -Infinity,
      silenced: false,
    };
  }

  /** Media time update while playing. */
  progress(positionSeconds: number): void {
    const s = this.session;
    if (!s) return;
    this.step(s, positionSeconds);
    const now = this.now();
    if (now - s.lastReportAt >= this.intervalMs && s.playedMs > s.lastReportedMs) this.report(s, { final: false });
  }

  /** The next update measures from here: it isn't known how playback got there (a seek, or playing again after a pause
   *  or buffering). */
  resync(positionSeconds: number | null): void {
    if (!this.session) return;
    this.session.lastPosition = positionSeconds;
    this.session.lastStepAt = this.now();
  }

  /** Playback speed from here on; `positionSeconds` closes the part played at the old one. */
  rate(speed: number, positionSeconds?: number): void {
    const s = this.session;
    if (!s || validSpeed(speed) === s.speed) return;
    if (positionSeconds !== undefined && s.lastPosition !== null) this.step(s, positionSeconds);
    s.speed = validSpeed(speed);
  }

  /** The listener paused. */
  pause(positionSeconds?: number): void {
    const s = this.session;
    if (!s) return;
    if (positionSeconds !== undefined && s.lastPosition !== null) this.step(s, positionSeconds);
    s.lastPosition = null;
    s.pauses += 1;
  }

  /** The listener jumped to another place in the song. */
  seek(): void {
    const s = this.session;
    if (!s) return;
    const now = this.now();
    if (now - s.lastSeekAt >= ONE_SEEK_MS) s.seeks += 1;
    s.lastSeekAt = now;
  }

  /** Tells the server where the play is now, when there's news (the page was hidden: phones may end it without a word). */
  flush({ keepalive = false }: { keepalive?: boolean } = {}): void {
    const s = this.session;
    if (s && s.playedMs > s.lastReportedMs) this.report(s, { final: false, keepalive });
  }

  /**
   * Ends the current play with a final report (if anything was played). `cutOff`: it's over here but may go on (the page
   * closes, another device takes over): it's remembered, and a later start at the same place continues it.
   */
  finish({ keepalive = false, cutOff = false }: { keepalive?: boolean; cutOff?: boolean } = {}): void {
    if (cutOff) this.endFade({ keepalive });
    const s = this.session;
    this.session = null;
    if (!s) return;
    if (cutOff) {
      // Reloaded again before it went on: it's still the part before that waits for the rest.
      const id = s.playedMs > 0 ? s.id : s.continues;
      if (id) this.memory?.save({ id, trackId: s.trackId, position: s.endPosition, at: this.now() });
    }
    if (s.playedMs <= 0) return;
    this.report(s, { final: true, keepalive, cutOff });
  }

  /** Another device's play continues here once its song starts (playback was handed over). */
  expect(play: Omit<CutOffPlay, "at">): void {
    this.expected = { ...play, at: this.now() };
  }

  /** The current song starts to fade out under the next one. Its end is told once the fade is over. */
  fade(positionSeconds: number): void {
    this.endFade();
    const s = this.session;
    if (!s) return;
    this.step(s, positionSeconds);
    this.session = null;
    this.tail = { session: s, from: positionSeconds, position: positionSeconds, at: this.now() };
  }

  /** Where the fading song is. */
  fadeProgress(positionSeconds: number): void {
    if (this.tail && positionSeconds > this.tail.position) this.tail.position = positionSeconds;
  }

  /** The fade is over (or cut short). What sounded under the next song is told as that, not as listening time. */
  endFade({ keepalive = false }: { keepalive?: boolean } = {}): void {
    const tail = this.tail;
    this.tail = null;
    if (!tail || tail.session.playedMs <= 0) return;
    this.report(tail.session, { final: true, keepalive, crossfadeMs: Math.round((tail.position - tail.from) * 1000), endedAt: tail.at });
  }

  /** The listener went back to the song that was fading out: its play goes on. False when there's none. */
  resumeFade(trackId: string, positionSeconds: number): boolean {
    const tail = this.tail;
    if (!tail || tail.session.trackId !== trackId) return false;
    this.finish();
    this.tail = null;
    this.session = tail.session;
    this.step(tail.session, positionSeconds);
    return true;
  }

  private step(s: Session, position: number): void {
    const now = this.now();
    const from = s.lastPosition;
    if (from !== null) {
      const step = position - from;
      // A hidden tab gets updates seconds apart: a larger step is listening too when that much time went by.
      const possible = Math.max(MAX_COUNTED_STEP_SECONDS * Math.max(1, s.speed), ((now - s.lastStepAt) / 1000) * s.speed + 0.5);
      if (step > 0 && step <= possible) {
        s.playedMs += step * 1000;
        s.wallMs += (step * 1000) / s.speed;
        s.endPosition = position;
        s.movedAt = now;
        addSpan(s.spans, from, position);
      }
    }
    s.lastPosition = position;
    s.lastStepAt = now;
  }

  private cutOffAt(trackId: string, position: number, now: number): string | null {
    const candidates = [this.expected, this.memory?.load() ?? null];
    this.expected = null;
    if (candidates[1]) this.memory?.save(null); // whatever plays now, that play is over
    const play = candidates.find(
      (c) =>
        c &&
        c.trackId === trackId &&
        now - c.at < CONTINUE_WITHIN_MS &&
        position >= c.position - CONTINUE_BEHIND_S &&
        position <= c.position + CONTINUE_AHEAD_S &&
        (position > 0 || c.position <= CONTINUE_AHEAD_S), // started over, not continued
    );
    return play?.id ?? null;
  }

  private report(s: Session, { final, keepalive = false, cutOff = false, crossfadeMs = 0, endedAt }: { final: boolean; keepalive?: boolean; cutOff?: boolean; crossfadeMs?: number; endedAt?: number }): void {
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
    if (this.version() >= REPORT_SCHEMA) {
      const { client, device_id } = this.describe(); // now: the device may have registered meanwhile
      const { offline, shuffle, repeat_mode } = s.began;
      Object.assign(body, {
        schema_version: REPORT_SCHEMA,
        client,
        offline,
        shuffle,
        repeat_mode,
        client_time: new Date(this.now()).toISOString(),
        ...(device_id ? { device_id } : {}),
        ...(s.source ? { source_kind: s.source.kind, ...(s.source.ref ? { source_ref: s.source.ref } : {}) } : {}),
        ...(s.continues ? { continues: s.continues } : {}),
        wall_ms: Math.round(s.wallMs),
        covered_ms: Math.round(coveredSeconds(s.spans) * 1000),
        start_position_ms: Math.max(0, Math.round(s.startPosition * 1000)),
        end_position_ms: Math.max(0, Math.round(s.endPosition * 1000)),
        speed: s.wallMs > 0 ? Math.round((s.playedMs / s.wallMs) * 1000) / 1000 : s.speed,
        pauses: s.pauses,
        seeks: s.seeks,
        ...(final ? { ended_at: new Date(endedAt ?? s.movedAt).toISOString() } : {}),
        ...(cutOff ? { interrupted: true } : {}),
        ...(crossfadeMs > 0 ? { crossfade_ms: crossfadeMs } : {}),
      } satisfies Partial<PlaybackEventRequest>);
    }
    this.send(body, { keepalive })
      .then((result) => {
        // "shared": kept nowhere, but passed on to the person's other services, which need the play's end
        if (result && result.recorded === false && result.reason !== "shared") s.silenced = true;
      })
      .catch(() => {
        // Listening history is best-effort; never interrupt playback.
      });
  }
}

function validSpeed(speed: number | undefined): number {
  return typeof speed === "number" && Number.isFinite(speed) && speed > 0 ? speed : 1;
}
