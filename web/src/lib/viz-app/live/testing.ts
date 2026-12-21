/**
 * Fakes for the live wire's tests: a socket the test answers for the server, BroadcastChannels of one browser, and a
 * clock with timers the test moves on by hand. Only tests import this.
 */
import type { ChannelFactory, ChannelLike } from "./channel";
import type { SocketFactory, SocketLike, Timers } from "./socket";
import type { WorkerLike } from "./timer";

export class FakeTime implements Timers {
  now = 1_800_000_000_000;
  private queue: { at: number; fn: () => void; id: number; every?: number }[] = [];
  private next = 1;

  readonly wall = () => this.now;
  /** A page's `performance.now()`: on the same clock here, which is all the tests need. */
  readonly perf = () => this.now - 1_799_999_000_000;

  setTimeout(fn: () => void, ms: number): number {
    const id = this.next++;
    this.queue.push({ at: this.now + Math.max(0, ms), fn, id });
    return id;
  }

  clearTimeout(id: unknown): void {
    this.queue = this.queue.filter((t) => t.id !== id);
  }

  setInterval = (fn: () => void, ms: number): number => {
    const id = this.next++;
    this.queue.push({ at: this.now + ms, fn, id, every: ms });
    return id;
  };

  clearInterval = (id: unknown): void => this.clearTimeout(id);

  /** Moves on, running what falls due in order. */
  advance(ms: number): void {
    const end = this.now + ms;
    for (;;) {
      this.queue.sort((a, b) => a.at - b.at || a.id - b.id);
      const due = this.queue[0];
      if (!due || due.at > end) break;
      this.now = due.at;
      if (due.every) due.at += due.every;
      else this.queue.shift();
      due.fn();
    }
    this.now = end;
  }

  get pending(): number {
    return this.queue.length;
  }
}

export class FakeSocket implements SocketLike {
  readyState = 0;
  bufferedAmount = 0;
  readonly sent: Record<string, unknown>[] = [];
  closedWith: number | null = null;
  onopen: SocketLike["onopen"] = null;
  onmessage: SocketLike["onmessage"] = null;
  onclose: SocketLike["onclose"] = null;
  onerror: SocketLike["onerror"] = null;

  constructor(readonly url: string) {}

  send(data: string): void {
    if (this.readyState !== 1) throw new Error("not open");
    this.sent.push(JSON.parse(data) as Record<string, unknown>);
  }

  close(code = 1000): void {
    this.closedWith = code;
    this.readyState = 3;
  }

  /** The server accepts the connection. */
  accept(): void {
    this.readyState = 1;
    this.onopen?.({});
  }

  /** The server says something. */
  say(message: Record<string, unknown>): void {
    this.onmessage?.({ data: JSON.stringify(message) });
  }

  /** The server (or the way) closes it. */
  drop(code: number): void {
    this.readyState = 3;
    this.onclose?.({ code });
  }

  of(type: string): Record<string, unknown>[] {
    return this.sent.filter((m) => m.type === type);
  }

  last(type: string): Record<string, unknown> | undefined {
    return this.of(type).at(-1);
  }
}

export class FakeServer {
  readonly sockets: FakeSocket[] = [];
  readonly factory: SocketFactory = (url) => {
    const socket = new FakeSocket(url);
    this.sockets.push(socket);
    return socket;
  };

  get current(): FakeSocket | undefined {
    return this.sockets.at(-1);
  }

  /** Accepts the newest connection and answers its hello. */
  open(answer: Record<string, unknown> = {}): FakeSocket {
    const socket = this.current!;
    socket.accept();
    socket.say({ type: "hello", version: 1, server_time: 1_800_000_000_500, ping_s: 20, ...answer });
    return socket;
  }
}

/** A copy as a BroadcastChannel makes it, typed arrays of this realm included (jsdom's `structuredClone` makes Node's). */
function clone(value: unknown): unknown {
  if (value instanceof Uint8Array) return new Uint8Array(value);
  if (Array.isArray(value)) return value.map(clone);
  if (value && typeof value === "object") return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, clone(v)]));
  return value;
}

/** The BroadcastChannels of one browser: what one posts the others get (a copy, never the sender). */
export class FakeBrowser {
  private readonly open = new Set<ChannelLike & { name: string }>();
  readonly posted: { name: string; data: unknown }[] = [];

  readonly factory: ChannelFactory = (name) => {
    const { open, posted } = this;
    const channel: ChannelLike & { name: string } = {
      name,
      onmessage: null,
      postMessage(data) {
        posted.push({ name, data });
        for (const other of [...open]) if (other !== channel && other.name === name) other.onmessage?.({ data: clone(data) });
      },
      close() {
        open.delete(channel);
      },
    };
    this.open.add(channel);
    return channel;
  };

  /** Posts as some other tab would. */
  post(name: string, data: unknown): void {
    for (const other of [...this.open]) if (other.name === name) other.onmessage?.({ data: clone(data) });
  }

  messages(type?: string): { from: string; to: string | null; session: string | null; m: Record<string, unknown> }[] {
    return this.posted
      .map((p) => p.data as { from: string; to: string | null; session: string | null; m: Record<string, unknown> })
      .filter((e) => type === undefined || e.m.type === type);
  }

  get channels(): number {
    return this.open.size;
  }
}

export class FakeWorker implements WorkerLike {
  onmessage: WorkerLike["onmessage"] = null;
  onerror: WorkerLike["onerror"] = null;
  readonly received: unknown[] = [];
  terminated = false;

  postMessage(data: unknown): void {
    this.received.push(data);
  }

  terminate(): void {
    this.terminated = true;
  }

  tick(): void {
    this.onmessage?.({ data: 0 });
  }
}
