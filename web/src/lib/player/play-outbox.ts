import type { PlaybackEventBatchRequest, PlaybackEventBatchResponse, PlaybackEventRequest, PlaybackEventResponse } from "@/lib/api/types";
import { isApiError } from "@/lib/api/errors";
import { safeStorage } from "@/lib/utils/safe-storage";
import { originalFields, REPORT_SCHEMA } from "./listening-reporter";

/**
 * Plays that couldn't be reported (offline, the server was away) wait here and are sent once it can be reached again.
 * The same play reported again replaces what waits: one entry per play, with its last state.
 *
 * Sonara Desktop uses this file as it is: give {@link PlayOutbox} a transport, and another {@link OutboxStore} if
 * IndexedDB isn't where it should wait. Call `setAccount` whenever someone signs in or the server changes, and `clear`
 * on sign-out and when the listening history is deleted.
 */

export const OUTBOX_LIMIT = 2_000;
export const OUTBOX_MAX_AGE_MS = 30 * 86_400_000;
export const OUTBOX_BATCH = 100;
const FIRST_RETRY_MS = 5_000;
const MAX_RETRY_MS = 15 * 60_000;

export interface OutboxItem {
  /** The play's client_event_id. */
  id: string;
  /** Whose play it is: it's never sent for anyone else. */
  account: string;
  /** When it was put here (ms); tells a newer state of the same play. */
  at: number;
  /** When the play started (ms). */
  startedAt: number;
  body: PlaybackEventRequest;
}

export interface OutboxStore {
  all(): Promise<OutboxItem[]>;
  /** Adds or replaces an item, then drops the oldest beyond `limit`. */
  put(item: OutboxItem, limit: number): Promise<void>;
  /** Removes items, each only while it's still the one named (a newer state stays). Without `at`: whatever it is. */
  remove(items: { id: string; at?: number }[]): Promise<void>;
  clear(): Promise<void>;
}

export interface OutboxTransport {
  event(body: PlaybackEventRequest, options: { keepalive: boolean }): Promise<PlaybackEventResponse | void>;
  batch(body: PlaybackEventBatchRequest): Promise<PlaybackEventBatchResponse>;
}

/** Runs `task` unless another tab is running one; says whether it ran. */
export type ExclusiveRun = (task: () => Promise<void>) => Promise<boolean>;

export interface OutboxDeps {
  transport: OutboxTransport;
  store?: OutboxStore;
  exclusively?: ExclusiveRun;
  /** `features.playback_events`: below 2, plays are sent one by one with the original fields. */
  version?: () => number;
  now?: () => number;
  random?: () => number;
}

// --- where they wait ---------------------------------------------------------------------------------------------

/** For browsers without IndexedDB (some private windows): what waits is lost with the page. */
export class MemoryOutboxStore implements OutboxStore {
  private items = new Map<string, OutboxItem>();

  async all(): Promise<OutboxItem[]> {
    return [...this.items.values()];
  }
  async put(item: OutboxItem, limit: number): Promise<void> {
    this.items.set(item.id, item);
    const oldest = [...this.items.values()].sort((a, b) => a.startedAt - b.startedAt);
    for (const old of oldest.slice(0, Math.max(0, oldest.length - limit))) this.items.delete(old.id);
  }
  async remove(items: { id: string; at?: number }[]): Promise<void> {
    for (const { id, at } of items) if (at === undefined || this.items.get(id)?.at === at) this.items.delete(id);
  }
  async clear(): Promise<void> {
    this.items.clear();
  }
}

const DB_NAME = "sonara-plays";
const STORE = "outbox";

/** IndexedDB, shared by the tabs of this browser. Falls back to memory for good once IndexedDB fails. */
export class BrowserOutboxStore implements OutboxStore {
  private opening: Promise<IDBDatabase> | null = null;
  private memory: MemoryOutboxStore | null = null;

  all(): Promise<OutboxItem[]> {
    return this.run(
      "readonly",
      (store) => store.getAll() as IDBRequest<OutboxItem[]>,
      (memory) => memory.all(),
    ).then((items) => items ?? []);
  }

