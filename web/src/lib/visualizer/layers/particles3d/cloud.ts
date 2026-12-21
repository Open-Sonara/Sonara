/**
 * Where particle number `id` is at time `t`, worked out from nothing but those two (no state): the same in GLSL for
 * WebGL and in JavaScript for Canvas 2D. `t` is the layer's own clock (time × movement), so changing the movement
 * never makes anything jump.
 *   field: a box of specks around the camera that wraps as it moves, so a flying camera never runs out.
 *   sphere: a shell with some depth, turning, breathing with the bass.
 *   disc: three spiral arms, turning as one (differences in speed would wind them up into a plain disc).
 *   fountain: thrown up from below the middle, falling back, each on its own clock.
 */
import { hash2 } from "../../render/gl3d/math";

export const SHAPES = ["field", "sphere", "disc", "fountain"] as const;
/** The field's box at spread 1, world units. */
export const FIELD = [36, 18, 36] as const;
const REACH = 2.6;
const TAU = Math.PI * 2;

/** GLSL: needs `hash(vec2)` (the engine's) and `TAU`. Returns the position; `fade` 0–1. `toneAt` is colorOf. */
export const CLOUD_GLSL = `
float toneAt(float id, float shape) {
  float order = shape < 0.5 ? hash(vec2(id, 6.0)) : shape < 1.5 ? hash(vec2(id, 1.0)) : shape < 2.5 ? pow(hash(vec2(id, 2.0)), 1.25) : hash(vec2(id, 4.0));
  return clamp(order * 0.75 + hash(vec2(id, 6.0)) * 0.25, 0.0, 1.0);
}
vec3 cloudAt(float id, float t, float shape, float spread, float breathe, vec3 eye, out float fade) {
  float r1 = hash(vec2(id, 1.0)), r2 = hash(vec2(id, 2.0)), r3 = hash(vec2(id, 3.0)), r4 = hash(vec2(id, 4.0));
  fade = 1.0;
  if (shape < 0.5) {
    vec3 cell = vec3(${FIELD[0].toFixed(1)}, ${FIELD[1].toFixed(1)}, ${FIELD[2].toFixed(1)}) * spread;
    vec3 base = vec3(r1, r2, r3) * cell + vec3(sin(t * 0.11 + r4 * TAU), cos(t * 0.13 + r1 * TAU) * 0.5, sin(t * 0.07 + r2 * TAU)) * 1.5;
    vec3 q = mod(base - eye, cell) - cell * 0.5;
    vec3 edge = abs(q) / cell;
    fade = 1.0 - smoothstep(0.32, 0.5, max(edge.x, max(edge.y, edge.z)));
    return eye + q;
  }
  float reach = ${REACH.toFixed(2)} * spread;
  if (shape < 1.5) {
    float y = r1 * 2.0 - 1.0;
    float a = r2 * TAU + t * 0.15 * (0.5 + r3);
    float r = sqrt(max(0.0, 1.0 - y * y));
    return vec3(cos(a) * r, y, sin(a) * r) * reach * (1.0 - 0.18 * r3 * r3) * (1.0 + breathe * 0.2);
  }
  if (shape < 2.5) {
    float arm = floor(r1 * 3.0);
    float d = (pow(r2, 1.25) * 1.6 + 0.12 * r4) * reach;
    float off = r3 * 2.0 - 1.0;
    float a = arm * TAU / 3.0 + d * 0.6 + (off * off * off * 0.8 + off * 0.22) - t * 0.12;
    float thick = (r4 - 0.5) * 0.3 * (1.0 + 1.6 * exp(-d * 2.0)) * (1.0 + breathe * 0.5);
    return vec3(cos(a) * d, thick, sin(a) * d);
  }
  float life = 1.9 + r1 * 0.8;
  float age = mod(t + r2 * life, life);
  float a = r3 * TAU;
  float wide = 0.35 + r4 * 0.7;
  float up = 5.2 + r4 * 1.6;
  fade = smoothstep(0.0, 0.25, age) * (1.0 - smoothstep(life * 0.7, life, age));
  return vec3(cos(a) * wide * age, up * age - 3.0625 * age * age - ${REACH.toFixed(2)}, sin(a) * wide * age) * spread;
}
`;

