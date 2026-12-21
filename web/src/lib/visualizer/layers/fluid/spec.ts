import type { LayerEntry, LayerLink, LayerSpec } from "../../scene/definitions";
import { boolean, gradient, integer, number } from "../../scene/schema";

const FLOW = "Flow";
const INK = "Ink";

export const PARAMS = [
  integer("jets", "Streams", 3, 1, 6, { help: "Each is moved by its own part of the sound, from low to high", group: FLOW }),
  number("force", "Force", 1, 0, 2, { flash: 0.15, group: FLOW }),
  number("calm", "When it's quiet", 0.35, 0, 1, { help: "How much moves without sound", group: FLOW }),
  number("curls", "Curls", 0.3, 0, 1, { help: "Small whirls are kept alive", group: FLOW }),
  number("thickness", "Thickness", 0.2, 0, 1, { help: "Thick liquids slow down sooner", group: FLOW }),
  number("kick", "Push on beats", 0.4, 0, 1, { help: "Outward from the middle; adds no ink", flash: 0.1, group: FLOW }),
  number("radius", "Width of the streams", 0.08, 0.02, 0.3, { group: FLOW }),
  boolean("pointer", "The pointer stirs it", false, { group: FLOW }),
  gradient("colors", "Colors", ["palette:0", "palette:1", "palette:2"], { help: "From the lowest stream to the highest", group: INK }),
  number("ink", "Ink", 1, 0, 2, { flash: 0.3, group: INK }),
  number("fade", "Ink fades", 0.35, 0, 1, { group: INK }),
  number("brightness", "Brightness", 1, 0, 2, { flash: 0.5, group: INK }),
  number("shading", "Relief", 0.3, 0, 1, { help: "Light falling on the ink from above", group: INK }),
] as const;

export const LINKS: readonly LayerLink[] = [
  { id: "bass_force", label: "Bass → force", mappings: [{ source: "bass", param: "force", mode: "multiply", min: 1, max: 1.8, attack: 80, release: 500 }] },
  { id: "energy_ink", label: "Loudness → ink", mappings: [{ source: "energy", param: "ink", mode: "multiply", min: 0.7, max: 1.4, attack: 300, release: 1200 }] },
];

export const fluid: LayerEntry = {
  spec: {
    type: "fluid",
    label: "Fluid",
    help: "Ink in moving water, pushed by the sound",
    group: "shader",
    backends: ["webgl2"],
    software: false,
    flashing: "none",
    motion: "medium",
    cost: 25,
    coverage: 1,
    params: PARAMS,
    links: LINKS,
  } satisfies LayerSpec<typeof PARAMS>,
  needs: (p) => ({ levels: true, spectrum: true, tempo: Number(p.kick) > 0 }),
  load: () => import("./layer"),
};
