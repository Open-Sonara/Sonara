import type { TransitionModule } from "../render/types";

const BANDS = 8;
/** How much later the last band starts than the first. */
const LAG = 0.3;

/** Like blinds turning: bands open from their middle, from the top down. */
export const { fragment, draw2d }: TransitionModule = {
  fragment: `
vec4 transition(vec2 uv, float t) {
  float y = (1.0 - uv.y) * ${BANDS}.0;
  float band = floor(y);
  float k = clamp(t * (1.0 + ${LAG}) - band / ${BANDS - 1}.0 * ${LAG}, 0.0, 1.0);
  float d = abs(fract(y) - 0.5) * 2.0;
  float w = max(0.02, 4.0 * ${BANDS}.0 / uResolution.y);
  return mix(from(uv), to(uv), smoothstep(d - w, d, k * (1.0 + w)));
}
`,
  draw2d(ctx, from, to, t, { width, height }) {
    ctx.drawImage(from, 0, 0, width, height);
    const band = height / BANDS;
    ctx.save();
    ctx.beginPath();
    for (let i = 0; i < BANDS; i += 1) {
      const k = Math.max(0, Math.min(1, t * (1 + LAG) - (i / (BANDS - 1)) * LAG));
      if (k > 0) ctx.rect(0, i * band + (band / 2) * (1 - k), width, band * k);
    }
    ctx.clip();
    ctx.drawImage(to, 0, 0, width, height);
    ctx.restore();
  },
};
