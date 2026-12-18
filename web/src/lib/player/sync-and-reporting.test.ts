import { describe, expect, it, vi } from "vitest";
import type { PlaybackEventRequest, PlaybackEventResponse } from "@/lib/api/types";
import { ListeningReporter } from "./listening-reporter";
import { planQueueSync, putBodyFor, serverHolds, snapshotOf, sourcesFromServer, windowForServer, type QueueSnapshot } from "./queue-sync";

const snap = (over: Partial<QueueSnapshot> = {}): QueueSnapshot => ({
  trackIds: ["a", "b", "c"],
  index: 0,
  shuffle: false,
  repeat: "off",
  ...over,
});

describe("queue sync planning", () => {
  it("puts the first non-empty queue and ignores an empty one", () => {
    expect(planQueueSync(null, snap())).toEqual({ kind: "put" });
    expect(planQueueSync(null, snap({ trackIds: [] }))).toEqual({ kind: "none" });
  });

  it("puts when the track list changes (order, additions, removals)", () => {
    expect(planQueueSync(snap(), snap({ trackIds: ["a", "c", "b"] }))).toEqual({ kind: "put" });
    expect(planQueueSync(snap(), snap({ trackIds: ["a", "b"] }))).toEqual({ kind: "put" });
    expect(planQueueSync(snap(), snap({ trackIds: [] }))).toEqual({ kind: "put" });
  });

  it("patches only the fields that changed", () => {
    expect(planQueueSync(snap(), snap({ index: 2 }))).toEqual({ kind: "patch", fields: { current_index: 2 } });
    expect(planQueueSync(snap(), snap({ shuffle: true, repeat: "one" }))).toEqual({
      kind: "patch",
      fields: { shuffle: true, repeat_mode: "one" },
    });
    expect(planQueueSync(snap(), snap())).toEqual({ kind: "none" });
  });

  it("windows long queues around the current index", () => {
    const ids = Array.from({ length: 5000 }, (_, i) => `t${i}`);
    const w = windowForServer(ids, 4000);
    expect(w.trackIds).toHaveLength(2000);
    expect(w.trackIds[w.index]).toBe("t4000");
    const start = windowForServer(ids, 3);
    expect(start.trackIds[0]).toBe("t0");
    expect(start.index).toBe(3);
    const end = windowForServer(ids, 4999);
    expect(end.trackIds.at(-1)).toBe("t4999");
    expect(end.trackIds[end.index]).toBe("t4999");
    expect(windowForServer(["a"], 5)).toEqual({ trackIds: ["a"], index: 0 });
  });

  it("knows when the server holds the local queue (a long one as its window)", () => {
    expect(serverHolds(snap(), snap())).toBe(true);
    expect(serverHolds(snap(), snap({ index: 1 }))).toBe(false);
    expect(serverHolds(snap(), snap({ trackIds: ["a", "b"] }))).toBe(false);
    const ids = Array.from({ length: 5000 }, (_, i) => `t${i}`);
    const w = windowForServer(ids, 4000);
    expect(serverHolds(snap({ trackIds: w.trackIds, index: w.index }), snap({ trackIds: ids, index: 4000 }))).toBe(true);
    expect(serverHolds(snap({ trackIds: w.trackIds, index: w.index }), snap({ trackIds: ids, index: 4001 }))).toBe(false);
  });

  it("builds PUT bodies from the store state", () => {
    const state = {
      queue: [
        { uid: "u1", track: { id: "a" } },
        { uid: "u2", track: { id: "b" } },
      ],
      index: 1,
      shuffle: true,
      repeat: "all" as const,
    };
    const body = putBodyFor(snapshotOf(state as never), 12_345.6, { context: { type: "album", id: "01a21e5e-df1f-7087-ac95-71a8107ad078" }, expectedVersion: 4 });
    expect(body).toEqual({
      track_ids: ["a", "b"],
      current_index: 1,
      position_ms: 12346,
      shuffle: true,
      repeat_mode: "all",
      context: { type: "album", id: "01a21e5e-df1f-7087-ac95-71a8107ad078" },
      expected_version: 4,
    });
    expect(snapshotOf({ queue: [], index: -1, shuffle: false, repeat: "off" }).index).toBe(0);
  });

  it("tells servers that know it what started each track", () => {
    const entries = (n: number) => Array.from({ length: n }, (_, i) => ({ uid: `u${i}`, track: { id: `t${i}` }, ...(i % 2 ? { source: { kind: "autoplay" } } : { source: { kind: "mix", ref: "m1" } }) }));
    const state = { queue: entries(4), index: 1, shuffle: false, repeat: "off" as const };
    expect(putBodyFor(snapshotOf(state as never), 0, { withSources: true }).sources).toEqual(["mix:m1", "autoplay", "mix:m1", "autoplay"]);
    expect(putBodyFor(snapshotOf(state as never), 0)).not.toHaveProperty("sources"); // older servers refuse it
    // nothing to say: the server takes every track for one of the list's own
    expect(putBodyFor(snapshotOf({ ...state, queue: entries(1).map((e) => ({ ...e, source: undefined })) } as never), 0, { withSources: true })).not.toHaveProperty("sources");

    // a long queue is sent as a window: the sources are those of its tracks
    const long = putBodyFor(snapshotOf({ ...state, queue: entries(5001), index: 3001 } as never), 0, { withSources: true });
    expect(long.sources).toHaveLength(long.track_ids.length);
    long.track_ids.forEach((id, i) => expect(long.sources![i]).toBe(Number(id.slice(1)) % 2 ? "autoplay" : "mix:m1"));
    expect(sourcesFromServer(["context", "user", "autoplay", "radio:track:t1"])).toEqual([null, null, { kind: "autoplay" }, { kind: "radio", ref: "track:t1" }]);
    expect(sourcesFromServer(undefined)).toEqual([]);
  });
});

