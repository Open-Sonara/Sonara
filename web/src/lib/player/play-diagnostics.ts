import type { PlaybackDiagnosticsRequest, PlaybackErrorCode } from "@/lib/api/types";

/**
 * How playing a song went (Phase 43): how long until it was heard, how often it stopped to load and what failed. Sent
 * once per song, without saying which, and only counted by the server; nothing is sent when there's nothing to say.
 */
export interface DiagnosticsDeps {
  send: (body: PlaybackDiagnosticsRequest, options: { keepalive: boolean }) => Promise<{ recorded: boolean } | void>;
  now?: () => number;
  /** Null while nothing should be sent (an older server, nobody signed in). */
  describe: () => Pick<PlaybackDiagnosticsRequest, "client" | "delivery"> | null;
}

export class PlayDiagnostics {
  private askedAt: number | null = null;
  private startupMs: number | null = null;
  private stalledAt: number | null = null;
  private stalls = 0;
  private stalledMs = 0;
  private errors: PlaybackErrorCode[] = [];
  /** The server or the person has it off: no more until someone else signs in. */
  private unwanted = false;
  private readonly now: () => number;

  constructor(private readonly deps: DiagnosticsDeps) {
    this.now = deps.now ?? Date.now;
  }

  /** The listener asked for a song that isn't loaded yet. Songs loaded ahead start at once and aren't measured. */
  asked(): void {
    this.askedAt ??= this.now();
  }

  /** It's heard (again). */
  playing(): void {
    const now = this.now();
    if (this.askedAt !== null && this.startupMs === null) this.startupMs = now - this.askedAt;
    this.askedAt = null;
    this.resumed(now);
  }

  /** It stopped to load in the middle of playing. */
  waiting(): void {
    if (this.askedAt !== null || this.stalledAt !== null) return;
    this.stalledAt = this.now();
    this.stalls += 1;
  }

  /** The listener paused, or jumped elsewhere: waiting from here on isn't the connection's fault. */
  stopped(): void {
    this.askedAt = null;
    this.resumed(this.now());
  }

  error(code: PlaybackErrorCode): void {
    if (this.errors.length < 5 && !this.errors.includes(code)) this.errors.push(code);
  }

  /** The song is over (or left): tells what there is to tell. */
  finish({ keepalive = false }: { keepalive?: boolean } = {}): void {
    this.resumed(this.now());
    const body = {
      ...(this.startupMs !== null ? { startup_ms: Math.round(this.startupMs) } : {}),
      ...(this.stalls > 0 ? { stalls: this.stalls, stalled_ms: Math.round(this.stalledMs) } : {}),
      ...(this.errors.length > 0 ? { errors: this.errors } : {}),
    };
    this.askedAt = this.startupMs = null;
    this.stalls = this.stalledMs = 0;
    this.errors = [];
    const about = this.deps.describe();
    if (!about || this.unwanted || Object.keys(body).length === 0) return;
    this.deps
      .send({ ...about, ...body }, { keepalive })
      .then((answer) => {
        if (answer && !answer.recorded) this.unwanted = true;
      })
      .catch(() => {
        // not worth sending again
      });
  }

  /** Someone else is signed in. */
  reset(): void {
    this.unwanted = false;
  }

  private resumed(now: number): void {
    if (this.stalledAt === null) return;
    this.stalledMs += now - this.stalledAt;
    this.stalledAt = null;
  }
}

/** What a failed media element's error is, for the counts. */
export function mediaErrorCode(code: number | undefined): PlaybackErrorCode {
  if (code === 2) return "network";
  if (code === 3) return "decode";
  if (code === 4) return "not_supported";
  return "other";
}
