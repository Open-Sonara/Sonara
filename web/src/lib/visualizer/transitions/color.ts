import type { TransitionModule } from "../render/types";
import { accent } from "./flat";

/** Through the first color of the next preset, never brighter than a dark middle tone. */
export const { fragment, draw2d }: TransitionModule = {
  fragment: `
vec4 transition(vec2 uv, float t) {
  vec4 a = from(uv), b = to(uv);
  vec3 c = uPalette[0].rgb;
  c *= min(1.0, 0.3 / max(luma(c), 1e-3));
  float out_ = smoothstep(0.0, 0.5, t), in_ = smoothstep(0.5, 1.0, t);
  float alpha = mix(a.a, b.a, in_);
  return vec4(mix(mix(a.rgb, c * a.a, out_), b.rgb, in_), alpha);
}
`,
  draw2d(ctx, from, to, t, { width, height }, scene) {
    const half = t < 0.5;
    const k = half ? t * 2 : t * 2 - 1;
    ctx.drawImage(half ? from : to, 0, 0, width, height);
    ctx.globalCompositeOperation = "source-atop";
    ctx.globalAlpha = half ? k * k * (3 - 2 * k) : 1 - k * k * (3 - 2 * k);
    ctx.fillStyle = accent(scene, 0.3);
    ctx.fillRect(0, 0, width, height);
    ctx.globalAlpha = 1;
    ctx.globalCompositeOperation = "source-over";
  },
};
