import { onlineManager, QueryClient, QueryObserver } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { insightsStatus } from "../fixtures";
import { insightsKeys } from "../keys";
import { listeningKeys, type PageAsk } from "./api";
import { answer } from "./fixtures";
import { lastAnswers } from "./last-numbers";
import { answersFrom, countedAt, forgetAnswers, isKept, keepAnswers, KeptAnswers, LONGEST_ANSWER, MemoryAnswerStore, MOST_ANSWERS, notHere, readAnswers, type SavedAnswer, unreachable } from "./offline";

const ask: PageAsk = { period: { preset: "last_30" }, compare: "previous", filters: null };
const KEY = listeningKeys.overview(ask);
const THEN = Date.parse("2026-12-17T10:00:00Z");
const error = (status: number, code = "x", details: Record<string, unknown> | null = null) => new ApiError({ status, code, message: "x", details });

let client: QueryClient;
let store: MemoryAnswerStore;
const saved = (over: Partial<SavedAnswer> = {}): SavedAnswer => ({ id: JSON.stringify(over.key ?? KEY), owner: "ana", key: KEY, at: THEN, data: { plays: 12 }, ...over });
const tick = (ms = 0) => vi.advanceTimersByTimeAsync(ms);

/** A page that shows one answer. */
function watch(key: readonly unknown[], queryFn: () => Promise<unknown>) {
  const observer = new QueryObserver(client, { queryKey: key, queryFn, retry: false });
  return observer.subscribe(() => undefined);
}

async function keeping(owner = "ana") {
  const kept = new KeptAnswers(client, owner, store);
  await kept.start();
  return kept;
}

beforeEach(() => {
  vi.useFakeTimers({ now: Date.parse("2026-12-18T10:00:00Z") });
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  client.mount(); // as in the app: it asks again once there is a connection
  store = new MemoryAnswerStore();
});
afterEach(() => {
  client.unmount();
  onlineManager.setOnline(true);
  client.clear();
  vi.useRealTimers();
});

describe("what is kept", () => {
  it("is a person's own numbers, and what explains them", () => {
    for (const key of [KEY, insightsKeys.status, insightsKeys.vocabulary, insightsKeys.methodology, insightsKeys.dashboard("d1"), insightsKeys.achievements, insightsKeys.library]) expect(isKept(key)).toBe(true);
    for (const key of [insightsKeys.items(null), insightsKeys.server, insightsKeys.sharing, insightsKeys.exports, insightsKeys.jobs, insightsKeys.preferences, ["me"], ["library"]]) expect(isKept(key)).toBe(false);
  });

  it("is written down with its owner and its time, once the page is quiet", async () => {
    const kept = await keeping();
    client.setQueryData(KEY, { plays: 12 });
    client.setQueryData(insightsKeys.server, { disk: 1 });
    expect(store.answers.size).toBe(0);
    await tick(300);
    expect(await store.all()).toEqual([{ id: JSON.stringify(KEY), owner: "ana", key: KEY, at: Date.now() - 300, data: { plays: 12 } }]);
    client.setQueryData(KEY, { plays: 13 });
    kept.stop(); // leaving the center doesn't lose it
    await tick();
    expect((await store.all())[0].data).toEqual({ plays: 13 });
  });

  it("is not more than fits: the oldest go, and an answer that is too long isn't kept", async () => {
    await keeping();
    for (let i = 0; i <= MOST_ANSWERS; i++) client.setQueryData([...insightsKeys.numbers, "n", i], i, { updatedAt: THEN + i });
    client.setQueryData(KEY, "x".repeat(LONGEST_ANSWER));
    await tick(300);
    expect(store.answers.size).toBe(MOST_ANSWERS);
    expect(store.answers.has(JSON.stringify([...insightsKeys.numbers, "n", 0]))).toBe(false);
    expect(store.answers.has(JSON.stringify(KEY))).toBe(false);
  });
});

describe("giving it back", () => {
  it("happens without a connection, with the time it's from, and the newer answer follows when there is one again", async () => {
    await store.put([saved()], 80);
    await keeping();
    onlineManager.setOnline(false);
    const load = vi.fn(async () => ({ plays: 20 }));
    watch(KEY, load);
    await tick();
    expect(client.getQueryData(KEY)).toEqual({ plays: 12 });
    expect(client.getQueryState(KEY)!.dataUpdatedAt).toBe(THEN);
    expect(answersFrom(client, { online: false, openedAt: 0 })).toEqual({ at: THEN, why: "offline", some: false, missing: false, asking: false });
    onlineManager.setOnline(true);
    await tick();
    expect(client.getQueryData(KEY)).toEqual({ plays: 20 });
    expect(answersFrom(client, { online: true, openedAt: 0 })).toBeNull();
  });

  it("happens where the server can't be reached, but not where it refused or failed itself", async () => {
    await store.put([saved()], 80);
    await keeping();
    for (const status of [0, 503]) {
      client.clear();
      watch(KEY, async () => Promise.reject(error(status)));
      await tick();
      expect(client.getQueryData(KEY)).toEqual({ plays: 12 });
      expect(answersFrom(client, { online: true, openedAt: Date.now() })).toMatchObject({ at: THEN, why: "failed" });
    }
    for (const status of [403, 422, 500]) {
      client.clear();
      watch(KEY, async () => Promise.reject(error(status)));
      await tick();
      expect(client.getQueryData(KEY)).toBeUndefined();
    }
    expect([0, 502, 503, 504, 500, 404].map((s) => unreachable(error(s)))).toEqual([true, true, true, true, false, false]);
  });

  it("never takes the place of an answer while the server is asked", async () => {
    await store.put([saved()], 80);
    await keeping();
    let come: (data: unknown) => void = () => undefined;
    watch(KEY, () => new Promise((resolve) => (come = resolve)));
    await tick(1000);
    expect(client.getQueryData(KEY)).toBeUndefined();
    come({ plays: 20 });
    await tick(300);
    expect((await store.all())[0]).toMatchObject({ data: { plays: 20 } });
  });

  it("says what was never opened here", async () => {
    await keeping();
    onlineManager.setOnline(false);
    watch(KEY, async () => ({}));
    await tick();
    expect(answersFrom(client, { online: false, openedAt: 0 })).toEqual({ at: null, why: "offline", some: false, missing: true, asking: false });
    expect(notHere({ fetchStatus: "paused", isPending: true, isPlaceholderData: false })).toBe(true);
    expect(notHere({ fetchStatus: "paused", isPending: false, isPlaceholderData: true })).toBe(true); // another period's numbers
    expect(notHere({ fetchStatus: "paused", isPending: false, isPlaceholderData: false })).toBe(false);
  });
});

