/**
 * Sonara Insights (Phase 43), W1: the last answers stay readable without a connection (58.55). What a person's pages were
 * last told is kept in this browser, with the time it's from, and shown again only where the server can't be reached: never
 * in place of newer numbers, and always with its time (`components/insights/offline/answers-from.tsx`).
 *
 * Kept are one person's own numbers, on their device, until they sign out, somebody else signs in, part of the listening
 * history is deleted or Insights is turned off. Never kept: what is behind single numbers, the server's figures, files and
 * shares. Nothing here is sent anywhere. Not desktop-synced; no `next/*` imports.
 */
import type { Query, QueryCacheNotifyEvent, QueryClient, QueryKey } from "@tanstack/react-query";
import { ApiError, isApiError } from "@/lib/api/errors";
import { insightsOff } from "../api";
import { insightsKeys } from "../keys";
import type { InsightsStatus } from "../types";

export interface SavedAnswer {
  /** The question, as text. */
  id: string;
  /** Whose numbers these are. */
  owner: string;
  key: QueryKey;
  /** When the server was asked (ms). */
  at: number;
  data: unknown;
}

/** The newest answers that are kept, and how long one may be (as JSON). */
export const MOST_ANSWERS = 80;
export const LONGEST_ANSWER = 400_000;
const WRITE_AFTER_MS = 250;

const KEPT: readonly QueryKey[] = [insightsKeys.numbers, insightsKeys.status, insightsKeys.vocabulary, insightsKeys.methodology, insightsKeys.achievements, insightsKeys.library, insightsKeys.dashboards, insightsKeys.reports];
/** What stands behind a number is a list of plays somebody opened once. */
const LEFT_OUT: readonly QueryKey[] = [insightsKeys.items(null).slice(0, 3)];
/** Of these the pages say from when they are; the others are names and explanations. */
const DATED: readonly QueryKey[] = [insightsKeys.numbers, insightsKeys.achievements, insightsKeys.library];

const under = (key: QueryKey, roots: readonly QueryKey[]) => roots.some((root) => root.every((part, i) => key[i] === part));
export const isKept = (key: QueryKey) => under(key, KEPT) && !under(key, LEFT_OUT);
const idOf = (key: QueryKey) => JSON.stringify(key);

/** The server couldn't be reached, or only something in front of it answered. A refusal and a server's own error are answers. */
export const unreachable = (error: unknown) => isApiError(error) && (error.status === 0 || error.status === 502 || error.status === 503 || error.status === 504);

/** In place of waiting for a connection that isn't there. */
export const NOT_HERE = new ApiError({ status: 0, code: "offline", message: "This wasn’t opened on this device before, so it needs a connection." });

/** A question that waits for a connection, and has no answer of its own from before. */
export const notHere = (asked: { fetchStatus: string; isPending: boolean; isPlaceholderData: boolean }) => asked.fetchStatus === "paused" && (asked.isPending || asked.isPlaceholderData);

// --- where they are kept ----------------------------------------------------------------------------------------------------

export interface AnswerStore {
  all(): Promise<SavedAnswer[]>;
  /** Adds or replaces, then drops the oldest beyond `limit`. */
  put(answers: readonly SavedAnswer[], limit: number): Promise<void>;
  clear(): Promise<void>;
}

const DB_NAME = "sonara-insights";
const STORE = "answers";

/** IndexedDB. Where a browser has none (some private windows), nothing is kept. */
export class BrowserAnswerStore implements AnswerStore {
  private opening: Promise<IDBDatabase> | null = null;

  private open(): Promise<IDBDatabase> {
    this.opening ??= new Promise<IDBDatabase>((resolve, reject) => {
      const asked = indexedDB.open(DB_NAME, 1);
      asked.onupgradeneeded = () => asked.result.createObjectStore(STORE, { keyPath: "id" }).createIndex("at", "at");
      asked.onsuccess = () => resolve(asked.result);
      asked.onerror = () => reject(asked.error ?? new Error("IndexedDB isn't available"));
    }).catch((error: unknown) => {
      this.opening = null;
      throw error;
    });
    return this.opening;
  }

  private async run<T>(mode: IDBTransactionMode, work: (store: IDBObjectStore) => IDBRequest<T> | void): Promise<T | undefined> {
    const db = await this.open();
    return new Promise((resolve, reject) => {
      const transaction = db.transaction(STORE, mode);
      const asked = work(transaction.objectStore(STORE));
      transaction.oncomplete = () => resolve(asked ? asked.result : undefined);
      transaction.onerror = transaction.onabort = () => reject(transaction.error ?? new Error("IndexedDB failed"));
    });
  }

  all(): Promise<SavedAnswer[]> {
    return this.run("readonly", (store) => store.getAll() as IDBRequest<SavedAnswer[]>).then((found) => found ?? []);
  }

