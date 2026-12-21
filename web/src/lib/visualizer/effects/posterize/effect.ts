import { passEffect } from "../../render/effect-pass";
import type { PARAMS } from "./spec";

/** Steps of brightness; hue and saturation stay, or the edges would show colors that aren't in the picture. */
export const { create } = passEffect<typeof PARAMS>({
  fragment: `
vec4 draw(vec2 uv) {
  vec4 s = source(uv);
  if (s.a <= 0.0) return s;
  vec3 c = max(s.rgb / s.a, 0.0);
  float l = clamp(luma(c), 0.0, 1.0);
  float x = sqrt(l) * (u_steps - 1.0);
  // Between two steps: dots that grow, as in print, on a grid turned by 45 degrees.
  float cell = 5.0 * max(1.0, uPixelRatio);
  vec2 q = turned(PI / 4.0) * gl_FragCoord.xy / cell * PI;
  float dots = 0.5 + 0.25 * (cos(q.x * 2.0) + cos(q.y * 2.0));
  float limit = mix(0.5, 0.04 + 0.92 * dots, u_dots);
  float f = fract(x), soft = clamp(fwidth(x) + u_dots * 3.0 / cell * 0.35, 0.002, 0.5);
  float n = floor(x) + smoothstep(limit - soft, limit + soft, f);
  float level = n / (u_steps - 1.0);
  vec3 kept = min(c / max(l, 1e-3), 6.0) * level * level;
  kept = mix(vec3(level * level), kept, min(1.0, l * 60.0));
  vec3 own = mix(uBackground.rgb * 0.6, ramp(level), smoothstep(0.0, 0.75, level)) * mix(0.9, 1.15, level);
  return vec4(min(mix(kept, own, u_palette), 1.0) * s.a, s.a);
}`,
});
