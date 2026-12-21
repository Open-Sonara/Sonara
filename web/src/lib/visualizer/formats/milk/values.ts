/**
 * The numbers a preset starts every frame with: what they're called in a .milk file, in the converted packs and in
 * equations, and what they are when the file doesn't say.
 */
interface ValueSpec {
  /** In equations; the name everything here uses. */
  name: string;
  /** In .milk files, without case. */
  file: string;
  /** In the converted packs; the same as `name` when left out. */
  json?: string;
  default: number;
  min?: number;
  max?: number;
  whole?: boolean;
  /** Equations don't see it. */
  fixed?: boolean;
}

const v = (name: string, file: string, fallback: number, min = -1e6, max = 1e6, more: Partial<ValueSpec> = {}): ValueSpec => ({ name, file, default: fallback, min, max, ...more });
const on = (name: string, file: string, fallback: number, more: Partial<ValueSpec> = {}): ValueSpec => v(name, file, fallback, 0, 1, { whole: true, ...more });

export const PRESET_VALUES = [
  v("decay", "fdecay", 0.98, 0, 1),
  v("gamma", "fgammaadj", 2, 0, 8, { json: "gammaadj" }),
  v("echo_zoom", "fvideoechozoom", 2, 0.001, 1000),
  v("echo_alpha", "fvideoechoalpha", 0, 0, 1),
  v("echo_orient", "nvideoechoorientation", 0, 0, 3, { whole: true }),
  on("brighten", "bbrighten", 0),
  on("darken", "bdarken", 0),
  on("solarize", "bsolarize", 0),
  on("invert", "binvert", 0),
  v("fshader", "fshader", 0, 0, 1, { fixed: true }),
  v("blur1_min", "b1n", 0, 0, 1, { json: "b1n" }),
  v("blur2_min", "b2n", 0, 0, 1, { json: "b2n" }),
  v("blur3_min", "b3n", 0, 0, 1, { json: "b3n" }),
  v("blur1_max", "b1x", 1, 0, 1, { json: "b1x" }),
  v("blur2_max", "b2x", 1, 0, 1, { json: "b2x" }),
  v("blur3_max", "b3x", 1, 0, 1, { json: "b3x" }),
  v("blur1_edge_darken", "b1ed", 0.25, 0, 1, { json: "b1ed" }),
  v("wave_mode", "nwavemode", 0, 0, 15, { whole: true }),
  on("wave_additive", "badditivewaves", 0, { json: "additivewave" }),
  on("wave_usedots", "bwavedots", 0, { json: "wave_dots" }),
  on("wave_thick", "bwavethick", 0),
  on("wave_brighten", "bmaximizewavecolor", 1),
  on("wave_by_volume", "bmodwavealphabyvolume", 0, { json: "modwavealphabyvolume", fixed: true }),
  v("wave_alpha_start", "fmodwavealphastart", 0.75, 0, 10, { json: "modwavealphastart", fixed: true }),
  v("wave_alpha_end", "fmodwavealphaend", 0.95, 0, 10, { json: "modwavealphaend", fixed: true }),
  v("wave_a", "fwavealpha", 0.8, 0, 100),
  v("wave_scale", "fwavescale", 1, 0, 100, { fixed: true }),
  v("wave_smoothing", "fwavesmoothing", 0.75, 0, 0.9, { fixed: true }),
  v("wave_mystery", "fwaveparam", 0, -1, 1),
  v("wave_r", "wave_r", 1, 0, 1),
  v("wave_g", "wave_g", 1, 0, 1),
  v("wave_b", "wave_b", 1, 0, 1),
  v("wave_x", "wave_x", 0.5, 0, 1),
  v("wave_y", "wave_y", 0.5, 0, 1),
  v("mv_x", "nmotionvectorsx", 12, 0, 64),
  v("mv_y", "nmotionvectorsy", 9, 0, 48),
  v("mv_dx", "mv_dx", 0, -1, 1),
  v("mv_dy", "mv_dy", 0, -1, 1),
  v("mv_l", "mv_l", 0.9, 0, 5),
  v("mv_r", "mv_r", 1, 0, 1),
  v("mv_g", "mv_g", 1, 0, 1),
  v("mv_b", "mv_b", 1, 0, 1),
  v("mv_a", "mv_a", 0, 0, 1),
  v("zoom", "zoom", 1, 0.0001, 1000),
  v("zoomexp", "fzoomexponent", 1, 0.0001, 1000),
  v("rot", "rot", 0),
  v("cx", "cx", 0.5),
  v("cy", "cy", 0.5),
  v("dx", "dx", 0),
  v("dy", "dy", 0),
  v("warp", "warp", 1),
  v("sx", "sx", 1),
  v("sy", "sy", 1),
  v("warp_speed", "fwarpanimspeed", 1, 0, 1000, { json: "warpanimspeed", fixed: true }),
  v("warp_scale", "fwarpscale", 1, 0.0001, 1000, { json: "warpscale", fixed: true }),
  on("wrap", "btexwrap", 1),
  on("darken_center", "bdarkencenter", 0),
  v("ob_size", "ob_size", 0.01, 0, 0.5),
  v("ob_r", "ob_r", 0, 0, 1),
  v("ob_g", "ob_g", 0, 0, 1),
  v("ob_b", "ob_b", 0, 0, 1),
  v("ob_a", "ob_a", 0, 0, 1),
  v("ib_size", "ib_size", 0.01, 0, 0.5),
  v("ib_r", "ib_r", 0.25, 0, 1),
  v("ib_g", "ib_g", 0.25, 0, 1),
  v("ib_b", "ib_b", 0.25, 0, 1),
  v("ib_a", "ib_a", 0, 0, 1),
] as const;

