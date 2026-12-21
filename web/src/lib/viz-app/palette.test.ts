import { describe, expect, it } from "vitest";
import { contrast, parseHex } from "@/lib/visualizer/scene/color";
import { GENRES, genreOf, simple } from "@/lib/visualizer/scene/genres";
import { DEFAULT_PALETTE, resolvePalette } from "@/lib/visualizer/scene/palette";
import type { PaletteSpec } from "@/lib/visualizer/scene/types";
import { colorsOf, colorsOfPixels, groundOf, lockPalette, paletteInputs, personPalette, themeOf } from "./palette";
import type { VizPalette } from "./types";

const PRESET: PaletteSpec = { ...DEFAULT_PALETTE, source: "artwork", behavior: "rotate", colors: ["#ffd166", "#ef476f", "#06d6a0"] };
const settings = (over: Partial<VizPalette> = {}): VizPalette => ({ source: "preset", colors: [], behavior: "fixed", locked: false, look: "normal", ...over });
const rgb = (hex: string) => parseHex(hex, [0, 0, 0, 1]);

describe("the person's palette", () => {
  it("leaves the preset's own alone unless asked", () => {
    expect(personPalette(settings(), PRESET)).toBeNull();
    expect(personPalette(null, PRESET)).toBeNull();
    expect(personPalette(settings({ behavior: "beat" }), PRESET)).toMatchObject({ source: "artwork", behavior: "beat", colors: PRESET.colors });
    expect(personPalette(settings(), PRESET, { contrast: "high" })).toMatchObject({ source: "artwork", contrast: "high", behavior: "rotate" });
  });

  it("takes the person's look, unless a page asks for another", () => {
    expect(personPalette(settings({ look: "monochrome" }), PRESET)).toMatchObject({ source: "artwork", monochrome: true });
    expect(personPalette(settings({ look: "high_contrast" }), PRESET)).toMatchObject({ source: "artwork", contrast: "high" });
    expect(personPalette(settings({ look: "high_contrast" }), PRESET, { contrast: "normal" })).toMatchObject({ source: "artwork", contrast: "normal" });
    expect(personPalette(settings({ look: "monochrome", source: "genre" }), PRESET)).toMatchObject({ source: "genre", monochrome: true });
  });

  it("takes another source with the person's way of moving", () => {
    expect(personPalette(settings({ source: "genre" }), PRESET)).toMatchObject({ source: "genre", behavior: "fixed", colors: PRESET.colors });
    expect(personPalette(settings({ source: "time", behavior: "rotate" }), PRESET, { monochrome: true })).toMatchObject({ source: "time", behavior: "rotate", monochrome: true });
  });

  it("uses their own colors on a deep ground of the first, with at least two of them", () => {
    const own = personPalette(settings({ source: "custom", colors: ["#3366FF", "nonsense", "#ff9900", "#00ff00"] }), PRESET)!;
    expect(own.colors).toEqual(["#3366ff", "#ff9900", "#00ff00"]);
    expect(own.background).toBe(groundOf("#3366ff"));
    expect(contrast(rgb(resolvePalette(own).text), rgb(own.background))).toBeGreaterThanOrEqual(4.5);
    expect(personPalette(settings({ source: "custom", colors: ["#123456"] }), PRESET)?.source).toBe("preset");
  });

  it("lets a rule choose the source, unless the person locked theirs", () => {
    expect(personPalette(settings({ source: "artwork" }), PRESET, { rule: "time" })?.source).toBe("time");
    expect(personPalette(settings({ source: "artwork", locked: true }), PRESET, { rule: "time" })?.source).toBe("artwork");
  });

  it("keeps the colors on screen as the person's own", () => {
    const inputs = paletteInputs({ track: { id: "t1" }, colors: { basis: "artwork", primary: "#1f7a6d", vivid: "#59c9a5", palette: ["#1f7a6d", "#071324"] } });
    const kept = lockPalette({ ...PRESET, behavior: "rotate" }, inputs);
    expect(kept).toEqual({ source: "custom", colors: resolvePalette(PRESET, inputs).colors, behavior: "rotate", locked: true, look: "normal" });
    // Kept colors look as they did.
    const again = resolvePalette(personPalette(settings(kept), PRESET)!, {});
    expect(again.colors).toEqual(kept.colors);
  });
});

