import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import type { PlaybackEventBatchRequest, PlaybackEventBatchResponse, PlaybackEventRequest, PlaybackEventResponse } from "@/lib/api/types";
import { BrowserOutboxStore, MemoryOutboxStore, oneTabAtATime, OUTBOX_LIMIT, PlayOutbox, type ExclusiveRun, type OutboxItem, type OutboxStore } from "./play-outbox";

/** Phase 43: plays that couldn't be reported wait on the device and are sent later, once, by one tab. */

const NOW = Date.parse("2026-11-27T20:00:00Z");
const DAY = 86_400_000;
const ANSWER: PlaybackEventResponse = { recorded: true, counted: true, completed: true, skipped: false };

const play = (id: string, over: Partial<PlaybackEventRequest> = {}): PlaybackEventRequest => ({
  client_event_id: id,
  track_id: "t1",
  started_at: new Date(Date.now() - 200_000).toISOString(),
  played_ms: 180_000,
  final: true,
  context: null,
  wall_ms: 180_000,
  client_time: new Date().toISOString(),
  ...over,
});

const offline = () => new ApiError({ status: 0, code: "network_error", message: "offline" });
const refused = (status: number, retryAfterSeconds: number | null = null) => new ApiError({ status, code: "x", message: "x", retryAfterSeconds });

/** A server: takes plays once it's `up`; `failing` answers instead with an error. */
function server() {
  const state = {
    failing: null as ApiError | null,
    events: [] as PlaybackEventRequest[],
    batches: [] as PlaybackEventBatchRequest[],
    event: vi.fn(async (body: PlaybackEventRequest): Promise<PlaybackEventResponse> => {
      if (state.failing) throw state.failing;
      state.events.push(body);
      return ANSWER;
    }),
    batch: vi.fn(async (body: PlaybackEventBatchRequest): Promise<PlaybackEventBatchResponse> => {
      if (state.failing) throw state.failing;
      state.batches.push(body);
      return { results: body.events.map((e) => ({ client_event_id: e.client_event_id, status: "recorded" })) };
    }),
    /** Ids taken, in order. */
    taken: () => [...state.batches.flatMap((b) => b.events), ...state.events].map((e) => e.client_event_id),
  };
  return state;
}

const free: ExclusiveRun = async (task) => {
  await task();
  return true;
};

const settle = () => vi.advanceTimersByTimeAsync(0);

/** Signed in, with the sending of what waited already over. */
async function setup(over: { store?: OutboxStore; version?: number; exclusively?: ExclusiveRun; to?: ReturnType<typeof server> } = {}) {
  const to = over.to ?? server();
  const store = over.store ?? new MemoryOutboxStore();
  const outbox = new PlayOutbox({ transport: to, store, exclusively: over.exclusively ?? free, version: () => over.version ?? 2, random: () => 0.5 });
  outbox.setAccount("me");
  await settle();
  return { outbox, to, store, waiting: async () => (await store.all()).map((i) => i.id).sort() };
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(NOW);
  localStorage.clear();
});
afterEach(() => vi.useRealTimers());

