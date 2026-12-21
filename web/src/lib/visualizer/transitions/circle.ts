import type { TransitionModule } from "../render/types";

/** A circle from the middle, with a soft edge. */
export const { fragment, draw2d }: TransitionModule = {
  fragment: `
vec4 transition(vec2 uv, float t) {
  vec2 p = centered(uv);
  float soft = 0.04;
  float r = t * (length(vec2(uResolution.x / uResolution.y, 1.0)) + soft);
  return mix(from(uv), to(uv), 1.0 - smoothstep(r - soft, r, length(p)));
}
`,
  draw2d(ctx, from, to, t, { width, height }) {
    ctx.drawImage(from, 0, 0, width, height);
    const r = (t * Math.hypot(width, height)) / 2;
    ctx.save();
    ctx.beginPath();
    ctx.arc(width / 2, height / 2, Math.max(0, r), 0, Math.PI * 2);
    ctx.clip();
    ctx.drawImage(to, 0, 0, width, height);
    ctx.restore();
  },
};