  async put(item: OutboxItem, limit: number): Promise<void> {
    await this.run(
      "readwrite",
      (store) => {
        store.put(item);
        const count = store.count();
        count.onsuccess = () => {
          let extra = count.result - limit;
          if (extra <= 0) return;
          const cursor = store.index("startedAt").openCursor();
          cursor.onsuccess = () => {
            if (!cursor.result || extra <= 0) return;
            extra -= 1;
            cursor.result.delete();
            cursor.result.continue();
          };
        };
      },
      (memory) => memory.put(item, limit),
    );
  }

  async remove(items: { id: string; at?: number }[]): Promise<void> {
    if (items.length === 0) return;
    await this.run(
      "readwrite",
      (store) => {
        for (const { id, at } of items) {
          if (at === undefined) {
            store.delete(id);
            continue;
          }
          const found = store.get(id) as IDBRequest<OutboxItem | undefined>;
          found.onsuccess = () => {
            if (found.result?.at === at) store.delete(id);
          };
        }
      },
      (memory) => memory.remove(items),
    );
  }

  async clear(): Promise<void> {
    await this.run(
      "readwrite",
      (store) => {
        store.clear();
      },
      (memory) => memory.clear(),
    );
  }

  private async run<T>(mode: IDBTransactionMode, work: (store: IDBObjectStore) => IDBRequest<T> | void, otherwise: (memory: MemoryOutboxStore) => Promise<T>): Promise<T | undefined> {
    if (!this.memory) {
      try {
        const db = await this.open();
        return await new Promise<T | undefined>((resolve, reject) => {
          const transaction = db.transaction(STORE, mode);
          const request = work(transaction.objectStore(STORE));
          transaction.oncomplete = () => resolve(request ? request.result : undefined);
          transaction.onerror = transaction.onabort = () => reject(transaction.error);
        });
      } catch {
        this.opening = null;
        this.memory = new MemoryOutboxStore();
      }
    }
    return otherwise(this.memory);
  }

  private open(): Promise<IDBDatabase> {
    this.opening ??= new Promise((resolve, reject) => {
      const request = indexedDB.open(DB_NAME, 1);
      request.onupgradeneeded = () => {
        request.result.createObjectStore(STORE, { keyPath: "id" }).createIndex("startedAt", "startedAt");
      };
      request.onsuccess = () => {
        // Another tab wants to delete or upgrade it: let go, and open it again when it's needed.
        request.result.onversionchange = () => {
          request.result.close();
          this.opening = null;
        };
        resolve(request.result);
      };
      request.onerror = () => reject(request.error);
    });
    return this.opening;
  }
}

// --- one tab at a time -------------------------------------------------------------------------------------------

const LEASE_MS = 60_000;

/**
 * Web Locks where the browser has them. They need a secure context, so on plain-HTTP installs a lease in localStorage
 * does. Should two tabs send at once after all, the server takes every play once.
 */
export function oneTabAtATime(name: string, now: () => number = Date.now): ExclusiveRun {
  const me = Math.random().toString(36).slice(2);
  return async (task) => {
    if (typeof navigator !== "undefined" && typeof navigator.locks?.request === "function") {
      return navigator.locks.request(name, { ifAvailable: true }, async (lock) => {
        if (!lock) return false;
        await task();
        return true;
      });
    }
    const [holder, until] = (safeStorage.getItem(name) ?? "").split(":");
    if (holder && holder !== me && Number(until) > now() && Number(until) <= now() + LEASE_MS) return false;
    safeStorage.setItem(name, `${me}:${now() + LEASE_MS}`);
    try {
      await task();
    } finally {
      if ((safeStorage.getItem(name) ?? "").startsWith(`${me}:`)) safeStorage.removeItem(name);
    }
    return true;
  };
}

// --- sending -----------------------------------------------------------------------------------------------------

