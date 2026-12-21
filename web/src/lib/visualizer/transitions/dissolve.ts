import type { TransitionModule } from "../render/types";
import { Mask, noiseField, through } from "./flat";

const W = 96;
const H = 54;
const EDGE = 0.18;
let field: { seed: number; values: Float32Array } | null = null;
const mask = new Mask(W, H);

/** The new picture comes through in soft patches, as when fog clears. */
export const { fragment, draw2d }: TransitionModule = {
  fragment: `
vec4 transition(vec2 uv, float t) {
  float n = fbm(centered(uv) * 1.6 + uSeed * 37.0);
  // fbm gathers around the middle: spread out, or most of it would change at once.
  n = clamp((n - 0.5) * 2.2 + 0.5, 0.0, 1.0);
  float m = smoothstep(n - ${EDGE}, n + ${EDGE}, t * (1.0 + 2.0 * ${EDGE}) - ${EDGE});
  return mix(from(uv), to(uv), m);
}
`,
  draw2d(ctx, from, to, t, size, scene) {
    const seed = Math.floor(scene.seed * 1000);
    if (field?.seed !== seed) field = { seed, values: noiseField(W, H, seed) };
    const { values } = field;
    const at = t * (1 + 2 * EDGE) - EDGE;
    const made = mask.draw((i) => {
      const x = (at - values[i] + EDGE) / (2 * EDGE);
      return x <= 0 ? 0 : x >= 1 ? 1 : x * x * (3 - 2 * x);
    });
    if (made) through(ctx, from, to, made, size);
  },
};