describe("listening reporter", () => {
  function setup(response: Partial<PlaybackEventResponse> = { recorded: true }) {
    let now = Date.parse("2026-11-27T20:00:00Z");
    const sent: { body: PlaybackEventRequest; keepalive: boolean }[] = [];
    const send = vi.fn(async (body: PlaybackEventRequest, options: { keepalive: boolean }) => {
      sent.push({ body, keepalive: options.keepalive });
      return { recorded: true, counted: false, completed: false, skipped: false, ...response };
    });
    let n = 0;
    const reporter = new ListeningReporter({ send, now: () => now, uuid: () => `evt-${++n}` });
    /** Simulates `seconds` of playback with 250 ms time updates. */
    const play = (fromSeconds: number, seconds: number) => {
      for (let t = 0.25; t <= seconds + 1e-9; t += 0.25) {
        now += 250;
        reporter.progress(fromSeconds + t);
      }
    };
    const advanceWall = (ms: number) => {
      now += ms;
    };
    return { reporter, sent, send, play, advanceWall };
  }

  it("reports progress about every 15 s and a final report at the end", () => {
    const { reporter, sent, play } = setup();
    reporter.start("t1", 0, { type: "album", id: "01a21e5e-df1f-7087-ac95-71a8107ad078" });
    play(0, 14);
    expect(sent).toHaveLength(0);
    play(14, 2);
    expect(sent).toHaveLength(1);
    expect(sent[0].body).toMatchObject({ client_event_id: "evt-1", track_id: "t1", final: false, played_ms: 15000, context: { type: "album", id: "01a21e5e-df1f-7087-ac95-71a8107ad078" } });
    expect(sent[0].body.started_at).toBe("2026-11-27T20:00:00.000Z");
    play(16, 15);
    expect(sent).toHaveLength(2);
    reporter.finish();
    expect(sent).toHaveLength(3);
    expect(sent[2].body).toMatchObject({ client_event_id: "evt-1", final: true, played_ms: 31000 });
  });

  it("does not count seeks", () => {
    const { reporter, play } = setup();
    reporter.start("t1", 0);
    play(0, 5);
    reporter.progress(120); // jumped ahead
    play(120, 5);
    expect(Math.round(reporter.playedMs)).toBe(10000);
    reporter.resync(30); // explicit seek back
    play(30, 1);
    expect(Math.round(reporter.playedMs)).toBe(11000);
  });

  it("does not report time while paused", () => {
    const { reporter, sent, play, advanceWall } = setup();
    reporter.start("t1", 0);
    play(0, 3);
    advanceWall(60_000); // paused for a minute: no updates
    expect(sent).toHaveLength(0);
    play(3, 0.25); // resumes: interval elapsed, so it reports what was played
    expect(sent).toHaveLength(1);
    expect(sent[0].body.played_ms).toBe(3250);
  });

  it("starts a new client_event_id per play and finishes the previous one", () => {
    const { reporter, sent, play } = setup();
    reporter.start("t1", 0);
    play(0, 5);
    reporter.start("t2", 0);
    expect(sent).toHaveLength(1);
    expect(sent[0].body).toMatchObject({ client_event_id: "evt-1", track_id: "t1", final: true });
    play(0, 2);
    reporter.finish({ keepalive: true });
    expect(sent[1].body).toMatchObject({ client_event_id: "evt-2", track_id: "t2", final: true, played_ms: 2000 });
    expect(sent[1].keepalive).toBe(true);
  });

  it("sends nothing for a play that never advanced", () => {
    const { reporter, sent } = setup();
    reporter.start("t1", 0);
    reporter.finish();
    expect(sent).toHaveLength(0);
  });

  it("goes quiet for the rest of a play once the server says recorded:false", async () => {
    const { reporter, sent, play } = setup({ recorded: false });
    reporter.start("t1", 0);
    play(0, 16);
    expect(sent).toHaveLength(1);
    await Promise.resolve();
    await Promise.resolve();
    play(16, 16);
    reporter.finish();
    expect(sent).toHaveLength(1);
  });

  it("swallows network errors", async () => {
    const send = vi.fn(async () => {
      throw new Error("offline");
    });
    const reporter = new ListeningReporter({ send, now: () => 0 });
    reporter.start("t1", 0);
    reporter.progress(1);
    expect(() => reporter.finish()).not.toThrow();
    await Promise.resolve();
    expect(send).toHaveBeenCalledTimes(1);
  });
});

describe("server contexts", () => {
  it("keeps the types the API stores and drops client-only ones", async () => {
    const { serverContext } = await import("./types");
    const id = "01a21e5e-df1f-7087-ac95-71a8107ad078";
    expect(serverContext({ type: "album", id })).toEqual({ type: "album", id });
    expect(serverContext({ type: "liked", id: null })).toEqual({ type: "liked", id: null });
    expect(serverContext({ type: "blend", id })).toEqual({ type: "blend", id }); // Phase 42
    expect(serverContext({ type: "genre", id })).toBeNull();
    expect(serverContext({ type: "radio", id: `track:${id}` })).toBeNull();
    expect(serverContext({ type: "playlist", id: "not-a-uuid" })).toEqual({ type: "playlist", id: null });
    expect(serverContext(null)).toBeNull();
  });
});
