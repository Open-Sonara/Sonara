/**
 * Northern lights. The sky is looked at from the ground: every pixel's line of sight is followed through a stack of
 * height slices, and the light of thin, winding sheets (the zero lines of a slow, bent noise) adds up. The same sheet
 * in every slice makes an upright curtain. That pass is soft, so it's drawn small; stars, hills and water come after it
 * at full size.
 */
import { shaderLayer } from "../../render/gl/shader-layer";
import type { PARAMS } from "./spec";

const COMMON = `
/** How bright the curtains are above a place on the ground, 0–1. */
float sheets(vec2 p, float t) {
  vec2 bend = vec2(noise(p * 0.55 + vec2(0.0, t * 0.35)), noise(p * 0.55 + vec2(9.7, -t * 0.3))) - 0.5;
  vec2 q = p + bend * mix(0.6, 3.4, u_folds);
  float n = noise(q * vec2(0.42, 0.72) + vec2(t * 0.11, t * 0.05)) - 0.5;
  // A second, fainter set that drifts the other way.
  float m = noise(q * vec2(0.3, 0.55) + vec2(31.0 - t * 0.07, 4.0)) - 0.5;
  float wide = mix(38.0, 15.0, u_density);
  float a = exp(-abs(n) * wide) + 0.35 * exp(-abs(n) * wide * 0.22);
  float b = exp(-abs(m) * wide * 1.4) * 0.6;
  // Where along the sheet it's lit: long, soft patches.
  float lit = smoothstep(0.62 - 0.42 * u_density, 0.9, noise(p * 0.36 + vec2(-t * 0.16, 17.0)) + 0.28);
  float lit2 = smoothstep(0.55, 0.95, noise(p * 0.28 + vec2(t * 0.12, 51.0)) + 0.2 * u_density);
  float fine = noise(q * 5.0 + vec2(t * 0.8, 0.0)) * 0.6 + noise(q * 13.0 - vec2(t * 1.3, 0.0)) * 0.4;
  float streaks = mix(1.0, smoothstep(0.15, 0.85, fine) * 1.7, u_rays * 0.85);
  return (a * lit + b * lit2) * streaks;
}
`;

/** The whole buffer is sky: v 0 is the horizon, 1 the top edge. */
const CURTAINS = `
vec4 draw(vec2 uv) {
  float aspect = uResolution.x / uResolution.y;
  // Looking up more steeply than it seems: curtains near the top open like a fan.
  vec3 ray = normalize(vec3((uv.x * 2.0 - 1.0) * aspect * 0.62, 0.055 + uv.y * 0.72, 1.0));
  float steps = floor(mix(14.0, 46.0, clamp(uDetail, 0.0, 1.5) / 1.5));
  float jitter = texelFetch(uNoise, ivec2(gl_FragCoord.xy) & 63, 0).r;
  float tall = mix(0.35, 2.1, u_height);
  float t = uPhase * 0.35;
  vec3 light = vec3(0.0);
  for (float i = 0.0; i < steps; i += 1.0) {
    float h = (i + jitter) / steps;
    vec2 p = ray.xz / ray.y * (1.0 + h * tall);
    float far = exp(-dot(p, p) * 0.0035);
    if (far < 0.01) continue;
    // A sharp lower edge, a long fade upwards.
    float up = smoothstep(0.0, 0.07, h) * pow(1.0 - h, 1.8);
    light += pick(u_colors, pow(h, 0.65)).rgb * (sheets(p, t) * up * far);
  }
  light *= 5.2 / steps * (0.55 + 0.8 * u_height);
  return vec4(light, 1.0);
}
`;