/** Whether a report that failed this way may go through later. Anything else the server refused for good. */
export function worthKeeping(error: unknown): boolean {
  if (!isApiError(error)) return true; // aborted, timed out
  // 401: signed out meanwhile; it waits for the same person to sign in again
  return error.status === 0 || error.status === 401 || error.status === 408 || error.status === 425 || error.status === 429 || error.status >= 500;
}

export class PlayOutbox {
  private readonly transport: OutboxTransport;
  private readonly store: OutboxStore;
  private readonly exclusively: ExclusiveRun;
  private readonly version: () => number;
  private readonly now: () => number;
  private readonly random: () => number;
  private account: string | null = null;
  /** Plays this page put into the store and hasn't seen go. */
  private readonly waiting = new Set<string>();
  /** Storage operations in their order, so a play's removal never overtakes its arrival. */
  private writes: Promise<unknown> = Promise.resolve();
  /** Reports on their way. */
  private readonly underway = new Set<Promise<unknown>>();
  private sending: { account: string; done: Promise<void> } | null = null;
  private failures = 0;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private stamp = 0;

  constructor(deps: OutboxDeps) {
    this.transport = deps.transport;
    this.store = deps.store ?? new BrowserOutboxStore();
    this.exclusively = deps.exclusively ?? oneTabAtATime("sonara.play-outbox");
    this.version = deps.version ?? (() => 1);
    this.now = deps.now ?? Date.now;
    this.random = deps.random ?? Math.random;
  }

  /**
   * Who is signed in here (an id that names the account on its server), or null. Plays waiting for someone else are
   * dropped; signing in again as the same person sends what waited.
   */
  setAccount(account: string | null): void {
    if (account === this.account) return;
    this.account = account;
    this.waiting.clear();
    this.failures = 0;
    this.later(null);
    if (!account) return;
    void this.write(async () => {
      const others = (await this.store.all()).filter((item) => item.account !== account);
      await this.store.remove(others.map(({ id }) => ({ id })));
    }).then(() => this.flush());
  }

  /**
   * Sends a report, or keeps it for later. Never throws; resolves to the server's answer when there was one. It's tried
   * even when the browser says it's offline: that's about the internet, and the server may be in the same room.
   */
  async deliver(body: PlaybackEventRequest, { keepalive }: { keepalive: boolean }): Promise<PlaybackEventResponse | void> {
    const id = body.client_event_id;
    // The page may be gone before the answer: keep the play now, and drop it when the answer does come.
    if (keepalive && body.final) void this.keep(body);
    const request = this.transport.event(body, { keepalive });
    this.underway.add(request);
    try {
      const answer = await request;
      if (this.waiting.delete(id)) void this.write(() => this.store.remove([{ id }]));
      if (this.failures > 0) {
        this.failures = 0;
        this.later(0);
      }
      return answer;
    } catch (error) {
      if (worthKeeping(error)) {
        if (!(keepalive && body.final)) await this.keep(body);
        this.retry(error);
      } else if (this.waiting.delete(id)) void this.write(() => this.store.remove([{ id }]));
    } finally {
      this.underway.delete(request);
    }
  }

  /** The person signs out: what's under way or waiting gets a moment to arrive, then the rest is forgotten. */
  async leave(withinMs = 2_000): Promise<void> {
    let timer: ReturnType<typeof setTimeout> | undefined;
    const moment = new Promise((resolve) => {
      timer = setTimeout(resolve, withinMs);
    });
    await Promise.race([Promise.allSettled([...this.underway, this.flush()]), moment]);
    clearTimeout(timer);
    this.setAccount(null);
    await this.clear();
  }

  /** Sends what waits (one tab at a time). Call it when the connection is back or the page is shown again. */
  flush(): Promise<void> {
    const account = this.account;
    if (!account) return Promise.resolve();
    this.later(null);
    if (this.sending?.account === account) return this.sending.done;
    if (this.sending) return this.sending.done.then(() => this.flush()); // someone else just signed in
    const done = this.exclusively(() => this.sendAll(account))
      .then(
        (ran) => {
          // Another tab is at it, and may have looked before this page's plays were there.
          if (!ran && this.waiting.size > 0) this.later(FIRST_RETRY_MS);
        },
        () => undefined, // storage or lock trouble: the next flush tries again
      )
      .finally(() => {
        this.sending = null;
      });
    this.sending = { account, done };
    return done;
  }

