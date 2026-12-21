import type { TransitionModule } from "../render/types";
import { Mask, scratch, through } from "./flat";

const W = 96;
const H = 54;
const SOFT = 0.12;
const mask = new Mask(W, H);
const light = new Float32Array(W * H);

/** The new picture comes first where the old one is brightest, last where it is dark. */
export const { fragment, draw2d }: TransitionModule = {
  fragment: `
vec4 transition(vec2 uv, float t) {
  vec4 a = from(uv);
  float l = 1.0 - clamp(luma(a.rgb), 0.0, 1.0);
  return mix(a, to(uv), smoothstep(l - ${SOFT}, l + ${SOFT}, t * (1.0 + 2.0 * ${SOFT}) - ${SOFT}));
}
`,
  draw2d(ctx, from, to, t, size) {
    const small = scratch(7, W, H);
    if (!small) return;
    small.drawImage(from, 0, 0, W, H);
    // Read back once a frame, and small: during a change only.
    const { data } = small.getImageData(0, 0, W, H);
    for (let i = 0; i < light.length; i += 1) light[i] = 1 - (0.2126 * data[i * 4] + 0.7152 * data[i * 4 + 1] + 0.0722 * data[i * 4 + 2]) / 255;
    const at = t * (1 + 2 * SOFT) - SOFT;
    const made = mask.draw((i) => {
      const x = (at - light[i] + SOFT) / (2 * SOFT);
      return x <= 0 ? 0 : x >= 1 ? 1 : x * x * (3 - 2 * x);
    });
    if (made) through(ctx, from, to, made, size);
  },
};
