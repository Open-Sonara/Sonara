import { beforeEach, describe, expect, it } from "vitest";
import type { Track } from "@/lib/player/types";
import { createPlayerStore, selectCanNext, selectCurrentEntry, selectUpNext } from "./player-store";

const track = (id: string, durationMs = 180_000): Track => ({
  id,
  title: `Track ${id}`,
  artists: [{ id: `a-${id}`, name: `Artist ${id}` }],
  album: null,
  duration_ms: durationMs,
  artwork_url: null,
  stream_url: `/api/v1/tracks/${id}/stream`,
});

const tracks = (...ids: string[]) => ids.map((id) => track(id));

/** Deterministic "random" that reverses order in Fisher–Yates (always picks j = 0). */
const pickFirst = () => 0;

let store: ReturnType<typeof createPlayerStore>;
const state = () => store.getState();
const currentId = () => selectCurrentEntry(state())?.track.id;
const order = () => state().queue.map((e) => e.track.id);

beforeEach(() => {
  localStorage.clear();
  store = createPlayerStore(pickFirst);
});

describe("queue basics", () => {
  it("starts empty and ignores transport actions", () => {
    expect(state().index).toBe(-1);
    state().togglePlay();
    state().next();
    state().previous();
    state().seek(10);
    expect(state().isPlaying).toBe(false);
    expect(state().seekRequest).toBeNull();
  });

  it("setQueue starts at the given index and autoplays", () => {
    state().setQueue(tracks("a", "b", "c"), 1);
    expect(currentId()).toBe("b");
    expect(state().isPlaying).toBe(true);
    expect(state().status).toBe("loading");
  });

  it("setQueue clamps the start index and can skip autoplay", () => {
    state().setQueue(tracks("a", "b"), 9, { autoplay: false });
    expect(currentId()).toBe("b");
    expect(state().isPlaying).toBe(false);
  });

  it("playNext inserts after the current entry", () => {
    state().setQueue(tracks("a", "b", "c"), 0);
    state().playNext(tracks("x", "y"));
    expect(order()).toEqual(["a", "x", "y", "b", "c"]);
    expect(currentId()).toBe("a");
  });

  it("addToQueue appends; adding to an empty queue selects without playing", () => {
    state().addToQueue(track("a"));
    expect(currentId()).toBe("a");
    expect(state().isPlaying).toBe(false);
    state().addToQueue(tracks("b", "c"));
    expect(order()).toEqual(["a", "b", "c"]);
  });

  it("allows the same track twice with distinct uids", () => {
    state().setQueue(tracks("a"), 0);
    state().addToQueue(track("a"));
    const [first, second] = state().queue;
    expect(first.track.id).toBe(second.track.id);
    expect(first.uid).not.toBe(second.uid);
  });

  it("removing before the current entry keeps the current entry", () => {
    state().setQueue(tracks("a", "b", "c"), 2);
    state().removeFromQueue(state().queue[0].uid);
    expect(order()).toEqual(["b", "c"]);
    expect(currentId()).toBe("c");
  });

  it("removing the current entry moves to the following one", () => {
    state().setQueue(tracks("a", "b", "c"), 1);
    state().removeFromQueue(state().queue[1].uid);
    expect(currentId()).toBe("c");
    expect(state().isPlaying).toBe(true);
  });

  it("removing the current last entry stops on the new last one", () => {
    state().setQueue(tracks("a", "b"), 1);
    state().removeFromQueue(state().queue[1].uid);
    expect(currentId()).toBe("a");
    expect(state().isPlaying).toBe(false);
  });

  it("removing the only entry empties the queue", () => {
    state().setQueue(tracks("a"), 0);
    state().removeFromQueue(state().queue[0].uid);
    expect(state().queue).toEqual([]);
    expect(state().index).toBe(-1);
    expect(state().isPlaying).toBe(false);
  });

  it("moveInQueue reorders and tracks the current entry", () => {
    state().setQueue(tracks("a", "b", "c", "d"), 1);
    state().moveInQueue(3, 0);
    expect(order()).toEqual(["d", "a", "b", "c"]);
    expect(currentId()).toBe("b");
    state().moveInQueue(2, 3); // move the current entry itself
    expect(order()).toEqual(["d", "a", "c", "b"]);
    expect(currentId()).toBe("b");
    expect(state().baseOrder).toEqual(state().queue.map((e) => e.uid));
  });

  it("selectUpNext lists entries after the current one", () => {
    state().setQueue(tracks("a", "b", "c"), 1);
    expect(selectUpNext(state()).map((e) => e.track.id)).toEqual(["c"]);
  });

  it("clearing what's up next keeps the song playing, and what played before it", () => {
    state().setQueue(tracks("a", "b", "c", "d"), 1, { context: { type: "album", id: null } });
    const playing = state().queue[1].uid;
    state().clearUpcoming();
    expect(order()).toEqual(["a", "b"]);
    expect(state().queue[state().index].uid).toBe(playing);
    expect(state().isPlaying).toBe(true);
    expect(state().context).not.toBeNull();
    expect(state().baseOrder).toEqual(state().queue.map((e) => e.uid));
    // Nothing after it: nothing changes.
    state().clearUpcoming();
    expect(order()).toEqual(["a", "b"]);
  });

  it("clearing what's up next while shuffled keeps the original order of what stays", () => {
    state().setQueue(tracks("a", "b", "c", "d"), 1);
    state().toggleShuffle();
    state().clearUpcoming();
    expect(order()).toEqual(["b"]);
    state().toggleShuffle();
    expect(order()).toEqual(["b"]);
    expect(currentId()).toBe("b");
  });

  it("clearQueue empties everything and stops", () => {
    state().setQueue(tracks("a", "b"), 0);
    state().clearQueue();
    expect(state().queue).toEqual([]);
    expect(state().isPlaying).toBe(false);
  });
});