  async put(answers: readonly SavedAnswer[], limit: number): Promise<void> {
    await this.run("readwrite", (store) => {
      for (const answer of answers) store.put(answer);
      const count = store.count();
      count.onsuccess = () => {
        let extra = count.result - limit;
        if (extra <= 0) return;
        const oldest = store.index("at").openCursor();
        oldest.onsuccess = () => {
          if (!oldest.result || extra <= 0) return;
          extra -= 1;
          oldest.result.delete();
          oldest.result.continue();
        };
      };
    });
  }

  async clear(): Promise<void> {
    await this.run("readwrite", (store) => void store.clear());
  }
}

export class MemoryAnswerStore implements AnswerStore {
  readonly answers = new Map<string, SavedAnswer>();
  async all() {
    return [...this.answers.values()];
  }
  async put(answers: readonly SavedAnswer[], limit: number) {
    for (const answer of answers) this.answers.set(answer.id, answer);
    for (const old of [...this.answers.values()].sort((a, b) => a.at - b.at).slice(0, Math.max(0, this.answers.size - limit))) this.answers.delete(old.id);
  }
  async clear() {
    this.answers.clear();
  }
}

// --- keeping and giving back --------------------------------------------------------------------------------------------------

/** Part of the history is gone: an earlier first day stands for plays that were deleted, also on another device. */
function shorter(before: InsightsStatus["history"] | undefined, now: InsightsStatus["history"] | undefined): boolean {
  if (!before?.first_day || !now) return false;
  return now.first_day === null || now.first_day > before.first_day || (before.last_day !== null && (now.last_day === null || now.last_day < before.last_day));
}

/** Writes down what a person's pages are told, and gives it back where the server can't be reached. */
export class KeptAnswers {
  private saved = new Map<string, SavedAnswer>();
  private waiting = new Map<string, SavedAnswer>();
  private timer: ReturnType<typeof setTimeout> | null = null;
  private stops: (() => void)[] = [];
  private running = false;

  constructor(
    private readonly client: QueryClient,
    private readonly owner: string,
    private readonly store: AnswerStore,
  ) {}

  /** `stop()` ends it; what is kept stays for the next time. */
  async start(): Promise<void> {
    this.running = true;
    this.stops.push(this.client.getQueryCache().subscribe(this.heard));
    if (typeof window !== "undefined") {
      window.addEventListener("offline", this.offline);
      this.stops.push(() => window.removeEventListener("offline", this.offline));
    }
    const found = await this.store.all().catch((): SavedAnswer[] => []);
    if (!this.running) return;
    if (found.some((a) => a.owner !== this.owner)) await this.store.clear().catch(() => undefined);
    for (const answer of found) if (answer.owner === this.owner && !this.saved.has(answer.id)) this.saved.set(answer.id, answer);
    if (typeof navigator !== "undefined" && !navigator.onLine) this.offline();
    for (const query of this.client.getQueryCache().getAll()) this.giveBack(query);
  }

  stop(): void {
    this.running = false;
    for (const stop of this.stops.splice(0)) stop();
    if (this.timer !== null) {
      clearTimeout(this.timer);
      this.timer = null;
      void this.write();
    }
  }

  async forget(): Promise<void> {
    this.saved.clear();
    this.waiting.clear();
    if (this.timer !== null) clearTimeout(this.timer);
    this.timer = null;
    await this.store.clear().catch(() => undefined);
  }

  /** Without a connection a page finds what there is at once, instead of a moment later. */
  private readonly offline = () => {
    for (const { key, data, at } of this.saved.values()) if (this.client.getQueryData(key) === undefined) this.client.setQueryData(key, data, { updatedAt: at });
  };

  private readonly heard = (event: QueryCacheNotifyEvent) => {
    const { query } = event;
    if (!isKept(query.queryKey)) return;
    if (event.type === "updated" && event.action.type === "success") this.keep(query);
    else if (event.type === "updated" && event.action.type === "error" && insightsOff(query.state.error)) void this.forget();
    else if (event.type === "updated" || event.type === "observerAdded") this.giveBack(query);
  };

  private keep(query: Query): void {
    const { data, dataUpdatedAt: at } = query.state;
    const id = idOf(query.queryKey);
    const before = this.saved.get(id);
    if (data === undefined || (before && before.at >= at)) return;
    if (id === idOf(insightsKeys.status) && shorter((before?.data as InsightsStatus | undefined)?.history, (data as InsightsStatus).history)) void this.forget();
    if (JSON.stringify(data).length > LONGEST_ANSWER) return;
    const answer: SavedAnswer = { id, owner: this.owner, key: query.queryKey, at, data };
    this.saved.set(id, answer);
    this.waiting.set(id, answer);
    this.timer ??= setTimeout(() => void this.write(), WRITE_AFTER_MS);
  }

