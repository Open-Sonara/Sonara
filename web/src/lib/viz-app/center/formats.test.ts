import { describe, expect, it } from "vitest";
import { loadBuiltin } from "@/lib/visualizer/presets/index";
import { adjustable, changedValues, percent, valueOf, WEBGL_ONLY } from "./controls";
import { acceptedEndings, formatLabel, nameFromFile, readImport } from "./formats";

describe("reading an import", () => {
  it("says plainly what it can't read", async () => {
    expect(await readImport("   ")).toEqual({ error: "There is nothing in it." });
    expect(await readImport("x".repeat(3 * 1024 * 1024 + 1))).toEqual({ error: "It’s larger than 3 MB, more than a preset file can be." });
    expect(await readImport(JSON.stringify({ type: "template", kind: "layout", content: {} }))).toEqual({ error: "This is a template of something other than the Visualizer. Apply it from Templates." });
    expect(await readImport('{"format": "sonara.visualizer.preset", "meta": ', "cut.json")).toEqual({ error: "This file looks cut off or damaged: it isn’t complete JSON." });
    const unknown = await readImport("just some words", "notes.txt");
    expect("error" in unknown && unknown.error).toMatch(/^Sonara can’t read this\./);
  });

  it("reads Sonara's own preset through the engine's checks, with its credits", async () => {
    const doc = await loadBuiltin("minimal");
    const result = await readImport(`\ufeff${JSON.stringify({ ...doc, meta: { ...doc!.meta, name: "Lines", author: "Ana", license: "CC-BY-4.0" } })}`, "lines.json");
    expect("reading" in result).toBe(true);
    if (!("reading" in result)) return;
    expect(result.reading).toMatchObject({ kind: "preset", format: "sonara", name: "Lines", author: "Ana", license: "CC-BY-4.0", compatibility: "full", sourceText: null });
    expect(result.reading.document?.format).toBe("sonara.visualizer.preset");
  });

  it("refuses a preset the engine can't take, in its words", async () => {
    const result = await readImport(JSON.stringify({ format: "sonara.visualizer.preset", version: 99 }));
    expect("error" in result).toBe(true);
  });

  it("recognises collections and registry packages and keeps the file as it came", async () => {
    const collection = { format: "sonara.visualizer.collection", version: 1, name: "Evenings", items: [] };
    expect(await readImport(JSON.stringify(collection))).toMatchObject({ reading: { kind: "collection", name: "Evenings", file: collection } });
    const pkg = { type: "template", kind: "visualizer_preset", id: "io.example.dusk", name: "Dusk", author: "Ana", license: "MIT", content: { meta: { name: "Dusk" } } };
    expect(await readImport(JSON.stringify(pkg))).toMatchObject({ reading: { kind: "package", name: "Dusk", author: "Ana", license: "MIT", file: pkg } });
  });

  it("names things after their files and offers the endings it reads", () => {
    expect(nameFromFile("Geiss - Rain on the window.milk")).toBe("Rain on the window");
    expect(nameFromFile("plasma.frag")).toBe("plasma");
    expect(nameFromFile(null)).toBe("");
    expect(acceptedEndings([])).toEqual([".json", ".txt"]);
    expect(acceptedEndings(["milkdrop", "isf"])).toEqual([".json", ".milk", ".prjm", ".fs", ".frag", ".glsl", ".txt"]);
    expect(formatLabel("milkdrop")).toBe("MilkDrop preset");
    expect(formatLabel("avs")).toBe("Avs file");
  });
});

describe("a preset's controls in Adjust", () => {
  it("are those one can change without an editor, with their choices from the catalog", async () => {
    const doc = (await loadBuiltin("minimal"))!;
    const found = await adjustable(doc);
    expect(found.controls.map((c) => [c.label, c.type])).toEqual([
      ["Lines", "number"],
      ["Height", "number"],
      ["Size", "number"],
    ]);
    expect(found.elsewhere).toBe(1);
    for (const c of found.controls) expect(typeof c.default).toBe("number");
  });

  it("say which ones change the picture only with WebGL 2", async () => {
    // Feedback's simpler scene without WebGL 2 has none of what its controls move.
    const feedback = await adjustable((await loadBuiltin("feedback"))!);
    expect(feedback.controls.length).toBeGreaterThan(0);
    for (const c of feedback.controls) expect(c.help).toContain(WEBGL_ONLY);
    for (const c of (await adjustable((await loadBuiltin("minimal"))!)).controls) expect(c.help ?? "").not.toContain(WEBGL_ONLY);
  });

  it("keep saved values only while they still fit, and save only what differs", () => {
    const number = { id: "n", label: "N", help: null, type: "number" as const, default: 0.5, choices: [] };
    const choice = { id: "c", label: "C", help: null, type: "choice" as const, default: "a", choices: [{ value: "a", label: "A" }, { value: "b", label: "B" }] };
    const color = { id: "k", label: "K", help: null, type: "color" as const, default: "#ffffff", choices: [] };
    expect([valueOf(number, 3), valueOf(number, "x"), valueOf(choice, "z"), valueOf(choice, "b"), valueOf(color, "#ABCDEF"), valueOf(color, "red")]).toEqual([1, 0.5, "a", "b", "#abcdef", "#ffffff"]);
    expect(changedValues([number, choice], { n: 0.502, c: "b" })).toEqual({ c: "b" });
    expect(changedValues([number, choice], { n: 0.5 })).toBeNull();
    expect(percent(0.456)).toBe("46%");
  });
});