describe("what the page knows", () => {
  it("takes the server's cover colors, the pixels only without them, and never invents any", () => {
    const stored = { basis: "artwork", primary: "#1F7A6D", vivid: "#59c9a5", palette: ["#1f7a6d", "#071324"] };
    expect(colorsOf(stored)).toEqual(["#1f7a6d", "#59c9a5", "#071324"]);
    expect(paletteInputs({ colors: stored, pixels: ["#ff0000"] }).artwork).toEqual(["#1f7a6d", "#59c9a5", "#071324"]);
    expect(paletteInputs({ colors: null, pixels: ["#ff0000"] }).artwork).toEqual(["#ff0000"]);
    expect(paletteInputs({ colors: { basis: "none", primary: null, vivid: null, palette: [] }, pixels: ["#ff0000"] }).artwork).toBeNull();
  });

  it("gives the song's id as seed, its genre's colors and the hour", () => {
    const inputs = paletteInputs({ track: { id: "t1", genres: [null, "Progressive House"] }, playlist: ["#112233", "#445566"], now: new Date(2026, 11, 21, 18, 30) });
    expect(inputs.seed).toBe("t1");
    expect(inputs.genre).toEqual(GENRES.find((g) => g.id === "house")!.colors);
    expect(inputs.hour).toBe(18.5);
    expect(inputs.playlist).toEqual(["#112233", "#445566"]);
    expect(paletteInputs({}).genre).toBeNull();
  });

  it("reads colors from pixels, the most common first, black borders hardly", () => {
    const pixels: number[] = [];
    const put = (count: number, r: number, g: number, b: number, a = 255) => {
      for (let i = 0; i < count; i += 1) pixels.push(r, g, b, a);
    };
    put(400, 0, 0, 0);
    put(300, 30, 90, 200);
    put(100, 240, 180, 20);
    put(500, 255, 0, 0, 0);
    const colors = colorsOfPixels(pixels);
    expect(colors[0]).toMatch(/^#1[0-9a-f]5[0-9a-f]c[0-9a-f]$/);
    expect(colors[1]).toMatch(/^#f[0-9a-f]b[0-9a-f]1[0-9a-f]$/);
    expect(colors).not.toContain("#ff0000");
    expect(colorsOfPixels([])).toEqual([]);
  });

  it("keeps a deep ground for the theme in light mode", () => {
    const dark = themeOf(["#7c5cff", null, "#7c5cff"], "#0b0b10", "#eeeeee")!;
    expect(dark).toEqual({ colors: ["#7c5cff", "#7c5cff"], background: "#0b0b10", text: "#eeeeee" });
    const light = themeOf(["#7c5cff", "#ff6b6b"], "#ffffff", "#111111")!;
    expect(light.background).toBe(groundOf("#7c5cff"));
    expect(contrast(rgb(light.text), rgb(light.background))).toBeGreaterThan(7);
    expect(themeOf([null], "#000000", null)).toBeNull();
  });
});

describe("colors by genre", () => {
  it("has 25 genres of four readable colors each", () => {
    expect(GENRES).toHaveLength(25);
    expect(new Set(GENRES.map((g) => g.id)).size).toBe(25);
    for (const genre of GENRES) {
      expect(genre.colors).toHaveLength(4);
      for (const color of genre.colors) {
        expect(color).toMatch(/^#[0-9a-f]{6}$/);
        expect(contrast(rgb(color), rgb("#101014"))).toBeGreaterThan(3);
      }
    }
  });

  it("finds a genre by whole words of its name, the more particular first", () => {
    const id = (...names: (string | null)[]) => genreOf(names)?.id ?? null;
    expect(id("Indie Rock")).toBe("indie");
    expect(id("Pop Punk")).toBe("punk");
    expect(id("R&B")).toBe("rnb");
    expect(id("Hip-Hop/Rap")).toBe("hiphop");
    expect(id("Drum & Bass")).toBe("dnb");
    expect(id("Deep House")).toBe("house");
    expect(id("Música Latina", "Reggaetón")).toBe("latin");
    expect(id("K-Pop")).toBe("kpop");
    expect(id("Rhythm and Blues")).toBe("rnb");
    expect(id("Delta Blues")).toBe("blues");
    // Not "pop" because "popular" begins with it.
    expect(id("Popular")).toBeNull();
    expect(id(null, "", "Spoken word")).toBeNull();
    expect(simple("Électro & Pop")).toBe(" electro and pop ");
  });
});
