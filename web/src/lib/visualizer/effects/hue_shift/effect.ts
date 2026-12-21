import { passEffect } from "../../render/effect-pass";
import type { PARAMS } from "./spec";

/** In OKLab, where equal lightness looks equal: yellow doesn't turn into a dark blue. */
export const { create } = passEffect<typeof PARAMS>({
  active: (params) => params.num("shift") % 1 > 0.001 || params.num("speed") > 0,
  fragment: `
vec3 toLinear(vec3 c) { return mix(c / 12.92, pow((c + 0.055) / 1.055, vec3(2.4)), step(0.04045, c)); }
vec3 toSrgb(vec3 c) { return mix(c * 12.92, 1.055 * pow(max(c, 0.0), vec3(1.0 / 2.4)) - 0.055, step(0.0031308, c)); }
const mat3 LMS = mat3(0.4122214708, 0.2119034982, 0.0883024619, 0.5363325363, 0.6806995451, 0.2817188376, 0.0514459929, 0.1073969566, 0.6299787005);
const mat3 LAB = mat3(0.2104542553, 1.9779984951, 0.0259040371, 0.7936177850, -2.4285922050, 0.7827717662, -0.0040720468, 0.4505937099, -0.8086757660);
vec4 draw(vec2 uv) {
  vec4 s = source(uv);
  if (s.a <= 0.0) return s;
  vec3 c = max(s.rgb / s.a, 0.0);
  vec3 lab = LAB * pow(LMS * toLinear(c), vec3(1.0 / 3.0));
  lab.yz = turned((u_shift + uPhase / 60.0) * TAU) * lab.yz;
  vec3 lms = inverse(LAB) * lab;
  vec3 turnedColor = inverse(LMS) * (lms * lms * lms);
  // Some hues can't be as strong at this lightness on a screen: less strong then, not another lightness.
  float gray = lab.x * lab.x * lab.x;
  float least = min(turnedColor.r, min(turnedColor.g, turnedColor.b));
  if (least < 0.0) turnedColor = mix(vec3(gray), turnedColor, gray / max(gray - least, 1e-5));
  return vec4(toSrgb(max(turnedColor, 0.0)) * s.a, s.a);
}`,
});