const mod = (x: number, m: number) => x - m * Math.floor(x / m);
const smooth = (a: number, b: number, x: number) => {
  const k = Math.max(0, Math.min(1, (x - a) / (b - a)));
  return k * k * (3 - 2 * k);
};

/** The same in JavaScript: writes x, y, z and the fade into `out`. */
export function cloudAt(out: Float32Array, id: number, t: number, shape: number, spread: number, breathe: number, eye: ArrayLike<number>): void {
  const r1 = hash2(id, 1), r2 = hash2(id, 2), r3 = hash2(id, 3), r4 = hash2(id, 4);
  if (shape < 0.5) {
    let edge = 0;
    for (let k = 0; k < 3; k += 1) {
      const cell = FIELD[k] * spread;
      const r = k === 0 ? r1 : k === 1 ? r2 : r3;
      const wobble = k === 0 ? Math.sin(t * 0.11 + r4 * TAU) : k === 1 ? Math.cos(t * 0.13 + r1 * TAU) * 0.5 : Math.sin(t * 0.07 + r2 * TAU);
      const q = mod(r * cell + wobble * 1.5 - eye[k], cell) - cell * 0.5;
      out[k] = eye[k] + q;
      edge = Math.max(edge, Math.abs(q) / cell);
    }
    out[3] = 1 - smooth(0.32, 0.5, edge);
    return;
  }
  const reach = REACH * spread;
  if (shape < 1.5) {
    const y = r1 * 2 - 1;
    const a = r2 * TAU + t * 0.15 * (0.5 + r3);
    const r = Math.sqrt(Math.max(0, 1 - y * y));
    const k = reach * (1 - 0.18 * r3 * r3) * (1 + breathe * 0.2);
    out[0] = Math.cos(a) * r * k;
    out[1] = y * k;
    out[2] = Math.sin(a) * r * k;
    out[3] = 1;
    return;
  }
  if (shape < 2.5) {
    const arm = Math.floor(r1 * 3);
    const d = (Math.pow(r2, 1.25) * 1.6 + 0.12 * r4) * reach;
    const off = r3 * 2 - 1;
    const a = (arm * TAU) / 3 + d * 0.6 + (off * off * off * 0.8 + off * 0.22) - t * 0.12;
    out[0] = Math.cos(a) * d;
    out[1] = (r4 - 0.5) * 0.3 * (1 + 1.6 * Math.exp(-d * 2)) * (1 + breathe * 0.5);
    out[2] = Math.sin(a) * d;
    out[3] = 1;
    return;
  }
  const life = 1.9 + r1 * 0.8;
  const age = mod(t + r2 * life, life);
  const a = r3 * TAU;
  const spreadOut = 0.35 + r4 * 0.7;
  const up = 5.2 + r4 * 1.6;
  out[0] = Math.cos(a) * spreadOut * age * spread;
  out[1] = (up * age - 3.0625 * age * age - REACH) * spread;
  out[2] = Math.sin(a) * spreadOut * age * spread;
  out[3] = smooth(0, 0.25, age) * (1 - smooth(life * 0.7, life, age));
}

/** Which band of the spectrum particle `id` listens to. */
export function bandOf(id: number): number {
  return hash2(id, 5);
}

/**
 * Where along the colors it is: from the middle outward in a spiral, from top to bottom in a ball, by speed in a
 * fountain, at random in a field; always a little at random.
 */
export function colorOf(id: number, shape: number): number {
  const order = shape < 0.5 ? hash2(id, 6) : shape < 1.5 ? hash2(id, 1) : shape < 2.5 ? Math.pow(hash2(id, 2), 1.25) : hash2(id, 4);
  return Math.min(1, Math.max(0, order * 0.75 + hash2(id, 6) * 0.25));
}