describe("forgetting", () => {
  it("happens when somebody else is signed in", async () => {
    await store.put([saved()], 80);
    await keeping("ben");
    expect(store.answers.size).toBe(0);
    onlineManager.setOnline(false);
    watch(KEY, async () => ({}));
    await tick();
    expect(client.getQueryData(KEY)).toBeUndefined();
  });

  it("happens when a part of the history is gone, also when another device deleted it", async () => {
    const status = insightsStatus();
    await store.put([saved(), saved({ key: insightsKeys.status, data: status })], 80);
    await keeping();
    client.setQueryData(insightsKeys.status, status); // as it was: nothing goes
    await tick(300);
    expect(store.answers.size).toBe(2);
    client.setQueryData(insightsKeys.status, { ...status, history: { ...status.history, first_day: status.history.last_day } });
    await tick(300);
    expect([...store.answers.keys()]).toEqual([JSON.stringify(insightsKeys.status)]);
  });

  it("happens when Insights is off", async () => {
    await store.put([saved()], 80);
    await keeping();
    watch(insightsKeys.status, async () => Promise.reject(error(403, "insights_disabled", { reason: "person" })));
    await tick();
    expect(store.answers.size).toBe(0);
  });

  it("is complete on signing out: nothing that still arrives is kept", async () => {
    await store.put([saved()], 80);
    const kept = keepAnswers(client, "ana", store);
    await kept.ready;
    client.setQueryData(KEY, { plays: 13 });
    await forgetAnswers({ signedOut: true });
    client.setQueryData(KEY, { plays: 14 });
    await tick(300);
    expect(store.answers.size).toBe(0);
  });

  it("goes on keeping what comes after a play was deleted", async () => {
    const kept = keepAnswers(client, "ana", store);
    await kept.ready;
    client.setQueryData(KEY, { plays: 13 });
    await forgetAnswers();
    expect(store.answers.size).toBe(0);
    client.setQueryData(KEY, { plays: 12 }, { updatedAt: Date.now() + 1 });
    await tick(300);
    expect((await store.all())[0].data).toEqual({ plays: 12 });
    kept.stop();
  });
});

describe("the time that is said", () => {
  it("is when the numbers were counted, not when they were asked for", () => {
    const counted = "2026-12-17T09:30:00Z";
    expect(countedAt({ computed_at: counted }, THEN)).toBe(Date.parse(counted));
    expect(countedAt({ answer: { computed_at: counted } }, THEN)).toBe(Date.parse(counted));
    expect(countedAt({ pages: [{ computed_at: counted }, { computed_at: "2026-12-17T09:59:00Z" }] }, THEN)).toBe(Date.parse(counted));
    expect(countedAt({ plays: 1 }, THEN)).toBe(THEN);
    expect(countedAt(null, THEN)).toBe(THEN);
    expect(countedAt({ computed_at: "soon" }, THEN)).toBe(THEN);
  });

  it("is the oldest one's, and tells some of a page from all of it", async () => {
    await store.put([saved()], 80);
    await keeping();
    const other = listeningKeys.recent;
    watch(other, async () => ({ now: true }));
    watch(KEY, async () => Promise.reject(error(0)));
    await tick();
    expect(answersFrom(client, { online: true, openedAt: Date.now() - 1000 })).toEqual({ at: THEN, why: "failed", some: true, missing: false, asking: false });
  });
});

describe("opening Sonara without a connection", () => {
  const status = saved({ key: insightsKeys.status, data: insightsStatus() });
  const overview = (over: Partial<SavedAnswer> = {}) => saved({ data: answer("overview"), ...over });

  it("has the last overview with the artists and tracks of the same period", async () => {
    const artists = saved({ key: listeningKeys.ranking("artists", ask, "plays", 5), data: answer("ranking_artists") });
    const others = saved({ key: listeningKeys.ranking("tracks", { ...ask, period: { preset: "year" } }, "plays", 5), data: answer("ranking_tracks") });
    await store.put([status, overview(), artists, others], 80);
    const last = lastAnswers(await readAnswers(store))!;
    expect(last.overview.period.label).toBe(answer("overview").period.label);
    expect(last.artists?.kind).toBe("artists");
    expect(last.tracks).toBeNull();
  });

  it("passes over numbers with a filter, which wouldn't say what was left out, and has nothing where nothing was opened", () => {
    const filtered = listeningKeys.overview({ ...ask, filters: { field: "genre", op: "eq", value: "g1" } });
    expect(lastAnswers([status, overview({ key: filtered })])).toBeNull();
    expect(lastAnswers([status])).toBeNull();
    expect(lastAnswers([])).toBeNull();
  });
});