describe("edited tracks", () => {
  it("shows new details in every queue entry of the track, keeping its place and stream", () => {
    state().setQueue(tracks("1", "2", "1"), 1);
    state().play();
    const uids = state().queue.map((e) => e.uid);
    state().updateTracks([{ ...track("1"), title: "Alarm The Alarm", artists: [{ id: "w", name: "Write This Down" }], stream_url: "/elsewhere" }]);
    expect(state().queue.map((e) => e.track.title)).toEqual(["Alarm The Alarm", "Track 2", "Alarm The Alarm"]);
    expect(state().queue[0].track.artists[0].name).toBe("Write This Down");
    expect(state().queue[0].track.stream_url).toBe("/api/v1/tracks/1/stream");
    expect(state().queue.map((e) => e.uid)).toEqual(uids);
    expect([state().index, state().isPlaying]).toEqual([1, true]);
    const before = state().queue;
    state().updateTracks([track("9")]);
    expect(state().queue).toBe(before); // nothing queued changed
  });
});

describe("next / previous / ended with repeat modes", () => {
  it("next advances and stops at the end when repeat is off", () => {
    state().setQueue(tracks("a", "b"), 0);
    state().next();
    expect(currentId()).toBe("b");
    expect(selectCanNext(state())).toBe(false);
    state().next();
    expect(currentId()).toBe("b");
    expect(state().isPlaying).toBe(false);
    expect(state().seekRequest?.time).toBe(0);
  });

  it("next wraps around with repeat all", () => {
    state().setQueue(tracks("a", "b"), 1);
    state().setRepeat("all");
    expect(selectCanNext(state())).toBe(true);
    state().next();
    expect(currentId()).toBe("a");
    expect(state().isPlaying).toBe(true);
  });

  it("previous restarts the track after 3 seconds, otherwise goes back", () => {
    state().setQueue(tracks("a", "b"), 1);
    state().setProgress(10, 180);
    state().previous();
    expect(currentId()).toBe("b");
    expect(state().seekRequest?.time).toBe(0);
    state().setProgress(1, 180);
    state().previous();
    expect(currentId()).toBe("a");
  });

  it("previous at the start wraps only with repeat all", () => {
    state().setQueue(tracks("a", "b"), 0);
    state().previous();
    expect(currentId()).toBe("a");
    state().setRepeat("all");
    state().previous();
    expect(currentId()).toBe("b");
  });

  it("ended with repeat one replays the same entry", () => {
    state().setQueue(tracks("a", "b"), 0);
    state().setRepeat("one");
    const before = state().seekRequest?.id ?? 0;
    state().handleEnded();
    expect(currentId()).toBe("a");
    expect(state().isPlaying).toBe(true);
    expect(state().seekRequest?.time).toBe(0);
    expect(state().seekRequest!.id).toBeGreaterThan(before);
  });

  it("ended advances, wraps with repeat all, and stops with repeat off", () => {
    state().setQueue(tracks("a", "b"), 0);
    state().pause();
    state().handleEnded();
    expect(currentId()).toBe("b");
    expect(state().isPlaying).toBe(true);
    state().handleEnded();
    expect(currentId()).toBe("b");
    expect(state().isPlaying).toBe(false);
    state().setRepeat("all");
    state().play();
    state().handleEnded();
    expect(currentId()).toBe("a");
  });

  it("cycleRepeat goes off → all → one → off", () => {
    expect(state().repeat).toBe("off");
    state().cycleRepeat();
    expect(state().repeat).toBe("all");
    state().cycleRepeat();
    expect(state().repeat).toBe("one");
    state().cycleRepeat();
    expect(state().repeat).toBe("off");
  });
});

