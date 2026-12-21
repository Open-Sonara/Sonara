import { describe, expect, it } from "vitest";
import { createFrame } from "../analysis/frame";
import { definePreset } from "../presets/define";
import { CATALOG } from "./catalog";
import { normalize } from "./normalize";
import { connect, rangesOf, USUAL_RANGES } from "./ranges";
import { sourceById } from "./sources";

const scene = (params: Record<string, unknown>) => {
  const doc = normalize(definePreset({ name: "T", description: "", category: "spectrum", tags: [], controls: [], layers: [{ id: "bars", type: "spectrum", params: params as never }, { id: "field", type: "gradient" }] })).doc!;
  return doc.scene;
};

describe("frequency ranges of a layer", () => {
  it("are the layer's own ranges when it shows them, the usual ones otherwise", () => {
    const plain = scene({});
    const own = rangesOf(plain.layers[0], CATALOG);
    expect(own[0]).toMatchObject({ key: "range", band: { from: 30, to: 16_000 } });
    expect(own.slice(1)).toEqual(USUAL_RANGES);
    const colored = rangesOf(scene({ ranges: true, r2: { from: 200, to: 900 } }).layers[0], CATALOG);
    expect(colored.map((r) => r.key)).toEqual(["range", "r1", "r2", "r3", "r4"]);
    expect(colored[2].band).toEqual({ from: 200, to: 900 });
    expect(rangesOf(plain.layers[1], CATALOG)).toEqual(USUAL_RANGES);
  });

  it("connect to a number from where it stands, halfway to its far end", () => {
    const s = scene({ height: 0.4 });
    const mapping = connect(s, { from: 60, to: 150 }, "layers.bars.params.height", CATALOG)!;
    expect(mapping).toMatchObject({ id: "m1", source: "band", band: { from: 60, to: 150 }, min: 0.4, max: 0.7, attack: 100 });
    // What it reads is the level of that range.
    const frame = createFrame(2048);
    Object.assign(frame, { hasSpectrum: true, bins: 1024, sampleRate: 48_000 });
    frame.spectrum.fill(0.8);
    expect(sourceById("band")!.read(frame, { time: 0, band: mapping.band })).toBeGreaterThan(0);
    // It fits into a document as it is.
    const withIt = normalize({ ...definePreset({ name: "T", description: "", category: "spectrum", tags: [], controls: [], layers: [{ id: "bars", type: "spectrum" }] }) as object, scene: { ...s, mappings: [mapping] } });
    expect(withIt.notes).toEqual([]);
    expect(connect(s, "beat", "layers.field.params.brightness", CATALOG)).toMatchObject({ source: "beat", min: 0.8, max: 0.4 });
  });

  it("refuse what can't be moved", () => {
    const s = scene({});
    expect(connect(s, "bass", "layers.bars.params.style", CATALOG)).toBeNull();
    expect(connect(s, "bass", "layers.bars.params.fall", CATALOG)).toBeNull();
    expect(connect(s, "bass", "layers.none.params.height", CATALOG)).toBeNull();
    expect(connect(s, "nothing", "layers.bars.params.height", CATALOG)).toBeNull();
  });
});