describe("plays that couldn't be reported", () => {
  it("wait, and are sent together once the server is back", async () => {
    const { outbox, to, waiting } = await setup();
    to.failing = offline();
    await outbox.deliver(play("b", { started_at: new Date(NOW - 10_000).toISOString() }), { keepalive: false });
    await outbox.deliver(play("a", { started_at: new Date(NOW - 400_000).toISOString() }), { keepalive: false });
    expect(await waiting()).toEqual(["a", "b"]);
    to.failing = null;
    vi.setSystemTime(NOW + 8 * 3_600_000);
    await outbox.flush();
    expect(to.batches).toHaveLength(1);
    expect(to.taken()).toEqual(["a", "b"]); // oldest first
    // the clock when it's sent, for the whole batch; not the one from back then
    expect(to.batches[0].client_time).toBe(new Date(NOW + 8 * 3_600_000).toISOString());
    expect(to.batches[0].events[0]).not.toHaveProperty("client_time");
    expect(to.batches[0].events[0]).toMatchObject({ played_ms: 180_000, wall_ms: 180_000, final: true });
    expect(await waiting()).toEqual([]);
    await outbox.flush();
    expect(to.batches).toHaveLength(1);
  });

  it("are tried again by themselves, less and less often", async () => {
    const { outbox, to, waiting } = await setup();
    to.failing = offline();
    await outbox.deliver(play("a"), { keepalive: false });
    const tries: number[] = [];
    to.batch.mockImplementation(async () => {
      tries.push(Math.round((Date.now() - NOW) / 1000));
      throw offline();
    });
    await vi.advanceTimersByTimeAsync(3_600_000);
    expect(tries.slice(0, 5)).toEqual([5, 15, 35, 75, 155]);
    expect(tries.length).toBeLessThan(14); // a quarter of an hour apart in the end
    to.batch.mockImplementation(async (body) => ({ results: body.events.map((e) => ({ client_event_id: e.client_event_id, status: "recorded" as const })) }));
    await vi.advanceTimersByTimeAsync(900_000);
    expect(await waiting()).toEqual([]);
  });

  it("wait as long as the server asks", async () => {
    const { outbox, to } = await setup();
    to.failing = refused(429, 120);
    await outbox.deliver(play("a"), { keepalive: false });
    await vi.advanceTimersByTimeAsync(119_000);
    expect(to.batch).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1_000);
    expect(to.batch).toHaveBeenCalledTimes(1);
  });

  it("wait once per play, with its last state", async () => {
    const { outbox, to, store, waiting } = await setup();
    to.failing = offline();
    await outbox.deliver(play("a", { final: false, played_ms: 15_000 }), { keepalive: false });
    await outbox.deliver(play("a", { final: false, played_ms: 30_000 }), { keepalive: false });
    expect((await store.all()).map((i) => i.body.played_ms)).toEqual([30_000]);
    // Back before the song ended: the end goes directly, and nothing waits any more.
    to.failing = null;
    await outbox.deliver(play("a"), { keepalive: false });
    await settle();
    expect(await waiting()).toEqual([]);
    expect(to.events).toHaveLength(1);
  });

  it("aren't kept when the server refuses them for good", async () => {
    const { outbox, to, waiting } = await setup();
    for (const status of [403, 404, 409, 422]) {
      to.failing = refused(status);
      await outbox.deliver(play(`x${status}`), { keepalive: false });
    }
    expect(await waiting()).toEqual([]);
    for (const status of [401, 408, 500, 503]) {
      to.failing = refused(status);
      await outbox.deliver(play(`y${status}`), { keepalive: false });
    }
    expect(await waiting()).toEqual(["y401", "y408", "y500", "y503"]);
  });

  it("survive the page closing before the server answers", async () => {
    const { outbox, to, store, waiting } = await setup();
    to.event.mockImplementation(() => new Promise(() => undefined)); // the page is gone before the answer
    void outbox.deliver(play("last"), { keepalive: true });
    await settle();
    expect(await waiting()).toEqual(["last"]);
    // The next page sends it again; the server knows it already, and it's done.
    const next = await setup({ store });
    next.to.batch.mockImplementation(async (body) => ({ results: body.events.map((e) => ({ client_event_id: e.client_event_id, status: "duplicate" as const })) }));
    await settle();
    expect(next.to.batch).toHaveBeenCalledTimes(1);
    expect(await next.waiting()).toEqual([]);
  });

  it("go one by one when the batch as a whole is refused, so an odd one can't hold up the others", async () => {
    const { outbox, to, waiting } = await setup();
    to.failing = offline();
    for (const id of ["a", "odd", "c"]) await outbox.deliver(play(id), { keepalive: false });
    to.failing = null;
    to.batch.mockRejectedValue(refused(422));
    to.event.mockImplementation(async (body) => {
      if (body.client_event_id === "odd") throw refused(422);
      to.events.push(body);
      return ANSWER;
    });
    await outbox.flush();
    expect(to.events.map((e) => e.client_event_id)).toEqual(["a", "c"]);
    expect(to.events[0].client_time).toBe(new Date(NOW).toISOString());
    expect(await waiting()).toEqual([]);
  });

  it("go one by one to older servers, with the fields those know", async () => {
    const { outbox, to, waiting } = await setup({ version: 1 });
    to.failing = offline();
    await outbox.deliver(play("a"), { keepalive: false });
    to.failing = null;
    await outbox.flush();
    expect(to.batch).not.toHaveBeenCalled();
    expect(Object.keys(to.events[0]).sort()).toEqual(["client_event_id", "context", "final", "played_ms", "started_at", "track_id"]);
    expect(await waiting()).toEqual([]);
  });
});