const FRAGMENT = `
vec3 sky(vec2 q) { return texture(uCurtains, vec2(q.x, clamp(q.y, 0.004, 1.0))).rgb; }

float star(vec2 p, float size) {
  vec2 cell = floor(p);
  vec2 r = hash2(cell);
  if (r.x > 0.16) return 0.0;
  vec2 at = 0.2 + 0.6 * hash2(cell + 7.0);
  float bright = pow(hash(cell + 3.0), 6.0) + 0.12;
  float twinkle = 0.75 + 0.25 * sin(uPhase * (1.0 + 2.0 * r.y) + r.y * 40.0);
  return bright * twinkle * smoothstep(size, 0.0, length(fract(p) - at));
}

vec4 draw(vec2 uv) {
  float aspect = uResolution.x / uResolution.y;
  float x = uv.x * aspect;
  float line = u_horizon;
  // Hills: two rows, the far one paler.
  float back = line + 0.012 + 0.055 * noise(vec2(x * 2.1 + 3.0, 1.0)) + 0.016 * noise(vec2(x * 9.0, 2.0));
  float front = line - 0.004 + 0.05 * pow(noise(vec2(x * 1.3 + 40.0, 5.0)), 2.0) + 0.006 * noise(vec2(x * 24.0, 6.0));

  bool below = uv.y < line;
  // What the pixel looks at: the sky, or its mirror image in moving water.
  float depth = (line - uv.y) / line;
  vec2 q = vec2(uv.x, (uv.y - line) / (1.0 - line));
  if (below) {
    float squeeze = 1.0 / (0.05 + depth);
    float ripple = (noise(vec2(x * 9.0, depth * 5.0 * squeeze + uPhase * 0.7)) - 0.5) + 0.5 * (noise(vec2(x * 24.0, depth * 16.0 * squeeze - uPhase * 1.1)) - 0.5);
    q = vec2(uv.x + ripple * 0.022 * (0.3 + depth), depth * line / (1.0 - line) * 1.15 + ripple * 0.05 * depth);
  }
  vec3 light = sky(q) * u_brightness * 1.7;

  vec3 low = mix(uBackground.rgb, ramp(0.0), 0.16);
  vec3 base = mix(low, uBackground.rgb, smoothstep(0.0, 0.55, q.y));
  // Light that hangs in the air above the horizon.
  vec3 haze = (sky(vec2(q.x, 0.12)) + sky(vec2(clamp(q.x - 0.12, 0.0, 1.0), 0.2)) + sky(vec2(clamp(q.x + 0.12, 0.0, 1.0), 0.2))) / 3.0;
  base += haze * u_brightness * 0.35 * exp(-q.y * 5.0);

  float px = 1.0 / uResolution.y;
  if (!below) {
    float seen = u_stars * clamp(1.0 - dot(light, vec3(0.5)), 0.0, 1.0) * smoothstep(0.02, 0.3, q.y);
    vec2 at = vec2(x, uv.y);
    base += (star(at * 34.0, 0.05 + 40.0 * px) + star(at * 61.0 + 9.0, 0.05 + 60.0 * px) * 0.7) * seen;
  }
  // Strong light turns paler instead of clipping.
  vec3 c = base + (1.0 - exp(-light * 1.25)) * (1.0 - base * 0.5);

  vec3 dark = uBackground.rgb * 0.55 + haze * u_brightness * 0.05;
  float far = smoothstep(px, -px, uv.y - back);
  if (!below) {
    c = mix(c, mix(dark, low, 0.45) + haze * u_brightness * 0.12, far);
    c = mix(c, dark * 0.5, smoothstep(px, -px, uv.y - front));
  } else {
    if (u_water > 0.5) {
      // The hills' mirror image, then the water itself: darker towards the viewer.
      float hill = (back - line) * 0.9;
      c = mix(c, mix(dark, low, 0.3), smoothstep(hill + 0.01, hill - 0.01, depth * line + (q.x - uv.x) * 0.6));
      c = c * mix(0.62, 0.3, depth) + uBackground.rgb * 0.12;
    } else c = dark * mix(0.5, 0.2, depth) + haze * u_brightness * 0.1 * exp(-depth * 3.0);
  }
  return vec4(c + grain() / 200.0, 1.0);
}
`;

export const { create } = shaderLayer<typeof PARAMS>({
  common: COMMON,
  passes: [{ name: "uCurtains", fragment: CURTAINS, scale: (quality) => (quality.shaderSteps >= 1 ? 0.5 : quality.shaderSteps >= 0.6 ? 0.4 : 0.28) }],
  fragment: FRAGMENT,
});
