/**
 * One tab per browser holds the Connect socket. Web Locks hand the role over the moment the holder
 * closes. Web Locks need a secure context (HTTPS or localhost), so on plain-HTTP installs the tabs
 * elect a leader over a BroadcastChannel with heartbeats instead.
 */

export interface Election {
  stop(): void;
}

interface ChannelLike {
  postMessage(message: unknown): void;
  addEventListener(type: "message", listener: (event: MessageEvent) => void): void;
  removeEventListener(type: "message", listener: (event: MessageEvent) => void): void;
  close(): void;
}

interface Clock {
  now(): number;
  setInterval(fn: () => void, ms: number): unknown;
  clearInterval(handle: unknown): void;
  setTimeout(fn: () => void, ms: number): unknown;
  clearTimeout(handle: unknown): void;
}

const realClock: Clock = {
  now: () => Date.now(),
  setInterval: (fn, ms) => setInterval(fn, ms),
  clearInterval: (h) => clearInterval(h as ReturnType<typeof setInterval>),
  setTimeout: (fn, ms) => setTimeout(fn, ms),
  clearTimeout: (h) => clearTimeout(h as ReturnType<typeof setTimeout>),
};

export function electLeader(name: string, tabId: string, onChange: (leader: boolean) => void): Election {
  if (typeof navigator !== "undefined" && navigator.locks && typeof navigator.locks.request === "function") {
    return webLockElection(name, onChange);
  }
  if (typeof BroadcastChannel !== "undefined") {
    const election = new HeartbeatElection(new BroadcastChannel(`${name}:election`), tabId, onChange);
    election.start();
    return election;
  }
  onChange(true);
  return { stop: () => onChange(false) };
}

function webLockElection(name: string, onChange: (leader: boolean) => void): Election {
  const abort = new AbortController();
  let release: (() => void) | null = null;
  let stopped = false;
  navigator.locks
    .request(name, { signal: abort.signal }, () => {
      if (stopped) return undefined;
      onChange(true);
      return new Promise<void>((resolve) => {
        release = resolve;
      });
    })
    .catch(() => {
      // Aborted while waiting: this tab stopped before it became the leader.
    });
  return {
    stop() {
      stopped = true;
      abort.abort();
      if (release) {
        release();
        release = null;
        onChange(false);
      }
    },
  };
}

type ElectionMessage = { kind: "who" } | { kind: "leader"; id: string } | { kind: "resign"; id: string };

/**
 * Leader election over a BroadcastChannel. The leader announces itself every `heartbeatMs`. A tab that
 * hears nothing for `timeoutMs` claims the role. When two tabs claim at once, the lower id keeps it.
 */
export class HeartbeatElection implements Election {
  static readonly HEARTBEAT_MS = 1_500;
  static readonly TIMEOUT_MS = 4_000;
  private leader = false;
  private lastSeen: number;
  private leaderId: string | null = null;
  private ticker: unknown = null;
  private claimTimer: unknown = null;
  private stopped = false;

  constructor(
    private readonly channel: ChannelLike,
    private readonly id: string,
    private readonly onChange: (leader: boolean) => void,
    private readonly clock: Clock = realClock,
  ) {
    this.lastSeen = clock.now();
  }

  start(): void {
    this.channel.addEventListener("message", this.onMessage);
    this.post({ kind: "who" });
    // Give a sitting leader a moment to answer before claiming.
    this.claimTimer = this.clock.setTimeout(() => this.maybeClaim(), 600);
    this.ticker = this.clock.setInterval(() => this.tick(), HeartbeatElection.HEARTBEAT_MS);
  }

  stop(): void {
    if (this.stopped) return;
    this.stopped = true;
    this.clock.clearInterval(this.ticker);
    this.clock.clearTimeout(this.claimTimer);
    if (this.leader) {
      this.post({ kind: "resign", id: this.id });
      this.setLeader(false);
    }
    this.channel.removeEventListener("message", this.onMessage);
    this.channel.close();
  }

  get isLeader(): boolean {
    return this.leader;
  }

  private post(message: ElectionMessage): void {
    try {
      this.channel.postMessage(message);
    } catch {
      // Channel closed.
    }
  }

  private tick(): void {
    if (this.leader) this.post({ kind: "leader", id: this.id });
    else this.maybeClaim();
  }

  private maybeClaim(): void {
    if (this.stopped || this.leader) return;
    if (this.leaderId !== null && this.clock.now() - this.lastSeen < HeartbeatElection.TIMEOUT_MS) return;
    this.leaderId = this.id;
    this.setLeader(true);
    this.post({ kind: "leader", id: this.id });
  }

  private setLeader(leader: boolean): void {
    if (this.leader === leader) return;
    this.leader = leader;
    this.onChange(leader);
  }

  private onMessage = (event: MessageEvent) => {
    const message = event.data as ElectionMessage | null;
    if (!message || typeof message !== "object" || this.stopped) return;
    if (message.kind === "who") {
      if (this.leader) this.post({ kind: "leader", id: this.id });
    } else if (message.kind === "leader" && message.id !== this.id) {
      if (this.leader) {
        if (message.id < this.id) this.setLeader(false);
        else {
          this.post({ kind: "leader", id: this.id });
          return;
        }
      }
      this.leaderId = message.id;
      this.lastSeen = this.clock.now();
    } else if (message.kind === "resign" && message.id === this.leaderId) {
      this.leaderId = null;
      // Spread the claims a little so the remaining tabs don't all claim at once.
      this.clock.clearTimeout(this.claimTimer);
      this.claimTimer = this.clock.setTimeout(() => this.maybeClaim(), Math.floor(Math.random() * 200));
    }
  };
}
