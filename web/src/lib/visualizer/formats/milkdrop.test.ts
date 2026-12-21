import { describe, expect, it } from "vitest";
import { normalize } from "../scene/normalize";
import { CONVERTED } from "./__fixtures__/converted";
import { MILK } from "./__fixtures__/milk";
import { exportButterchurn, importButterchurn } from "./butterchurn";
import { exportMilkdrop, importMilkdrop } from "./milkdrop";

const PARTLY = new Set(["pictures", "hostile", "broken", "unusual"]);

describe("importing MilkDrop presets", () => {
  it.each(Object.entries(MILK))("%s becomes a preset that normalize takes as it is", (name, text) => {
    const result = importMilkdrop(text, { fileName: `Somebody - ${name}.milk` });
    const kept = text.replace(/\r\n/g, "\n");
    expect(result.compatibility).toBe(PARTLY.has(name) ? "partly" : "full");
    expect(result.changes).toEqual([]);
    const preset = result.preset!;
    expect(normalize(preset).notes).toEqual([]);
    expect(preset.meta).toMatchObject({ name, author: "Somebody", license: "", category: "abstract", tags: ["milkdrop"] });
    expect(preset.accessibility).toMatchObject({ flashing: "strong", motion: "high" });
    expect(preset.scene.layers).toMatchObject([{ id: "milk", type: "milkdrop", params: { preset: kept } }]);
    expect(preset.controls.map((c) => c.label).slice(0, 4)).toEqual(["Speed", "Reaction to the music", "Brightness", "Colors of the palette"]);
    // The controls stand where the layer's values are.
    expect(preset.controls.slice(0, 3).map((c) => c.default)).toEqual([0.5, 0.5, 0.5]);
    expect(exportMilkdrop(preset)).toBe(kept);
    expect(exportButterchurn(preset)).toBeNull();
  });

  it.each(Object.entries(CONVERTED))("converted %s becomes a preset, and comes back as it was", (name, text) => {
    const result = importButterchurn(text, { name: `Test ${name}`, author: "Somebody", license: "CC0-1.0" });
    expect(result.compatibility).toBe(PARTLY.has(name) ? "partly" : "full");
    expect(result.preset!.meta).toMatchObject({ name: `Test ${name}`, author: "Somebody", license: "CC0-1.0", tags: ["milkdrop", "butterchurn"] });
    expect(result.notes.some((n) => n.includes("license"))).toBe(false);
    expect(exportButterchurn(result.preset!)).toBe(text);
    expect(exportMilkdrop(result.preset!)).toBeNull();
  });

  it("names each part that is left out, with the line of the file", () => {
    const { problems, missing } = importMilkdrop(MILK.broken);
    const lines = MILK.broken.split("\n");
    expect(problems).toEqual([
      { line: lines.findIndex((l) => l.startsWith("per_frame_2=")) + 1, message: "per_frame_2: Something is wrong before “;”." },
      { line: lines.findIndex((l) => l.startsWith("warp_2=")) + 1, message: "warp_2: Something is wrong before “;”." },
    ]);
    expect(missing.map((m) => m.part)).toEqual(["the equations of each frame", "the warp shader"]);
    expect(importButterchurn(CONVERTED.unusual).missing.map((m) => m.part)).toEqual(["the equations of each frame", "the warp shader"]);
  });

  it("offers a control for each picture the preset asks for, with the cover in its place", () => {
    const { preset, notes } = importMilkdrop(MILK.pictures);
    expect(notes[0]).toBe("It shows pictures that aren’t part of the file (clouds). The cover stands in for them until you choose pictures.");
    expect(preset!.controls.at(-1)).toMatchObject({ label: "Picture for “clouds”", type: "image", targets: [{ path: "layers.milk.params.picture_1" }], default: "artwork" });
  });

  it("shortens files that are too long, and says no to those that still are", () => {
    const remarks = Array.from({ length: 3000 }, (_, i) => `// remark ${i} that only takes room`).join("\n");
    const long = `${MILK.compShader}${remarks}\n`;
    const result = importMilkdrop(long);
    expect(result.compatibility).toBe("full");
    expect(result.notes[0]).toMatch(/^It was shortened to fit/);
    expect(String(result.preset!.scene.layers[0].params.preset).length).toBeLessThan(65_536);
    const equations = Array.from({ length: 3000 }, (_, i) => `per_frame_${i + 1}=x${i} = sin(time*${i}) + cos(time*${i + 1});`).join("\n");
    expect(importMilkdrop(`[preset00]\n${equations}\n`)).toMatchObject({ preset: null, compatibility: "none", problems: [{ message: "Even without comments and spaces it’s longer than 64 KB, the most a preset can hold." }] });
  });

  it("says no to other files", () => {
    expect(importMilkdrop("just some text")).toMatchObject({ preset: null, compatibility: "none", problems: [{ message: "This isn’t a MilkDrop preset." }] });
    expect(importMilkdrop(CONVERTED.eel).compatibility).toBe("none");
    expect(importButterchurn(MILK.mesh).compatibility).toBe("none");
    expect(importButterchurn('{"baseVals": 5}').compatibility).toBe("none");
    expect(importMilkdrop(`zoom=1\n${"x".repeat(600_000)}`).problems[0].message).toBe("The file is larger than 512 KB.");
  });

  it("takes name and author from the file's name, as the packs write it", () => {
    expect(importMilkdrop(MILK.mesh, { fileName: "C:\\presets\\Some One + Other - Slow tunnel (mix).milk" }).preset!.meta).toMatchObject({ name: "Slow tunnel (mix)", author: "Some One + Other" });
    expect(importMilkdrop(MILK.mesh, { fileName: "untitled.milk" }).preset!.meta).toMatchObject({ name: "untitled", author: "" });
    expect(importMilkdrop(MILK.mesh).preset!.meta.name).toBe("Imported preset");
  });
});
