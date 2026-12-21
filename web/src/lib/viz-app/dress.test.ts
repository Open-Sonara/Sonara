import { describe, expect, it } from "vitest";
import { BUILTIN, loadBuiltin } from "@/lib/visualizer/presets/index";
import { CATALOG } from "@/lib/visualizer/scene/catalog";
import { controlsIn } from "@/lib/visualizer/scene/controls";
import { normalize } from "@/lib/visualizer/scene/normalize";
import type { PresetDocument } from "@/lib/visualizer/scene/types";
import { dress, wishesOf } from "./dress";
import type { VizLyrics } from "./types";

const load = async (id: string) => (await loadBuiltin(id))!;
const LYRICS: VizLyrics = { on: true, style: "line", size: 1, position: "bottom", background: true };

const checked = (doc: PresetDocument) => {
  const { doc: out, notes, error } = normalize(JSON.parse(JSON.stringify(doc)));
  expect(error).toBeUndefined();
  expect(notes).toEqual([]);
  return out!;
};

describe("the person's wishes on a preset", () => {
  it("add a title and lyrics where the preset has none, on top", async () => {
    const aurora = await load("aurora");
    const dressed = dress(aurora, { trackInfo: "change", lyrics: LYRICS });
    const types = dressed.scene.layers.map((l) => l.type);
    expect(types.slice(-2)).toEqual(["lyrics", "track-info"]);
    expect(dressed.scene.layers.at(-2)!.params).toMatchObject({ style: "subtitle", place: "bottom", plate: 0.55 });
    expect(dressed.scene.layers.at(-1)!.params).toMatchObject({ when: "change" });
    // The preset itself stays as it was.
    expect(aurora.scene.layers.map((l) => l.type)).not.toContain("lyrics");
    const out = checked(dressed);
    expect(out.scene.layers).toHaveLength(dressed.scene.layers.length);
    expect(out.scene.layers.at(-2)!.params.style).toBe("subtitle");
  });

  it("leave a preset's own lyrics and title as they are", async () => {
    const karaoke = await load("karaoke");
    const dressed = dress(karaoke, { trackInfo: "always", lyrics: { ...LYRICS, style: "scroll", position: "top" } });
    expect(dressed).toBe(karaoke);
  });

  it("hide titles with \"off\", and still covers", async () => {
    const vinyl = await load("vinyl");
    const dressed = dress(vinyl, { trackInfo: "off", artworkMotion: false });
    for (const layer of dressed.scene.layers) {
      if (layer.type === "track-info") expect(layer.visible).toBe(false);
      if (layer.type === "artwork") expect(layer.params.still).toBe(true);
      if (layer.type === "backdrop") expect(layer.params.drift).toBe(0);
    }
    checked(dressed);
  });

  it("change nothing without wishes, or with the settings' defaults on a preset that has a title", async () => {
    const halo = await load("halo");
    expect(dress(halo, {})).toBe(halo);
    expect(dress(halo, wishesOf({ track_info: "change", lyrics: { ...LYRICS, on: false }, artwork_motion: true }))).toBe(halo);
  });

  it("works on every built-in preset, also twice", async () => {
    for (const { id } of BUILTIN) {
      const preset = await load(id);
      const once = dress(preset, { trackInfo: "always", lyrics: { ...LYRICS, style: "words", size: 2.5 }, artworkMotion: false });
      checked(once);
      expect(dress(once, { trackInfo: "always", lyrics: LYRICS, artworkMotion: false })).toBe(once);
      // A simpler scene may leave some controls without anything to move: the stage then doesn't offer them (stage.controls).
      if (once.fallback) {
        const offered = controlsIn(once.controls, once.fallback, CATALOG);
        checked({ ...once, scene: once.fallback, controls: once.controls.filter((c) => offered.includes(c.id)) });
      }
    }
  });

  it("don't add a layer to a full scene", async () => {
    const aurora = await load("aurora");
    const full = { ...aurora, scene: { ...aurora.scene, layers: Array.from({ length: 16 }, (_, i) => ({ ...aurora.scene.layers[0], id: `l${i}` })) } };
    expect(dress(full, { trackInfo: "always", lyrics: LYRICS })).toBe(full);
  });
});
