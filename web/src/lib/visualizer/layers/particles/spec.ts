import type { LayerEntry, LayerLink, LayerSpec } from "../../scene/definitions";
import { boolean, choice, gradient, image, integer, number } from "../../scene/schema";

const FROM = "Where they come from";
const MOVE = "How they move";
const MID = "Center";
const LOOK = "How they look";
const when = (key: string, ...values: string[]) => ({ show_if: { key, values } });

export const PARAMS = [
  integer("count", "Most at once", 3000, 10, 32_768, { help: "Fewer on weaker devices", group: FROM }),
  number("rate", "Flow", 0.8, 0, 1, { flash: 0.3, group: FROM }),
  number("burst", "Bursts", 0, 0, 1, { help: "Many at once, for a moment", flash: 0.25, group: FROM }),
  number("sparks", "Sparks", 0, 0, 1, { help: "Small ones that don't last", flash: 0.15, group: FROM }),
  number("life", "Lifetime", 4, 0.2, 30, { unit: "s", group: FROM }),
  number("life_varies", "Lifetime varies", 0.5, 0, 1, { group: FROM, advanced: true }),
  choice("emitter", "From", "area", { point: "A point", line: "A line", ring: "A ring", area: "An area", cover: "The cover", edge: "The edge" }, { group: FROM }),
  choice("side", "Which edge", "top", { top: "Top", bottom: "Bottom", left: "Left", right: "Right", around: "All around" }, { group: FROM, ...when("emitter", "edge") }),
  number("x", "Sideways", 0, -1.5, 1.5, { group: FROM }),
  number("y", "Up and down", 0, -1.5, 1.5, { group: FROM }),
  number("extent", "Width", 1, 0, 2, { group: FROM }),
  number("angle", "Angle of the line", 0, -180, 180, { unit: "°", step: 1, group: FROM, ...when("emitter", "line") }),
  number("speed", "Speed", 0.15, 0, 2, { group: MOVE }),
  number("direction", "Direction", 0, -180, 180, { unit: "°", step: 1, help: "0 is up", group: MOVE }),
  number("spread", "Spread", 360, 0, 360, { unit: "°", step: 1, group: MOVE }),
  boolean("outward", "Away from where they start", false, { group: MOVE }),
  number("gravity", "Gravity", 0, -2, 2, { group: MOVE }),
  number("wind", "Wind", 0, -2, 2, { group: MOVE }),
  number("drag", "Air", 1, 0, 5, { help: "How closely they follow the air", group: MOVE }),
  number("turbulence", "Turbulence", 0.3, 0, 2, { group: MOVE }),
  number("eddies", "Size of the eddies", 0.8, 0.1, 4, { group: MOVE, advanced: true }),
  choice("edges", "At the edges", "leave", { leave: "They fly out", bounce: "They bounce", wrap: "They come back" }, { group: MOVE }),
  boolean("pointer", "The pointer pushes them", false, { group: MOVE }),
  number("attract", "Pull", 0, -2, 2, { help: "To the center; below 0 away", group: MID }),
  number("swirl", "Swirl", 0, -2, 2, { group: MID }),
  number("cx", "Center sideways", 0, -1.5, 1.5, { group: MID }),
  number("cy", "Center up and down", 0, -1.5, 1.5, { group: MID }),
  number("obstacle", "Circle in the way", 0, 0, 1.5, { help: "Its size; 0 is none", group: MID }),
  choice("shape", "Shape", "dot", { dot: "Soft dot", ring: "Ring", spark: "Spark", petal: "Petal", snow: "Snowflake", star: "Star", image: "Image", cover: "Pieces of the cover" }, { group: LOOK }),
  image("image", "Image", "", { group: LOOK, ...when("shape", "image") }),
  number("size", "Size", 0.8, 0.05, 10, { unit: "%", flash: 0.3, group: LOOK }),
  number("variety", "Size varies", 0.5, 0, 1, { group: LOOK }),
  number("size_end", "Size at the end", 1, 0, 3, { unit: "×", group: LOOK }),
  number("streak", "Streaks", 0, 0, 1, { help: "Longer the faster they go", group: LOOK }),
  number("trails", "Trails", 0, 0, 1, { help: "Light left behind (WebGL)", flash: 0.2, group: LOOK }),
  number("tumble", "Tumbling", 0, 0, 1, { group: LOOK }),
  gradient("colors", "Colors", ["palette:0", "palette:1", "palette:2"], { group: LOOK }),
  choice("color_by", "Colors run", "life", { life: "Over their life", each: "Each its own", cover: "From the cover" }, { group: LOOK }),
  number("brightness", "Brightness", 1, 0, 2, { flash: 0.5, group: LOOK }),
  number("glow", "Glow", 0.4, 0, 1, { flash: 0.15, group: LOOK }),
  choice("mix", "Together", "light", { light: "Add up as light", paint: "Cover each other" }, { group: LOOK }),
] as const;

/** The switches of §59.9: each writes ordinary connections. */
export const LINKS: readonly LayerLink[] = [
  { id: "bass_size", label: "Bass → size", mappings: [{ source: "bass", param: "size", mode: "multiply", min: 1, max: 1.7, attack: 90, release: 450 }] },
  { id: "mid_direction", label: "Middle → direction", mappings: [{ source: "mid", param: "direction", mode: "add", min: 0, max: 50, attack: 400, release: 1500 }] },
  { id: "treble_sparks", label: "Treble → small sparks", mappings: [{ source: "treble", param: "sparks", min: 0, max: 0.6, attack: 60, release: 250 }] },
  { id: "beat_burst", label: "Beat → burst", mappings: [{ source: "beat", param: "burst", min: 0, max: 0.5, attack: 0, release: 160 }] },
];

export const particles: LayerEntry = {
  spec: {
    type: "particles",
    label: "Particles",
    help: "Many small things that drift, swirl and burst",
    group: "particles",
    backends: ["webgl2", "canvas2d"],
    flashing: "none",
    motion: "low",
    cost: 20,
    coverage: 0.6,
    params: PARAMS,
    links: LINKS,
  } satisfies LayerSpec<typeof PARAMS>,
  needs: () => ({}),
  load: () => import("./layer"),
};
