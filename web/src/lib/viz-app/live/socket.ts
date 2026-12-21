/**
 * One connection to `/ws/visualizer`: hello first, the server's clock by pings, and reconnecting as the close code says
 * (contracts-live.md §7). Framework-free; the socket, timers and randomness are passed in for tests.
 */
import { PING_BURST, PING_EVERY_MS, PING_GAP_MS, ServerClock } from "./clock";
import { CLOSE, messageOf, type Message } from "./protocol";

export interface SocketLike {
  readonly readyState: number;
  readonly bufferedAmount?: number;
  send(data: string): void;
  close(code?: number, reason?: string): void;
  onopen: ((event: unknown) => void) | null;
  onmessage: ((event: { data: unknown }) => void) | null;
  onclose: ((event: { code: number }) => void) | null;
  onerror: ((event: unknown) => void) | null;
}

export type SocketFactory = (url: string) => SocketLike;

export interface Timers {
  setTimeout(fn: () => void, ms: number): unknown;
  clearTimeout(id: unknown): void;
}

export const browserTimers: Timers = {
  setTimeout: (fn, ms) => setTimeout(fn, ms),
  clearTimeout: (id) => clearTimeout(id as ReturnType<typeof setTimeout>),
};

/**
 * - `idle`: not started; `connecting`; `open`: the server answered the hello;
 * - `waiting`: closed, tries again at `retryAt`; `stopped`: won't try again until `start()` (somebody did something).
 */
export type Phase = "idle" | "connecting" | "open" | "waiting" | "stopped";

export interface SocketStatus {
  phase: Phase;
  /** The last close code. */
  code: number | null;
  /** The last `bye` of the server. */
  reason: string | null;
  /** When it tries again (our clock), while waiting. */
  retryAt: number | null;
}

export interface LiveSocketOptions {
  url: string;
  /** The first message. Null: nothing to say yet, don't connect. */
  hello: () => Record<string, unknown> | null;
  /** The server's answer to the hello: from now on everything else may be sent. */
  onOpen?: (answer: Message) => void;
  onMessage: (message: Message) => void;
  onStatus?: (status: SocketStatus) => void;
  /** Signed-in pages try once more after 4401: the session's cookie may have been renewed meanwhile. */
  signedIn: boolean;
  socket?: SocketFactory;
  timers?: Timers;
  random?: () => number;
  wall?: () => number;
  /** Calls back when the browser is online again. */
  online?: (listener: () => void) => () => void;
}

const MAX_BACKOFF_MS = 30_000;
/** How long a connection must have lasted before the next failure counts from 1 s again. */
const STABLE_MS = 10_000;

/** Milliseconds before the next try after a close with `code`, or null: not until somebody does something. */
export function retryDelay(code: number, attempt: number, random: () => number = Math.random, mayRetryAuth = false): number | null {
  switch (code) {
    case CLOSE.UNAUTHENTICATED:
      return mayRetryAuth ? 1000 : null;
    case CLOSE.BAD_HELLO:
    case CLOSE.FORBIDDEN:
    case CLOSE.UNKNOWN_DEVICE:
    case CLOSE.REPLACED:
    case CLOSE.CUT_OFF:
      return null;
    case CLOSE.OFF:
      return 60_000;
    case CLOSE.TOO_MANY:
      return 30_000;
    default: {
      const base = Math.min(MAX_BACKOFF_MS, 1000 * 2 ** Math.max(0, Math.min(10, attempt)));
      return Math.round(base * (1 + 0.3 * random()));
    }
  }
}

function browserSocket(url: string): SocketLike {
  return new WebSocket(url) as unknown as SocketLike;
}

function browserOnline(listener: () => void): () => void {
  if (typeof window === "undefined") return () => undefined;
  window.addEventListener("online", listener);
  return () => window.removeEventListener("online", listener);
}

export class LiveSocket {
  readonly clock: ServerClock;
  private ws: SocketLike | null = null;
  private phase: Phase = "idle";
  private code: number | null = null;
  private reason: string | null = null;
  private retryAt: number | null = null;
  private attempt = 0;
  private authRetried = false;
  private openedAt = 0;
  private retryTimer: unknown = null;
  private pingTimer: unknown = null;
  private pings = 0;
  private readonly timers: Timers;
  private readonly wall: () => number;
  private readonly unlisten: () => void;

  constructor(private readonly options: LiveSocketOptions) {
    this.timers = options.timers ?? browserTimers;
    this.wall = options.wall ?? Date.now;
    this.clock = new ServerClock(this.wall);
    this.unlisten = (options.online ?? browserOnline)(() => {
      // Back online: a connection that failed on the way tries at once; switched off or full waits on.
      if (this.phase === "waiting" && this.code !== CLOSE.OFF && this.code !== CLOSE.TOO_MANY) this.connect();
    });
  }

