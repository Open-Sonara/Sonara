import type { LayerEntry, LayerSpec } from "../../scene/definitions";
import { boolean, choice, color, gradient, integer, number } from "../../scene/schema";

const NEEDLE = { group: "Instrument", show_if: { key: "kind", values: ["needle"] } };
const TRACK = { group: "Shape", show_if: { key: "kind", values: ["bar", "peaks", "loudness", "correlation", "balance"] } };
const LEVEL = { group: "Reaction", show_if: { key: "kind", values: ["needle", "bar"] } };
const HOLD = { group: "Reaction", show_if: { key: "kind", values: ["bar", "peaks"] } };

export const PARAMS = [
  choice("kind", "Shows", "needle", {
    needle: "Volume with a needle (VU)",
    bar: "Volume as a bar (VU)",
    peaks: "Peaks (PPM)",
    loudness: "Loudness (LUFS)",
    correlation: "How alike left and right are",
    balance: "Which side is louder",
  }, { group: "Shape" }),
  choice("channels", "Left and right", "both", { both: "Each its own", mix: "Together" }, { group: "Shape", show_if: { key: "kind", values: ["needle", "bar", "peaks"] } }),
  boolean("upright", "Stands upright", false, TRACK),
  number("thickness", "Thickness", 0.09, 0.01, 0.4, TRACK),
  integer("blocks", "Blocks", 48, 0, 120, { ...TRACK, help: "0: one piece" }),
  number("unlit", "Unlit part", 0.1, 0, 0.5, { ...TRACK, flash: 0.1 }),
  boolean("labels", "Scale and numbers", true, { group: "Shape" }),
  gradient("colors", "Colors", ["palette:0", "palette:1", "palette:2"], { ...TRACK, group: "Colors" }),
  color("zone", "Color of the loud end", "#d8402c", { group: "Colors" }),
  color("face", "Face", "#f1dfae", NEEDLE),
  color("ink", "Writing", "#2b2016", { ...NEEDLE, help: "Darkened or lightened when it can’t be read on the face" }),
  color("needle", "Needle", "#1d1512", NEEDLE),
  color("frame", "Frame", "#17181c", NEEDLE),
  number("lamp", "Light behind the face", 0.8, 0, 1, { ...NEEDLE, flash: 0.35 }),
  boolean("auto", "Set to the level of the song", false, { ...LEVEL, help: "Quiet songs move it as far as loud ones. The scale then has no numbers: they would be wrong." }),
  number("reference", "0 VU is at", -12, -30, 0, { ...LEVEL, unit: "dBFS", animatable: false }),
  number("hold", "Peaks stay", 1.2, 0, 5, { ...HOLD, unit: "s", animatable: false }),
  number("fall", "Falls by", 12, 4, 60, { ...HOLD, unit: "dB/s", animatable: false, show_if: { key: "kind", values: ["peaks"] } }),
] as const;

export const meters: LayerEntry = {
  spec: {
    type: "meters",
    label: "Meters",
    help: "Level meters like in a studio, with their real speed and scale",
    group: "spectrum",
    backends: ["webgl2", "canvas2d"],
    flashing: "none",
    motion: "medium",
    cost: 8,
    coverage: 0.5,
    params: PARAMS,
  } satisfies LayerSpec<typeof PARAMS>,
  needs: ({ channels, kind }) => ({ levels: true, waveform: true, stereo: channels !== "mix" || kind === "correlation" || kind === "balance" }),
  load: () => import("./layer"),
};