describe("shuffle", () => {
  it("keeps the current entry first and shuffles the rest", () => {
    state().setQueue(tracks("a", "b", "c", "d"), 1);
    state().toggleShuffle();
    expect(state().shuffle).toBe(true);
    expect(currentId()).toBe("b");
    expect(state().index).toBe(0);
    expect([...order()].sort()).toEqual(["a", "b", "c", "d"]);
    // With j always 0 the remaining [a, c, d] become [c, d, a].
    expect(order()).toEqual(["b", "c", "d", "a"]);
  });

  it("restores the original order, including entries added while shuffled", () => {
    state().setQueue(tracks("a", "b", "c", "d"), 1);
    state().toggleShuffle();
    state().addToQueue(track("e"));
    state().playNext(track("x"));
    state().removeFromQueue(state().queue.find((e) => e.track.id === "c")!.uid);
    state().next(); // now on "x"
    state().toggleShuffle();
    expect(state().shuffle).toBe(false);
    expect(order()).toEqual(["a", "b", "x", "d", "e"]);
    expect(currentId()).toBe("x");
  });

  it("setQueue with shuffle on starts with the chosen track", () => {
    state().toggleShuffle();
    state().setQueue(tracks("a", "b", "c"), 2);
    expect(currentId()).toBe("c");
    expect(state().index).toBe(0);
    expect(state().baseOrder.length).toBe(3);
    state().toggleShuffle();
    expect(order()).toEqual(["a", "b", "c"]);
    expect(currentId()).toBe("c");
  });
});

describe("volume, seek and persistence", () => {
  it("clamps volume and unmutes when raised", () => {
    state().toggleMute();
    expect(state().muted).toBe(true);
    state().setVolume(1.5);
    expect(state().volume).toBe(1);
    expect(state().muted).toBe(false);
    state().setVolume(-1);
    expect(state().volume).toBe(0);
  });

  it("seek clamps to the known duration", () => {
    state().setQueue(tracks("a"), 0);
    state().setProgress(0, 100);
    state().seek(500);
    expect(state().currentTime).toBe(100);
    state().seekBy(-200);
    expect(state().currentTime).toBe(0);
  });

  it("persists volume and queue to localStorage and rehydrates safely", async () => {
    state().setQueue(tracks("a", "b"), 1);
    state().setVolume(0.3);
    state().setRepeat("all");
    const raw = localStorage.getItem("sonara.player");
    expect(raw).toBeTruthy();
    const persisted = JSON.parse(raw!);
    expect(persisted.state.volume).toBe(0.3);
    expect(persisted.state).not.toHaveProperty("isPlaying");

    const next = createPlayerStore(pickFirst);
    await next.persist.rehydrate();
    expect(next.getState().queue.map((e) => e.track.id)).toEqual(["a", "b"]);
    expect(next.getState().index).toBe(1);
    expect(next.getState().volume).toBe(0.3);
    expect(next.getState().repeat).toBe("all");
    expect(next.getState().isPlaying).toBe(false);
  });

  it("reopens where the current track was, paused", async () => {
    state().setQueue(tracks("a", "b"), 1);
    state().setProgress(105, 285);
    const next = createPlayerStore(pickFirst);
    await next.persist.rehydrate();
    expect(next.getState().index).toBe(1);
    expect(next.getState().currentTime).toBe(105);
    expect(next.getState().seekRequest?.time).toBe(105); // the engine seeks there once the track loads
    expect(next.getState().isPlaying).toBe(false);
  });

  it("ignores corrupt persisted data", async () => {
    localStorage.setItem("sonara.player", JSON.stringify({ state: { queue: [{ nope: true }], volume: "loud", index: 7 }, version: 1 }));
    const next = createPlayerStore(pickFirst);
    await next.persist.rehydrate();
    expect(next.getState().queue).toEqual([]);
    expect(next.getState().index).toBe(-1);
    expect(next.getState().volume).toBe(0.8);
  });

  it("survives a throwing localStorage", async () => {
    const original = Storage.prototype.setItem;
    Storage.prototype.setItem = () => {
      throw new Error("QuotaExceededError");
    };
    try {
      expect(() => state().setVolume(0.5)).not.toThrow();
      expect(state().volume).toBe(0.5);
    } finally {
      Storage.prototype.setItem = original;
    }
  });
});