  /** Connects (again) now, also after a close that said not to. */
  start(): void {
    if (this.phase === "connecting" || this.phase === "open") return;
    this.authRetried = false;
    this.connect();
  }

  /** Closes and stays away. */
  stop(): void {
    this.phase = "stopped";
    this.clearTimers();
    this.retryAt = null;
    const ws = this.ws;
    this.ws = null;
    if (ws) {
      ws.onopen = ws.onmessage = ws.onclose = ws.onerror = null;
      try {
        ws.close(1000);
      } catch {
        // already closing
      }
    }
    this.publish();
  }

  /** Ends for good (the page goes away). */
  dispose(): void {
    this.stop();
    this.unlisten();
  }

  get open(): boolean {
    return this.phase === "open";
  }

  /** Bytes the browser hasn't sent yet. */
  get buffered(): number {
    return this.ws?.bufferedAmount ?? 0;
  }

  status(): SocketStatus {
    return { phase: this.phase, code: this.code, reason: this.reason, retryAt: this.retryAt };
  }

  /** False when it isn't open: nothing is queued, the newest is sent again after the next hello anyway. */
  send(message: Record<string, unknown> | string): boolean {
    if (this.phase !== "open" || !this.ws) return false;
    try {
      this.ws.send(typeof message === "string" ? message : JSON.stringify(message));
      return true;
    } catch {
      return false;
    }
  }

  private connect(): void {
    this.clearTimers();
    this.retryAt = null;
    const hello = this.options.hello();
    if (!hello) {
      this.phase = "idle";
      this.publish();
      return;
    }
    let ws: SocketLike;
    try {
      ws = (this.options.socket ?? browserSocket)(this.options.url);
    } catch {
      this.closed(1006);
      return;
    }
    this.ws = ws;
    this.phase = "connecting";
    this.reason = null;
    this.publish();
    ws.onopen = () => {
      try {
        ws.send(JSON.stringify(hello));
      } catch {
        // onclose follows
      }
    };
    ws.onmessage = (event) => this.received(event.data);
    ws.onerror = () => undefined; // onclose follows with the code
    ws.onclose = (event) => {
      if (this.ws !== ws) return;
      this.ws = null;
      this.closed(typeof event.code === "number" ? event.code : 1006);
    };
  }

  private received(data: unknown): void {
    const message = messageOf(data);
    if (!message) return;
    try {
      if (this.phase === "connecting" && message.type === "hello") {
        this.phase = "open";
        this.code = null;
        this.openedAt = this.wall();
        this.authRetried = false;
        this.clock.hint(message.server_time);
        this.pings = 0;
        this.ping();
        this.publish();
        this.options.onOpen?.(message);
        return;
      }
      if (message.type === "pong") {
        this.clock.sample(message.t, message.server);
        return;
      }
      if (message.type === "bye") this.reason = typeof message.reason === "string" ? message.reason.slice(0, 40) : null;
      this.options.onMessage(message);
    } catch {
      // A listener's mistake doesn't end the connection.
    }
  }

  private ping(): void {
    this.pingTimer = null;
    if (this.phase !== "open") return;
    this.send({ type: "ping", t: this.wall() });
    this.pings += 1;
    this.pingTimer = this.timers.setTimeout(() => this.ping(), this.pings < PING_BURST ? PING_GAP_MS : PING_EVERY_MS);
  }

  private closed(code: number): void {
    this.clearTimers();
    const wasOpen = this.phase === "open";
    this.code = code;
    if (wasOpen && this.wall() - this.openedAt > STABLE_MS) this.attempt = 0;
    const mayRetryAuth = this.options.signedIn && !this.authRetried;
    const delay = retryDelay(code, this.attempt, this.options.random, mayRetryAuth);
    if (code === CLOSE.UNAUTHENTICATED && delay !== null) this.authRetried = true;
    if (delay === null) {
      this.phase = "stopped";
      this.retryAt = null;
    } else {
      this.phase = "waiting";
      this.attempt += 1;
      this.retryAt = this.wall() + delay;
      this.retryTimer = this.timers.setTimeout(() => this.connect(), delay);
    }
    this.publish();
  }

  private clearTimers(): void {
    if (this.retryTimer !== null) this.timers.clearTimeout(this.retryTimer);
    if (this.pingTimer !== null) this.timers.clearTimeout(this.pingTimer);
    this.retryTimer = this.pingTimer = null;
  }

  private publish(): void {
    try {
      this.options.onStatus?.(this.status());
    } catch {
      // only a listener
    }
  }
}
