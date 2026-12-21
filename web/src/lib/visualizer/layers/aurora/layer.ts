/**
 * Northern lights. The sky is looked at from the ground: every pixel's line of sight is followed through a stack of
 * height slices, and the light of thin, winding sheets (the zero lines of a slow, bent noise) adds up. The same sheet
 * in every slice makes an upright curtain. That pass is soft, so it's drawn small, with few slices whose places change
 * from frame to frame, and averaged over time. Stars, hills and water come after it at full size.
 */
import { shaderLayer } from "../../render/gl/shader-layer";
import type { LayerEnv, LayerModule } from "../../render/types";
import { Curtains2d } from "./canvas";
import type { PARAMS } from "./spec";

const COMMON = `
/** How bright the curtains are above a place on the ground: x near the sheets, y in the air around them. */
vec2 sheets(vec2 p, float t) {
  vec2 bend = vec2(noise(p * 0.5 + vec2(0.0, t * 0.35)), noise(p * 0.5 + vec2(9.7, -t * 0.3))) - 0.5;
  bend += 0.35 * (vec2(noise(p * 1.7 + vec2(4.0, -t * 0.6)), noise(p * 1.7 + vec2(t * 0.5, 2.3))) - 0.5);
  vec2 q = p + bend * mix(0.5, 3.2, u_folds);
  float n = noise(q * vec2(0.34, 0.66) + vec2(t * 0.11, t * 0.05)) - 0.5;
  // A second, fainter set that drifts the other way.
  float m = noise(q * vec2(0.27, 0.5) + vec2(31.0 - t * 0.07, 4.0)) - 0.5;
  float wide = mix(46.0, 20.0, u_density);
  // Where along the sheet it's lit: long, soft patches.
  float lit = smoothstep(0.66 - 0.42 * u_density, 0.92, noise(p * 0.33 + vec2(-t * 0.16, 17.0)) + 0.28);
  float lit2 = smoothstep(0.58, 0.98, noise(p * 0.26 + vec2(t * 0.12, 51.0)) + 0.24 * u_density);
  float fine = noise(q * 4.5 + vec2(t * 0.8, 0.0)) * 0.6 + noise(q * 11.0 - vec2(t * 1.3, 0.0)) * 0.4;
  float streaks = mix(1.0, smoothstep(0.2, 0.8, fine) * 1.8, u_rays * 0.9);
  float line = exp(-abs(n) * wide) * lit + 0.55 * exp(-abs(m) * wide * 1.3) * lit2;
  float air = exp(-abs(n) * wide * 0.2) * lit + 0.4 * exp(-abs(m) * wide * 0.25) * lit2;
  return vec2(line * streaks, air);
}
`;

