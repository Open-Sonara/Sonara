import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import type { EffectEntry, LayerEntry } from "./definitions";
import { accessibilityFloor } from "./floor";
import type { Lookup } from "./live";
import type { Scene } from "./types";

interface Vectors {
  catalog: { layers: LayerEntry["spec"][]; effects: EffectEntry["spec"][] };
  cases: { name: string; scene: Scene; flashing: string; motion: string }[];
}

// The server's tests read the same file.
const vectors = JSON.parse(readFileSync(resolve(__dirname, "../../../../../server/tests/data/visualizer_floor.json"), "utf8")) as Vectors;
const lookup: Lookup = {
  layer: (type) => {
    const spec = vectors.catalog.layers.find((l) => l.type === type);
    return spec ? ({ spec } as LayerEntry) : null;
  },
  effect: (type) => {
    const spec = vectors.catalog.effects.find((e) => e.type === type);
    return spec ? ({ spec } as EffectEntry) : null;
  },
};

describe("accessibility floor", () => {
  it.each(vectors.cases.map((c) => [c.name, c] as const))("%s", (_name, c) => {
    expect(accessibilityFloor(c.scene, lookup)).toEqual({ flashing: c.flashing, motion: c.motion });
  });
});