describe("what waits", () => {
  const item = (id: string, over: Partial<OutboxItem> = {}): OutboxItem => ({ id, account: "me", at: NOW, startedAt: NOW - 1000, body: play(id), ...over });

  it("is at most 2,000 plays (the oldest go) and 30 days old", async () => {
    const store = new MemoryOutboxStore();
    for (let i = 0; i < OUTBOX_LIMIT + 3; i += 1) await store.put(item(`p${i}`, { startedAt: NOW - DAY + i }), OUTBOX_LIMIT);
    const ids = new Set((await store.all()).map((i) => i.id));
    expect(ids.size).toBe(OUTBOX_LIMIT);
    expect(ids.has("p2")).toBe(false);
    expect(ids.has("p3")).toBe(true);
    await store.put(item("old", { startedAt: NOW - 31 * DAY }), OUTBOX_LIMIT + 1);
    const { to } = await setup({ store });
    await vi.advanceTimersByTimeAsync(1000);
    expect(to.batches).toHaveLength(20); // 100 at a time
    expect(to.taken()).not.toContain("old");
    expect(await store.all()).toEqual([]);
  });

  it("never goes out for someone else: another account's plays are dropped, the same person's are sent", async () => {
    const store = new MemoryOutboxStore();
    await store.put(item("theirs", { account: "someone" }), OUTBOX_LIMIT);
    await store.put(item("mine"), OUTBOX_LIMIT);
    const { to, waiting } = await setup({ store });
    await settle();
    expect(to.taken()).toEqual(["mine"]);
    expect(await waiting()).toEqual([]);
  });

  it("gets a moment on sign-out, then it's forgotten", async () => {
    const { outbox, to, waiting } = await setup();
    to.failing = offline();
    await outbox.deliver(play("a"), { keepalive: false });
    to.failing = null;
    await outbox.leave();
    expect(to.taken()).toEqual(["a"]);

    outbox.setAccount("me");
    await settle();
    to.event.mockImplementation(() => new Promise(() => undefined));
    void outbox.deliver(play("slow"), { keepalive: true });
    to.batch.mockImplementation(() => new Promise(() => undefined));
    await settle();
    const left = outbox.leave();
    await vi.advanceTimersByTimeAsync(2_000);
    await left;
    expect(await waiting()).toEqual([]);
    // nobody is signed in: nothing is kept
    to.event.mockRejectedValue(offline());
    await outbox.deliver(play("nobody"), { keepalive: false });
    expect(await waiting()).toEqual([]);
  });

  it("goes with the listening history, all of it or from a date on", async () => {
    const { outbox, to, waiting } = await setup();
    to.failing = offline();
    await outbox.deliver(play("old", { started_at: new Date(NOW - 5 * DAY).toISOString() }), { keepalive: false });
    await outbox.deliver(play("new"), { keepalive: false });
    await outbox.clear(new Date(NOW - DAY));
    expect(await waiting()).toEqual(["old"]);
    await outbox.clear();
    expect(await waiting()).toEqual([]);
  });

  it("keeps a newer state of a play that arrived while the older one was sent", async () => {
    const { outbox, to, store } = await setup();
    to.failing = offline();
    await outbox.deliver(play("a", { final: false, played_ms: 15_000 }), { keepalive: false });
    to.batch.mockImplementationOnce(async (body) => {
      await outbox.deliver(play("a"), { keepalive: false }); // still failing: the end of the song
      return { results: body.events.map((e) => ({ client_event_id: e.client_event_id, status: "recorded" as const })) };
    });
    await outbox.flush();
    expect((await store.all()).map((i) => [i.id, i.body.final])).toEqual([["a", true]]);
  });
});

