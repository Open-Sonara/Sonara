import type { TransitionModule } from "../render/types";
import { scratch } from "./flat";

/** Out of focus, and sharp again as the other picture. */
export const { fragment, draw2d }: TransitionModule = {
  fragment: `
vec4 transition(vec2 uv, float t) {
  float r = sin(t * PI) * 0.03;
  float k = smoothstep(0.3, 0.7, t);
  if (r < 0.0004) return mix(from(uv), to(uv), k);
  vec2 shape = vec2(uResolution.y / uResolution.x, 1.0) * r;
  // A disc of points that turns a little from pixel to pixel: no rings, only a fine grain.
  float turn = grain() * 2.4;
  vec4 a = vec4(0.0), b = vec4(0.0);
  for (int i = 0; i < 24; i++) {
    float f = (float(i) + 0.5) / 24.0;
    float angle = float(i) * 2.39996 + turn;
    vec2 o = vec2(cos(angle), sin(angle)) * sqrt(f) * shape;
    a += from(uv + o);
    b += to(uv + o);
  }
  return mix(a, b, k) / 24.0;
}
`,
  draw2d(ctx, from, to, t, { width, height }) {
    const k = t < 0.3 ? 0 : t > 0.7 ? 1 : ((t - 0.3) / 0.4) ** 2 * (3 - (2 * (t - 0.3)) / 0.4);
    // Smaller in steps of two, then large again: as soft as the GPU's disc, and nothing flickers.
    const steps = Math.round(Math.sin(t * Math.PI) * 5);
    let source: HTMLCanvasElement | null = null;
    for (const [picture, alpha] of [
      [from, 1 - k],
      [to, k],
    ] as const) {
      if (alpha <= 0) continue;
      source = picture;
      let [w, h] = [width, height];
      for (let i = 0; i < steps; i += 1) {
        [w, h] = [Math.max(2, Math.round(w / 2)), Math.max(2, Math.round(h / 2))];
        const next = scratch(i, w, h);
        if (!next) break;
        next.drawImage(source, 0, 0, w, h);
        source = next.canvas;
      }
      ctx.globalAlpha = alpha;
      ctx.globalCompositeOperation = picture === to && k < 1 ? "lighter" : "source-over";
      ctx.drawImage(source, 0, 0, width, height);
    }
    ctx.globalAlpha = 1;
    ctx.globalCompositeOperation = "source-over";
  },
};
