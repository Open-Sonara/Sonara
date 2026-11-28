/**
 * The real-time event stream (`/api/v1/ws`, session cookie, same origin). Optional: if the socket can't connect,
 * nothing else breaks; it retries with a growing delay and catches up with `since` when it's back.
 */

export interface RealtimeEvent {
  id?: string;
  type: string;
  version?: number;
  ts?: string;
  seq?: number;
  payload?: Record<string, unknown>;
  [key: string]: unknown;
}

export interface RealtimeHandlers {
  onEvent: (event: RealtimeEvent) => void;
  onSnapshot?: (message: RealtimeEvent) => void;
  onResync?: () => void;
}

/** Exponential backoff between `min` and `max`, with up to 20% jitter (`random` in [0, 1)). */
export function nextDelay(attempt: number, min: number, max: number, random: number = Math.random()): number {
  const base = Math.min(max, min * 2 ** Math.max(0, attempt));
  return Math.round(Math.min(max, base * (1 + 0.2 * random)));
}

/** Close codes after which reconnecting can't help (not signed in, not allowed). */
export const FINAL_CLOSE_CODES = new Set([4401, 4403]);

export class RealtimeClient {
  private socket: WebSocket | null = null;
  private attempt = 0;
  private lastSeq: number | null = null;
  private min = 1_000;
  private max = 30_000;
  private heartbeatMs = 25_000;
  private retryTimer: ReturnType<typeof setTimeout> | null = null;
  private watchdog: ReturnType<typeof setTimeout> | null = null;
  private stopped = false;

  constructor(
    private readonly channels: string[],
    private readonly handlers: RealtimeHandlers,
    private readonly url: string = RealtimeClient.defaultUrl(),
  ) {}

  static defaultUrl(): string {
    if (typeof window === "undefined") return "";
    return `${window.location.protocol === "https:" ? "wss" : "ws"}://${window.location.host}/api/v1/ws`;
  }

  start(): void {
    this.stopped = false;
    if (typeof WebSocket === "undefined" || !this.url) return;
    this.connect();
    window.addEventListener("online", this.reconnectNow);
  }

  stop(): void {
    this.stopped = true;
    window.removeEventListener("online", this.reconnectNow);
    this.clearTimers();
    const socket = this.socket;
    this.socket = null;
    socket?.close(1000);
  }

  private reconnectNow = () => {
    if (this.stopped || (this.socket && this.socket.readyState <= 1)) return;
    this.attempt = 0;
    this.clearTimers();
    this.connect();
  };

  private clearTimers() {
    if (this.retryTimer) clearTimeout(this.retryTimer);
    if (this.watchdog) clearTimeout(this.watchdog);
    this.retryTimer = this.watchdog = null;
  }

  private armWatchdog() {
    if (this.watchdog) clearTimeout(this.watchdog);
    // No message (not even a ping) for well over a heartbeat: assume the connection is gone.
    this.watchdog = setTimeout(() => this.socket?.close(4000), this.heartbeatMs * 2.5);
  }

  private connect() {
    let socket: WebSocket;
    try {
      socket = new WebSocket(this.url);
    } catch {
      this.scheduleRetry();
      return;
    }
    this.socket = socket;
    socket.onmessage = (message) => this.handle(message.data);
    socket.onclose = (event) => {
      if (this.socket !== socket) return;
      this.socket = null;
      if (this.watchdog) clearTimeout(this.watchdog);
      if (this.stopped || FINAL_CLOSE_CODES.has(event.code)) return;
      this.scheduleRetry(event.code === 4429);
    };
    socket.onerror = () => {
      // onclose follows and schedules the retry.
    };
  }

  private scheduleRetry(slow = false) {
    if (this.stopped) return;
    const delay = slow ? this.max : nextDelay(this.attempt, this.min, this.max);
    this.attempt += 1;
    this.retryTimer = setTimeout(() => this.connect(), delay);
  }

  private send(message: unknown) {
    if (this.socket?.readyState === 1) this.socket.send(JSON.stringify(message));
  }

  private handle(raw: unknown) {
    if (typeof raw !== "string") return;
    let message: RealtimeEvent;
    try {
      message = JSON.parse(raw) as RealtimeEvent;
    } catch {
      return;
    }
    this.armWatchdog();
    switch (message.type) {
      case "hello": {
        const reconnect = message.reconnect as { min_ms?: number; max_ms?: number } | undefined;
        if (reconnect?.min_ms) this.min = reconnect.min_ms;
        if (reconnect?.max_ms) this.max = reconnect.max_ms;
        if (typeof message.heartbeat_s === "number") this.heartbeatMs = message.heartbeat_s * 1000;
        this.attempt = 0;
        this.send({ type: "subscribe", channels: this.channels, ...(this.lastSeq !== null ? { since: this.lastSeq } : {}) });
        return;
      }
      case "ping":
        this.send({ type: "pong" });
        return;
      case "pong":
      case "subscribed":
        return;
      case "snapshot":
        this.handlers.onSnapshot?.(message);
        return;
      case "resync":
        this.handlers.onResync?.();
        return;
      default:
        if (typeof message.seq === "number") this.lastSeq = Math.max(this.lastSeq ?? 0, message.seq);
        this.handlers.onEvent(message);
    }
  }
}