  private async write(): Promise<void> {
    this.timer = null;
    const answers = [...this.waiting.values()];
    this.waiting.clear();
    // Full, or not allowed: the pages work as before, only without a copy for later.
    if (answers.length) await this.store.put(answers, MOST_ANSWERS).catch(() => undefined);
  }

  private giveBack(query: Query): void {
    const { data, fetchStatus, error, fetchFailureReason } = query.state;
    if (data !== undefined || (fetchStatus !== "paused" && !unreachable(error ?? fetchFailureReason))) return;
    const saved = this.saved.get(idOf(query.queryKey));
    if (saved) this.client.setQueryData(query.queryKey, saved.data, { updatedAt: saved.at });
  }
}

const browserStore = new BrowserAnswerStore();
const canKeep = () => typeof indexedDB !== "undefined";
let current: KeptAnswers | null = null;

/** Keeps this person's answers from now on. `ready`: what was kept before is there (or there is nothing). */
export function keepAnswers(client: QueryClient, owner: string, store: AnswerStore | null = canKeep() ? browserStore : null): { ready: Promise<void>; stop: () => void } {
  if (!store) return { ready: Promise.resolve(), stop: () => undefined };
  const kept = new KeptAnswers(client, owner, store);
  current = kept;
  return {
    ready: kept.start(),
    stop: () => {
      kept.stop();
      if (current === kept) current = null;
    },
  };
}

/** Everything that was kept goes: after listening history was deleted, and (`signedOut`) when a person leaves this browser. */
export async function forgetAnswers({ signedOut = false } = {}): Promise<void> {
  const kept = current;
  const forgotten = kept?.forget();
  if (signedOut) {
    kept?.stop();
    current = null;
  }
  await forgotten;
  if (!kept && canKeep()) await browserStore.clear().catch(() => undefined);
}

/** What was kept, for opening Sonara without a connection; the newest first. */
export async function readAnswers(store: AnswerStore | null = canKeep() ? browserStore : null): Promise<SavedAnswer[]> {
  return store ? (await store.all().catch((): SavedAnswer[] => [])).sort((a, b) => b.at - a.at) : [];
}

// --- from when ------------------------------------------------------------------------------------------------------------------

export interface AnswersFrom {
  /** When the oldest of them was counted (ms). Null: there is nothing to show at all. */
  at: number | null;
  why: "offline" | "failed";
  /** Only some of the page's numbers are old. */
  some: boolean;
  /** Parts of the page that were never opened here. */
  missing: boolean;
  /** Newer ones are being asked for. */
  asking: boolean;
}

/** When an answer was counted, which can be before it was asked for; of a list, when its first page was. */
export function countedAt(data: unknown, updatedAt: number): number {
  const first = (data as { pages?: unknown[] } | null)?.pages?.[0] ?? data;
  const said = first as { computed_at?: unknown; answer?: { computed_at?: unknown } } | null;
  const at = typeof said?.computed_at === "string" ? said.computed_at : typeof said?.answer?.computed_at === "string" ? said.answer.computed_at : null;
  const counted = at ? Date.parse(at) : Number.NaN;
  return Number.isNaN(counted) ? updatedAt : Math.min(counted, updatedAt);
}

/** Newer answers couldn't be had for this one, or aren't there yet after a time without a connection. */
function isOld(query: Query, online: boolean, openedAt: number): boolean {
  const { data, status, fetchStatus, fetchFailureCount, dataUpdatedAt } = query.state;
  if (data === undefined) return false;
  return !online || status === "error" || fetchStatus === "paused" || fetchFailureCount > 0 || dataUpdatedAt < openedAt;
}

/** From when the numbers on the screen are, where they aren't the latest; null while everything is as it should be.
 *  `openedAt`: answers from before this app was opened were kept from another time. */
export function answersFrom(client: QueryClient, { online, openedAt }: { online: boolean; openedAt: number }): AnswersFrom | null {
  const shown = client.getQueryCache().getAll().filter((q) => q.isActive() && under(q.queryKey, DATED) && !under(q.queryKey, LEFT_OUT));
  const old = shown.filter((q) => isOld(q, online, openedAt));
  const missing = shown.some((q) => q.state.data === undefined && (q.state.fetchStatus === "paused" || (q.state.status === "error" && unreachable(q.state.error))));
  if (old.length === 0 && !missing) return null;
  return {
    at: old.length ? Math.min(...old.map((q) => countedAt(q.state.data, q.state.dataUpdatedAt))) : null,
    why: online ? "failed" : "offline",
    some: shown.some((q) => q.state.data !== undefined && !old.includes(q)),
    missing,
    asking: old.some((q) => q.state.fetchStatus === "fetching"),
  };
}
