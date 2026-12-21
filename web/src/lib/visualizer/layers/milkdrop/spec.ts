import type { LayerEntry, LayerSpec } from "../../scene/definitions";
import { code, image, number } from "../../scene/schema";
import { STARTER } from "./starter";

const picture = <K extends string>(key: K, n: number) => image(key, `Picture ${n}`, "artwork", { advanced: true, help: "In place of a file the preset asks for" });

export const PARAMS = [
  code("preset", "Preset", STARTER, { language: "milk" }),
  number("speed", "Speed", 1, 0.1, 2, { unit: "×" }),
  number("reaction", "Reaction to the music", 1, 0, 2, { flash: 0.3 }),
  number("brightness", "Brightness", 1, 0, 2, { flash: 0.5 }),
  number("tint", "Colors of the palette", 0, 0, 1),
  picture("picture_1", 1),
  picture("picture_2", 2),
  picture("picture_3", 3),
  picture("picture_4", 4),
] as const;

export const milkdrop: LayerEntry = {
  spec: {
    type: "milkdrop",
    label: "MilkDrop preset",
    help: "A picture that is made from the last one, written in the language of MilkDrop presets",
    group: "shader",
    backends: ["webgl2"],
    // The starter is calm. What an imported preset does is written into it by the importer.
    flashing: "mild",
    motion: "medium",
    cost: 40,
    coverage: 1,
    params: PARAMS,
    rebuild: ["preset"],
  } satisfies LayerSpec<typeof PARAMS>,
  needs: () => ({ levels: true, spectrum: true, waveform: true, stereo: true }),
  load: () => import("./layer"),
};
