import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "@/lib/api/client";
import { vizKeys } from "./keys";
import { importAccept, importersFor, vizModulesApi, type VizImporter } from "./modules";
import { neighborKey, neighborsApi, ownColors } from "./neighbors";

const importer = (key: string, suffixes: string[]): VizImporter => ({ module_id: "org.example.milk", module_name: "Milk", key, label: key, description: null, suffixes, healthy: true });

afterEach(() => vi.restoreAllMocks());

describe("importers of modules", () => {
  it("are offered for the files they read", () => {
    const all = [importer("milk", [".milk", ".milk2"]), importer("avs", [".avs"])];
    expect(importersFor("Royal Mashup (431).MILK", all).map((i) => i.key)).toEqual(["milk"]);
    expect(importersFor("notes.txt", all)).toEqual([]);
    expect(importAccept([".sonara-visualizer", ".json"], all)).toBe(".sonara-visualizer,.json,.milk,.milk2,.avs");
  });

  it("get the file's name and text", async () => {
    const post = vi.spyOn(api, "post").mockResolvedValue({});
    await vizModulesApi.read(importer("milk", [".milk"]), { name: "a.milk", text: "[preset00]" });
    expect(post).toHaveBeenCalledWith("/visualizer/modules/org.example.milk/milk/import", { name: "a.milk", text: "[preset00]" }, { signal: undefined });
  });
});

describe("the Visualizer of a playlist, Collection, Blend, era or chapter", () => {
  it("is asked and set in one place", async () => {
    const put = vi.spyOn(api, "put").mockResolvedValue({});
    await neighborsApi.put("blend", "b1", { preset: "builtin:aurora" });
    expect(put).toHaveBeenCalledWith("/visualizer/for/blend/b1", { action: { preset: "builtin:aurora" }, enabled: true });
    expect(neighborKey("era", "e1").slice(0, vizKeys.rules.length)).toEqual([...vizKeys.rules]);
  });

  it("offers its colors only when they make a palette", () => {
    const colors = (palette: string[]) => ({ basis: "covers" as const, primary: palette[0] ?? null, vivid: palette[0] ?? null, palette });
    expect(ownColors(colors(["#102030", "#405060"]))).toEqual({ palette: "custom", colors: ["#102030", "#405060"] });
    expect(ownColors(colors(["#102030"]))).toBeNull();
    expect(ownColors(null)).toBeNull();
  });
});