  /** Forgets plays that wait: all of them (sign-out, the history was deleted), or those that started at or after `since`. */
  clear(since?: Date): Promise<void> {
    if (!since) this.waiting.clear();
    return this.write(async () => {
      if (!since) return this.store.clear();
      const recent = (await this.store.all()).filter((item) => item.startedAt >= since.getTime());
      for (const { id } of recent) this.waiting.delete(id);
      await this.store.remove(recent.map(({ id }) => ({ id })));
    });
  }

  dispose(): void {
    this.later(null);
  }

  private async keep(body: PlaybackEventRequest): Promise<void> {
    const account = this.account;
    if (!account) return;
    this.waiting.add(body.client_event_id);
    this.stamp = Math.max(this.stamp + 1, this.now());
    const kept = { ...body };
    delete kept.client_time; // the clock when it's sent counts, not the clock now
    const item: OutboxItem = { id: body.client_event_id, account, at: this.stamp, startedAt: Date.parse(body.started_at), body: kept };
    await this.write(() => this.store.put(item, OUTBOX_LIMIT));
  }

  private write(task: () => Promise<void>): Promise<void> {
    const done = this.writes.then(task).catch(() => undefined);
    this.writes = done;
    return done;
  }

  private async sendAll(account: string): Promise<void> {
    await this.writes;
    const oldest = this.now() - OUTBOX_MAX_AGE_MS;
    const items = (await this.store.all()).filter((item) => item.account === account).sort((a, b) => a.startedAt - b.startedAt);
    const expired = items.filter((item) => !(item.startedAt >= oldest));
    await this.store.remove(expired);
    const due = items.filter((item) => item.startedAt >= oldest);
    for (let i = 0; i < due.length; i += OUTBOX_BATCH) {
      const batch = due.slice(i, i + OUTBOX_BATCH);
      if (this.account !== account) return; // signed out meanwhile
      try {
        await this.sendBatch(batch);
      } catch (error) {
        this.retry(error);
        return;
      }
      this.failures = 0;
      for (const item of batch) this.waiting.delete(item.id);
      await this.store.remove(batch);
    }
  }

  private async sendBatch(batch: OutboxItem[]): Promise<void> {
    if (this.version() >= REPORT_SCHEMA) {
      try {
        // Every play gets its own answer, and none is worth sending again: recorded, known already or refused for good.
        await this.transport.batch({ client_time: this.clock(), events: batch.map((item) => item.body) });
        return;
      } catch (error) {
        if (worthKeeping(error)) throw error;
        // The batch as a whole was refused: one by one, so a single odd play can't hold up the others.
      }
    }
    for (const item of batch) {
      const body = this.version() >= REPORT_SCHEMA ? { ...item.body, client_time: this.clock() } : originalFields(item.body);
      try {
        await this.transport.event(body, { keepalive: false });
      } catch (error) {
        if (worthKeeping(error)) throw error;
      }
      await this.store.remove([item]);
    }
  }

  private clock(): string {
    return new Date(this.now()).toISOString();
  }

  private retry(error: unknown): void {
    const asked = isApiError(error) && error.retryAfterSeconds ? error.retryAfterSeconds * 1000 : 0;
    const wait = Math.min(MAX_RETRY_MS, FIRST_RETRY_MS * 2 ** Math.min(this.failures, 10)) * (0.8 + this.random() * 0.4);
    this.failures += 1;
    this.later(Math.max(asked, wait));
  }

  private later(ms: number | null): void {
    if (this.timer !== null) clearTimeout(this.timer);
    this.timer = ms === null ? null : setTimeout(() => void this.flush(), ms);
  }
}