export const WAVE_VALUES = [
  on("enabled", "enabled", 0, { fixed: true }),
  v("samples", "samples", 512, 0, 512, { whole: true }),
  v("sep", "sep", 0, 0, 512, { whole: true, fixed: true }),
  v("scaling", "scaling", 1, -1e4, 1e4, { fixed: true }),
  v("smoothing", "smoothing", 0.5, 0, 1, { fixed: true }),
  on("spectrum", "bspectrum", 0, { fixed: true }),
  on("usedots", "busedots", 0, { fixed: true }),
  on("thick", "bdrawthick", 0, { fixed: true }),
  on("additive", "badditive", 0, { fixed: true }),
  v("r", "r", 1, 0, 1),
  v("g", "g", 1, 0, 1),
  v("b", "b", 1, 0, 1),
  v("a", "a", 1, 0, 1),
] as const;

export const SHAPE_VALUES = [
  on("enabled", "enabled", 0, { fixed: true }),
  v("sides", "sides", 4, 3, 100, { whole: true }),
  on("additive", "additive", 0),
  on("thick", "thickoutline", 0, { json: "thickoutline" }),
  on("textured", "textured", 0),
  v("num_inst", "num_inst", 1, 1, 1024, { whole: true }),
  v("x", "x", 0.5),
  v("y", "y", 0.5),
  v("rad", "rad", 0.1),
  v("ang", "ang", 0),
  v("tex_ang", "tex_ang", 0),
  v("tex_zoom", "tex_zoom", 1),
  v("r", "r", 1),
  v("g", "g", 0),
  v("b", "b", 0),
  v("a", "a", 1),
  v("r2", "r2", 0),
  v("g2", "g2", 1),
  v("b2", "b2", 0),
  v("a2", "a2", 0),
  v("border_r", "border_r", 1),
  v("border_g", "border_g", 1),
  v("border_b", "border_b", 1),
  v("border_a", "border_a", 0.1),
] as const;

export type Values = Record<string, number>;

/** Whatever a file says → a number in its range. */
export function cleanValueOf(spec: ValueSpec, raw: number | undefined): number {
  if (raw === undefined || !Number.isFinite(raw)) return spec.default;
  const x = spec.whole ? Math.trunc(raw) : raw;
  return Math.max(spec.min ?? -Infinity, Math.min(spec.max ?? Infinity, x));
}

/** `read` gives the number of a key, or undefined. */
export function valuesFrom(specs: readonly ValueSpec[], read: (spec: ValueSpec) => number | undefined): Values {
  const out: Values = {};
  for (const spec of specs) out[spec.name] = cleanValueOf(spec, read(spec));
  return out;
}

export type { ValueSpec };
