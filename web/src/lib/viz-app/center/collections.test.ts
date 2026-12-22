import { describe, expect, it } from "vitest";
import { cleanConfig, collectionSummary, durationWords, moved, placesWords, sameConfig, switchWords, withPresets } from "./collections";
import type { CollectionConfig } from "./types";

const config = (over: Partial<CollectionConfig> = {}): CollectionConfig => ({
  items: [
    { ref: "builtin:aurora", weight: 1 },
    { ref: "builtin:minimal", weight: 3 },
  ],
  order: "sequential",
  switch: { on: "track", seconds: 300, beats: 64 },
  transition: null,
  devices: [],
  device_types: [],
  themes: [],
  ...over,
});

describe("collections in words", () => {
  it("say how long, when it changes, and the whole line", () => {
    expect([durationWords(45), durationWords(300), durationWords(330), durationWords(5400), durationWords(3600)]).toEqual(["45 s", "5 min", "5 min 30 s", "1 h 30 min", "1 h"]);
    expect(switchWords({ on: "track", seconds: 300, beats: 64 })).toBe("changes with every song");
    expect(switchWords({ on: "time", seconds: 300, beats: 64 })).toBe("changes every 5 min");
    expect(switchWords({ on: "beat", seconds: 300, beats: 32 })).toBe("changes every 32 beats");
    expect(switchWords({ on: "quiet", seconds: 120, beats: 64 })).toBe("changes at a quiet moment after 2 min");
    expect(collectionSummary({ count: 1, order: "weighted", switch: { on: "track", seconds: 300, beats: 64 } })).toBe("1 preset · shuffled, by weight · changes with every song");
  });

  it("say where it plays by itself, or nothing", () => {
    expect(placesWords({ rotation: false, devices: [], device_types: [], themes: [] })).toBeNull();
    expect(placesWords({ rotation: true, devices: [], device_types: [], themes: [] })).toBe("Plays when nothing else was chosen");
    expect(placesWords({ rotation: false, devices: ["d1"], device_types: ["tv", "mobile"], themes: ["default", "t1"] }, (id) => (id === "t1" ? "Neon" : id))).toBe(
      "Plays by itself on TVs and phones, on one of your devices, with Sonara’s own look or Neon",
    );
  });
});

describe("changing a collection", () => {
  it("moves one preset to another place", () => {
    expect(moved(["a", "b", "c", "d"], 0, 2)).toEqual(["b", "c", "a", "d"]);
    expect(moved(["a", "b", "c"], 2, 0)).toEqual(["c", "a", "b"]);
    expect(moved(["a", "b"], 1, 9)).toEqual(["a", "b"]);
    expect(moved(["a", "b"], 5, 0)).toEqual(["a", "b"]);
  });

  it("adds presets once, at the end", () => {
    expect(withPresets([{ ref: "a", weight: 2 }], ["b", "a", "b", "c"])).toEqual([
      { ref: "a", weight: 2 },
      { ref: "b", weight: 1 },
      { ref: "c", weight: 1 },
    ]);
  });

  it("sends what the server takes: numbers within limits, each preset once", () => {
    const clean = cleanConfig(
      config({ items: [{ ref: "a", weight: 40 }, { ref: "a", weight: 1 }, { ref: "b", weight: 0 }], switch: { on: "time", seconds: 2, beats: 9999 }, transition: { type: "crossfade", duration: 12.34 } }),
    );
    expect(clean.items).toEqual([
      { ref: "a", weight: 10 },
      { ref: "b", weight: 1 },
    ]);
    expect(clean.switch).toEqual({ on: "time", seconds: 10, beats: 1024 });
    expect(clean.transition).toEqual({ type: "crossfade", duration: 10 });
    expect(sameConfig(config(), config())).toBe(true);
    expect(sameConfig(config(), config({ order: "random" }))).toBe(false);
  });
});
