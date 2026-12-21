/**
 * What a MilkDrop shader finds without declaring it: the numbers of this frame, the pictures and noise it can read. All
 * numbers travel in one array of vectors (`uMilk`), so a step costs one call however many a shader uses.
 */
import { FLOAT, type NumType, type Type } from "./syntax";

const vec = (n: number): NumType => ({ ...FLOAT, n });

/** The vectors of `uMilk`: each entry has the names of its four numbers, or one name for all four. */
export const LAYOUT = [
  ["time", "fps", "frame", "progress"],
  ["bass", "mid", "treb", "vol"],
  ["bass_att", "mid_att", "treb_att", "vol_att"],
  "aspect",
  "texsize",
  "rand_frame",
  "rand_preset",
  "roam_cos",
  "slow_roam_cos",
  "roam_sin",
  "slow_roam_sin",
  ["blur1_min", "blur1_max", "blur2_min", "blur2_max"],
  ["blur3_min", "blur3_max", "decay", "gammaAdj"],
  ["echo_zoom", "echo_alpha", "echo_orientation", "fShader"],
  ["mip_x", "mip_y", "mip_avg", "seconds"],
  "_qa",
  "_qb",
  "_qc",
  "_qd",
  "_qe",
  "_qf",
  "_qg",
  "_qh",
] as const;
export const Q_ROW = LAYOUT.indexOf("_qa");
/** Four corner colors of `hue_shader` and the 24 matrices `rot_…`, in arrays of their own. */
export const ROTATIONS = ["s", "d", "f", "vf", "uf", "rand"].flatMap((kind) => [1, 2, 3, 4].map((i) => `rot_${kind}${i}`));

/** Name in a shader → GLSL and its type. */
export const INPUTS = new Map<string, { code: string; type: Type }>();
LAYOUT.forEach((row, i) => {
  if (typeof row === "string") INPUTS.set(row, { code: `uMilk[${i}]`, type: vec(4) });
  else row.forEach((name, k) => INPUTS.set(name, { code: `uMilk[${i}].${"xyzw"[k]}`, type: FLOAT }));
});
for (let i = 0; i < 32; i += 1) INPUTS.set(`q${i + 1}`, { code: `uMilk[${Q_ROW + (i >> 2)}].${"xyzw"[i & 3]}`, type: FLOAT });
ROTATIONS.forEach((name, i) => INPUTS.set(name, { code: `mat4x3(uRot[${i * 4}], uRot[${i * 4 + 1}], uRot[${i * 4 + 2}], uRot[${i * 4 + 3}])`, type: { ...FLOAT, n: 3, rows: 4 } }));
for (const [i, min, max] of [[1, "blur1_min", "blur1_max"], [2, "blur2_min", "blur2_max"], [3, "blur3_min", "blur3_max"]] as const) {
  // The converted packs' names for the same.
  INPUTS.set(`scale${i}`, { code: `(${INPUTS.get(max)!.code} - ${INPUTS.get(min)!.code})`, type: FLOAT });
  INPUTS.set(`bias${i}`, INPUTS.get(min)!);
}
for (const [name, value] of Object.entries({ M_PI: Math.PI, M_PI_2: Math.PI * 2, M_INV_PI: 1 / Math.PI, M_INV_PI_2: 0.5 / Math.PI })) INPUTS.set(name, { code: String(value), type: FLOAT });

/** Variables of the shader itself: it may write them. */
export const OWN: Record<string, NumType> = { ret: vec(3), uv: vec(2), uv_orig: vec(2), rad: FLOAT, ang: FLOAT, hue_shader: vec(3) };

export interface TextureUse {
  /** Its sampler in the GLSL. */
  uniform: string;
  /** "main", "blur1" … "blur3", "noise_lq" …, or the name of a file. */
  texture: string;
  linear: boolean;
  repeat: boolean;
  dim: 2 | 3;
}
const VOLUMES = new Set(["noisevol_lq", "noisevol_hq"]);
const BUILT_IN = new Set(["main", "blur1", "blur2", "blur3", "noise_lq", "noise_lq_lite", "noise_mq", "noise_hq", ...VOLUMES]);
export const isFile = (texture: string): boolean => !BUILT_IN.has(texture);

/** `sampler_pc_main` → the main picture, unfiltered, ending at its edges. */
export function textureOf(name: string): Omit<TextureUse, "uniform"> {
  const bare = name.replace(/^sampler_?/i, "");
  const found = /^(?:([fp])([wc])|([wc])([fp]))_(.+)$/i.exec(bare);
  const texture = (found ? found[5] : bare).toLowerCase();
  const filter = (found?.[1] ?? found?.[4] ?? "f").toLowerCase();
  const edge = (found?.[2] ?? found?.[3] ?? "w").toLowerCase();
  return { texture, linear: filter === "f", repeat: edge === "w", dim: VOLUMES.has(texture) ? 3 : 2 };
}