/** The whole buffer is sky: v 0 is the horizon, 1 the top edge. */
const CURTAINS = `
vec4 draw(vec2 uv) {
  float aspect = uResolution.x / uResolution.y;
  // Looking up more steeply than it seems: curtains near the top open like a fan.
  vec3 ray = normalize(vec3((uv.x * 2.0 - 1.0) * aspect * 0.62, 0.05 + uv.y * 0.72, 1.0));
  float steps = floor(mix(12.0, 40.0, clamp(uDetail, 0.0, 1.5) / 1.5));
  float start = jitter();
  float tall = mix(0.4, 2.3, u_height);
  float t = uPhase * 0.35;
  vec3 light = vec3(0.0);
  for (float i = 0.0; i < steps; i += 1.0) {
    float h = (i + start) / steps;
    // More slices near the lower edge, where the light is.
    float weight = 0.4 + 1.2 * h;
    h = mix(h, h * h, 0.6);
    vec2 p = ray.xz / ray.y * (1.0 + h * tall);
    float far = exp(-dot(p, p) * 0.0045);
    if (far < 0.01) continue;
    // A sharp, bright lower edge, then a long fade upwards.
    float rim = smoothstep(0.0, 0.035, h);
    float glow = rim * (1.5 * exp(-h * 7.0) + 0.6 * pow(1.0 - h, 1.5));
    vec2 s = sheets(p, t);
    light += pick(u_colors, pow(h, 0.62)).rgb * ((s.x * glow + s.y * 0.05 * rim * exp(-h * 2.5)) * far * weight);
  }
  light *= 6.4 / steps * (0.6 + 0.7 * u_height);
  vec4 before = texture(uCurtains, uv);
  float keep = before.a < 0.5 ? 0.0 : exp(-max(uDelta, 0.008) * 5.5);
  return vec4(mix(light, before.rgb, keep), 1.0);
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
  return bright * twinkle * (1.0 - smoothstep(0.0, size, length(fract(p) - at)));
}

/** The tops of a forest: narrow triangles of different heights, never in a row, 0–1. */
float trees(float x) {
  float top = 0.0;
  for (float i = 0.0; i < 3.0; i += 1.0) {
    float at = x * (1.0 + 0.37 * i) + i * 0.41;
    vec2 r = hash2(vec2(floor(at), i * 17.0));
    float wide = 0.28 + 0.2 * r.y;
    top = max(top, (1.0 - abs(fract(at) - mix(wide, 1.0 - wide, r.y)) / wide) * mix(0.15, 1.0, r.x * r.x));
  }
  return top;
}

vec4 draw(vec2 uv) {
  float aspect = uResolution.x / uResolution.y;
  float x = uv.x * aspect;
  float line = u_horizon;
  // Mountains far away, a wooded shore in front of them.
  float ridge = abs(noise(vec2(x * 1.9 + 7.0, 1.0)) - 0.5) * 2.0;
  float back = line + 0.018 + 0.085 * (1.0 - ridge) * noise(vec2(x * 0.9, 9.0)) + 0.014 * noise(vec2(x * 11.0, 2.0)) + 0.004 * noise(vec2(x * 47.0, 3.0));
  float shore = 0.045 * pow(noise(vec2(x * 1.3 + 40.0, 5.0)), 2.0);
  float front = line + 0.002 + shore + (0.006 + 0.02 * noise(vec2(x * 5.0, 8.0))) * trees(x * 80.0) * smoothstep(0.0, 0.012, shore);

  bool below = uv.y < line;
  // What the pixel looks at: the sky, or its mirror image in moving water.
  float depth = (line - uv.y) / line;
  vec2 q = vec2(uv.x, (uv.y - line) / (1.0 - line));
  float ripple = 0.0;
  if (below) {
    float squeeze = 1.0 / (0.05 + depth);
    ripple = (noise(vec2(x * 9.0, depth * 5.0 * squeeze + uPhase * 0.7)) - 0.5) + 0.5 * (noise(vec2(x * 24.0, depth * 16.0 * squeeze - uPhase * 1.1)) - 0.5);
    q = vec2(uv.x + ripple * 0.022 * (0.3 + depth), depth * line / (1.0 - line) * 1.15 + ripple * 0.05 * depth);
  }
  vec3 light = sky(q);
  light = max(mix(vec3(luma(light)), light, 1.18), 0.0) * u_brightness * 2.5;

  // The colors of the lights, everywhere at once: what the landscape is lit by.
  vec3 glow = (sky(vec2(0.2, 0.3)) + sky(vec2(0.5, 0.2)) + sky(vec2(0.8, 0.3)) + sky(vec2(0.35, 0.6)) + sky(vec2(0.65, 0.6))) * 0.2 * u_brightness;
  vec3 base = uBackground.rgb * mix(1.35, 0.75, smoothstep(0.0, 0.9, q.y));
  // Light that hangs in the air above the horizon.
  vec3 haze = (sky(vec2(q.x, 0.1)) + sky(vec2(clamp(q.x - 0.1, 0.0, 1.0), 0.16)) + sky(vec2(clamp(q.x + 0.1, 0.0, 1.0), 0.16))) / 3.0 * u_brightness;
  base += (haze * 0.3 + glow * 0.25) * exp(-q.y * 5.0);

  float px = 1.0 / uResolution.y;
  if (!below) {
    float seen = u_stars * clamp(1.0 - dot(light, vec3(0.6)), 0.0, 1.0) * smoothstep(0.02, 0.3, q.y);
    vec2 at = vec2(x, uv.y);
    base += (star(at * 34.0, 0.05 + 40.0 * px) + star(at * 61.0 + 9.0, 0.05 + 60.0 * px) * 0.7) * seen;
  }
  // Strong light turns paler instead of clipping.
  vec3 c = base + (1.0 - exp(-light * 1.3)) * (1.0 - base * 0.5);

  vec3 dark = uBackground.rgb * 0.35 + glow * 0.025;
  vec3 distant = uBackground.rgb * 0.95 + haze * 0.1 + glow * 0.05;
  float mountains = 1.0 - smoothstep(-px, px, uv.y - back);
  if (!below) {
    // A little lighter towards their foot, where the mist is.
    c = mix(c, distant * mix(1.5, 0.8, clamp((uv.y - line) / 0.08, 0.0, 1.0)), mountains);
    c = mix(c, dark * 0.5, 1.0 - smoothstep(-px, px, uv.y - front));
  } else if (u_water > 0.5) {
    // The hills' mirror image, then the water itself: darker towards the viewer, and a bright line at the shore.
    float mirrored = depth * line * 1.15 + ripple * 0.03 * (0.15 + depth);
    float hill = back - line, wood = front - line;
    c = mix(c, distant * 0.75, 1.0 - smoothstep(hill - 0.004, hill + 0.008, mirrored));
    c = mix(c, dark * 0.5, 1.0 - smoothstep(wood - 0.003, wood + 0.005, mirrored));
    c = c * mix(0.72, 0.34, sqrt(depth)) + uBackground.rgb * 0.14;
    c += haze * 0.22 * exp(-depth * line * 260.0) * (0.6 + ripple);
  } else c = dark * mix(0.9, 0.35, depth) + haze * 0.1 * exp(-depth * 3.0);
  return vec4(c + grain() / 200.0, 1.0);
}
`;

const gl = shaderLayer<typeof PARAMS>({
  common: COMMON,
  passes: [{ name: "uCurtains", fragment: CURTAINS, feedback: true, scale: (quality) => (quality.shaderSteps >= 1 ? 0.5 : quality.shaderSteps >= 0.6 ? 0.4 : 0.28) }],
  fragment: FRAGMENT,
});

export const create: LayerModule["create"] = (env) => (env.gl ? gl.create(env) : new Curtains2d(env as unknown as LayerEnv<typeof PARAMS>));