describe("what put a track into the queue", () => {
  const sources = () => state().queue.map((e) => [e.track.id, e.source?.kind ?? null]);
  const mix = { kind: "mix", ref: "daily-1" } as const;

  it("stays with it when the queue is reordered, shuffled and added to", () => {
    state().setQueue(tracks("a", "b", "c"), 0, { source: mix });
    state().addToQueue(track("d"), { kind: "autoplay" });
    state().playNext(track("e"), { kind: "search" });
    state().playNext(track("f"));
    expect(sources()).toEqual([["a", "mix"], ["f", null], ["e", "search"], ["b", "mix"], ["c", "mix"], ["d", "autoplay"]]);
    expect(selectCurrentEntry(state())?.source).toEqual(mix);
    state().moveInQueue(5, 1);
    state().toggleShuffle();
    expect(Object.fromEntries(sources())).toEqual({ a: "mix", b: "mix", c: "mix", d: "autoplay", e: "search", f: null });
    state().toggleShuffle();
    expect(Object.fromEntries(sources())).toEqual({ a: "mix", b: "mix", c: "mix", d: "autoplay", e: "search", f: null });
  });

  it("survives a reload", async () => {
    state().setQueue(tracks("a", "b"), 1, { source: mix });
    const reloaded = createPlayerStore(pickFirst);
    await reloaded.persist.rehydrate();
    expect(selectCurrentEntry(reloaded.getState())?.source).toEqual(mix);
  });

  it("comes with a remembered queue, and what's known here isn't lost when another device changes the queue", () => {
    state().restoreQueue(tracks("a", "b", "c"), 0, { positionSeconds: 0, shuffle: false, repeat: "off", context: null, sources: [null, { kind: "autoplay" }] });
    expect(sources()).toEqual([["a", null], ["b", "autoplay"], ["c", null]]);

    state().setQueue(tracks("a", "b", "c"), 0, { source: mix });
    state().rebaseQueue(tracks("x", "a", "c", "y"), 1, { shuffle: false, repeat: "off", context: null, sources: [{ kind: "autoplay" }, null, null, null] });
    expect(sources()).toEqual([["x", "autoplay"], ["a", "mix"], ["c", "mix"], ["y", null]]);
  });
});

describe("taking another device's queue while playing", () => {
  it("keeps the playing entry and playback, and takes the rest", () => {
    state().setQueue(tracks("a", "b", "c"), 1);
    state().setProgress(42, 180);
    const playing = selectCurrentEntry(state());
    state().rebaseQueue(tracks("x", "b", "y"), 1, { shuffle: true, repeat: "all", context: null });
    expect(order()).toEqual(["x", "b", "y"]);
    expect(selectCurrentEntry(state())).toBe(playing);
    expect(state().index).toBe(1);
    expect(state().isPlaying).toBe(true);
    expect(state().currentTime).toBe(42);
    expect(state().shuffle).toBe(true);
    expect(state().repeat).toBe("all");
    expect(state().baseOrder).toEqual(state().queue.map((e) => e.uid));
  });

  it("does nothing when the given place isn't the playing song", () => {
    state().setQueue(tracks("a", "b", "c"), 1);
    const before = state().queue;
    state().rebaseQueue(tracks("x", "y"), 0, { shuffle: false, repeat: "off", context: null });
    state().rebaseQueue(tracks("b"), 3, { shuffle: false, repeat: "off", context: null });
    expect(state().queue).toBe(before);
  });
});
