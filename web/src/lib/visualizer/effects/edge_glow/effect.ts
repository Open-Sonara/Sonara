import { passEffect } from "../../render/effect-pass";
import type { PARAMS } from "./spec";

export const { create } = passEffect<typeof PARAMS>({
  active: (params) => params.num("amount") > 0.001 || params.num("keep") < 1,
  fragment: `
/** How much changes around a point, and the brighter color there. */
vec4 outline(vec2 uv, float r) {
  vec2 s = r / uResolution;
  vec4 a = source(uv + s * vec2(-1, 1)), b = source(uv + s * vec2(0, 1)), c = source(uv + s * vec2(1, 1));
  vec4 d = source(uv + s * vec2(-1, 0)), e = source(uv + s * vec2(1, 0));
  vec4 f = source(uv + s * vec2(-1, -1)), g = source(uv + s * vec2(0, -1)), h = source(uv + s * vec2(1, -1));
  vec4 x = c + 2.0 * e + h - a - 2.0 * d - f, y = a + 2.0 * b + c - f - 2.0 * g - h;
  vec4 m = sqrt(x * x + y * y) / 4.0;
  vec3 light = max(max(max(a.rgb, c.rgb), max(f.rgb, h.rgb)), max(max(b.rgb, g.rgb), max(d.rgb, e.rgb)));
  return vec4(light, max(max(m.r, m.g), max(m.b, m.a * 0.5)));
}
vec4 draw(vec2 uv) {
  vec4 s = source(uv);
  float r = u_width * max(0.75, uPixelRatio) * 0.5;
  vec4 core = outline(uv, r), halo = outline(uv, r * 3.5);
  float line = smoothstep(0.03, 0.4, core.a) + 0.35 * smoothstep(0.05, 0.7, halo.a);
  vec3 light = max(core.rgb, halo.rgb);
  float most = max(light.r, max(light.g, light.b));
  // The color at its strongest: outlines of dark things glow too.
  vec3 own = mix(light, light / max(most, 1e-3), 0.65 * smoothstep(0.0, 0.1, most));
  vec3 neon = palette(uv.x * 0.35 + uv.y * 0.35) * (0.4 + 0.6 * most);
  vec3 c = s.rgb * u_keep + mix(own, neon, u_palette) * line * u_amount;
  return vec4(c, max(s.a, clamp(max(c.r, max(c.g, c.b)), 0.0, 1.0)));
}`,
});