describe("sending", () => {
  it("goes on for the person who just signed in when it was still at it for someone else", async () => {
    const { outbox, to, store } = await setup();
    let answer: (() => void) | undefined;
    to.batch.mockImplementationOnce(() => new Promise((_, fail) => (answer = () => fail(offline()))));
    to.failing = offline();
    await outbox.deliver(play("mine"), { keepalive: false });
    to.failing = null;
    void outbox.flush();
    await settle();
    expect(to.batch).toHaveBeenCalledTimes(1);

    outbox.setAccount("you");
    await store.put({ id: "yours", account: "you", at: NOW, startedAt: NOW, body: play("yours") }, OUTBOX_LIMIT);
    await settle();
    answer!();
    await settle();
    expect(to.taken()).toEqual(["yours"]);
  });
});

describe("two tabs", () => {
  /** Both tabs share the browser's storage and lock. */
  async function twoTabs(exclusively: (tab: number) => ExclusiveRun) {
    const to = server();
    const store = new MemoryOutboxStore();
    const tabs = await Promise.all([0, 1].map(async (tab) => (await setup({ store, to, exclusively: exclusively(tab) })).outbox));
    return { to, store, tabs };
  }

  async function bothSend({ to, store, tabs }: Awaited<ReturnType<typeof twoTabs>>) {
    to.failing = offline();
    await tabs[0].deliver(play("a"), { keepalive: false });
    await tabs[1].deliver(play("b"), { keepalive: false });
    to.failing = null;
    await Promise.all(tabs.map((tab) => tab.flush()));
    expect(to.taken().sort()).toEqual(["a", "b"]); // each once
    expect(await store.all()).toEqual([]);
  }

  it("send one at a time, with a lease where the browser has no Web Locks (plain HTTP)", async () => {
    await bothSend(await twoTabs(() => oneTabAtATime("lease")));
    expect(localStorage.getItem("lease")).toBeNull();
  });

  it("send one at a time with Web Locks", async () => {
    let held = false;
    const locks = {
      request: async (_: string, __: object, run: (lock: object | null) => Promise<boolean>) => {
        if (held) return run(null);
        held = true;
        try {
          return await run({});
        } finally {
          held = false;
        }
      },
    };
    Object.defineProperty(navigator, "locks", { configurable: true, value: locks });
    try {
      await bothSend(await twoTabs(() => oneTabAtATime("locks")));
    } finally {
      delete (navigator as { locks?: unknown }).locks;
    }
  });

  it("send what the other tab didn't see a little later", async () => {
    let busy = true;
    const { outbox, to, waiting } = await setup({
      exclusively: async (task) => {
        if (busy) return false;
        await task();
        return true;
      },
    });
    to.failing = offline();
    await outbox.deliver(play("a"), { keepalive: false });
    to.failing = null;
    await outbox.flush();
    expect(to.taken()).toEqual([]);
    busy = false;
    await vi.advanceTimersByTimeAsync(5_000);
    expect(to.taken()).toEqual(["a"]);
    expect(await waiting()).toEqual([]);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("take over from a tab that was closed while sending", async () => {
    localStorage.setItem("lease", `gone:${NOW + 30_000}`);
    const run = oneTabAtATime("lease");
    const task = vi.fn(async () => undefined);
    expect(await run(task)).toBe(false);
    vi.setSystemTime(NOW + 31_000);
    expect(await run(task)).toBe(true);
    // a lease from a clock that was far ahead doesn't block for ever
    localStorage.setItem("lease", `gone:${NOW + 400 * DAY}`);
    expect(await run(task)).toBe(true);
  });
});

// --- IndexedDB ---------------------------------------------------------------------------------------------------

/** As much of IndexedDB as the outbox uses: requests answer in a microtask, a transaction completes after the last. */
function fakeIndexedDb() {
  const rows = new Map<string, OutboxItem>();
  const request = <T>(pending: { open: number; done: () => void }, work: () => T) => {
    const r = { result: undefined as T, onsuccess: null as (() => void) | null };
    pending.open += 1;
    queueMicrotask(() => {
      r.result = work();
      r.onsuccess?.();
      pending.open -= 1;
      if (pending.open === 0) pending.done();
    });
    return r;
  };
  const transaction = () => {
    const tx = { oncomplete: null as (() => void) | null, onerror: null, onabort: null, objectStore: () => store };
    const pending = { open: 0, done: () => tx.oncomplete?.() };
    const store = {
      getAll: () => request(pending, () => [...rows.values()]),
      get: (id: string) => request(pending, () => rows.get(id)),
      count: () => request(pending, () => rows.size),
      put: (row: OutboxItem) => request(pending, () => void rows.set(row.id, structuredClone(row))),
      delete: (id: string) => request(pending, () => void rows.delete(id)),
      clear: () => request(pending, () => rows.clear()),
      index: () => ({
        openCursor: () => {
          const sorted = [...rows.values()].sort((a, b) => a.startedAt - b.startedAt);
          let at = 0;
          const r = { result: null as object | null, onsuccess: null as (() => void) | null };
          const step = () =>
            request(pending, () => {
              const row = sorted[at];
              r.result = row ? { delete: () => void rows.delete(row.id), continue: () => ((at += 1), step()) } : null;
            }).onsuccess = () => r.onsuccess?.();
          step();
          return r;
        },
      }),
    };
    return tx;
  };
  const db = { transaction, close: () => undefined, createObjectStore: () => ({ createIndex: () => undefined }), onversionchange: null };
  const open = vi.fn(() => {
    const r = { result: db, onupgradeneeded: null as (() => void) | null, onsuccess: null as (() => void) | null, onerror: null as (() => void) | null, error: null };
    queueMicrotask(() => {
      r.onupgradeneeded?.();
      r.onsuccess?.();
    });
    return r;
  });
  return { open, rows };
}

describe("the browser's store", () => {
  afterEach(() => vi.unstubAllGlobals());
  const item = (id: string, startedAt: number, at = 1): OutboxItem => ({ id, account: "me", at, startedAt, body: play(id) });

  it("keeps plays in IndexedDB, for the next page too", async () => {
    const idb = fakeIndexedDb();
    vi.stubGlobal("indexedDB", idb);
    const store = new BrowserOutboxStore();
    for (const [n, id] of ["c", "a", "b"].entries()) await store.put(item(id, 100 - n), 2);
    expect([...idb.rows.keys()]).toEqual(["c", "a"]); // "b" was the oldest of three where two may wait
    const next = new BrowserOutboxStore();
    expect((await next.all()).map((i) => i.id)).toEqual(["c", "a"]);
    await next.remove([{ id: "a", at: 99 }, { id: "c", at: 1 }]);
    expect([...idb.rows.keys()]).toEqual(["a"]); // a newer state than the one named stays
    await next.clear();
    expect(await store.all()).toEqual([]);
  });

  it("goes on in memory where IndexedDB can't be used", async () => {
    vi.stubGlobal("indexedDB", {
      open: () => {
        throw new DOMException("denied", "SecurityError");
      },
    });
    const store = new BrowserOutboxStore();
    await store.put(item("a", 1), 10);
    expect((await store.all()).map((i) => i.id)).toEqual(["a"]);
    await store.remove([{ id: "a" }]);
    expect(await store.all()).toEqual([]);
  });
});
