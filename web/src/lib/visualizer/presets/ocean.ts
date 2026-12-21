import { codeLayer } from "./code";
import { definePreset, move } from "./define";

/**
 * The sea from close above the water: a plane in perspective with a sum of waves on it, the sky mirrored in it and a
 * path of glitter under a low light. Everything is worked out per pixel, no marching: cheap enough for any device.
 */
const CODE = `// Ocean: the swell follows the bass, glitter on the water follows the high notes.
uniform float horizon; // "Horizon" 0.45..0.75 = 0.58
uniform float swell;   // "Swell" 0..1 = 0.25
uniform float wind;    // "Wind" 0..1 = 0.45
uniform float glitter; // "Glitter" 0..1 = 0.2
uniform float light;   // "Light" 0..1 = 0.6
uniform float clouds;  // "Clouds" 0..1 = 0.5

// Waves: direction and length; long ones come with the swell, short ones with the wind.
const vec3 WAVES[8] = vec3[8](vec3(1.0, 0.15, 9.0), vec3(0.8, -0.6, 5.3), vec3(-0.4, 1.0, 3.1), vec3(0.95, 0.3, 1.9), vec3(-0.7, 0.7, 1.15), vec3(0.2, -1.0, 0.71), vec3(0.6, 0.8, 0.43), vec3(-0.9, 0.35, 0.27));

/** The sky at a height above the horizon (0–1), seen in a direction x; the light at sun. */
vec3 sky(float up, float x, vec2 sun) {
  up = clamp(up, 0.0, 1.0);
  // Warm toward the light, cooler away from it.
  vec3 low = mix(mix(uBackground.rgb, ramp(0.66), 0.45) * 0.9, mix(ramp(0.0), ramp(0.33), 0.35) * 0.9, exp(-abs(x - sun.x) * 1.1));
  vec3 c = mix(low, uBackground.rgb, pow(smoothstep(0.0, 0.9, up), 0.6));
  float d = length(vec2((x - sun.x) * 0.8, up - sun.y));
  c += ramp(0.0) * (0.55 * exp(-d * 10.0) + 0.25 * exp(-d * 3.0) * (1.0 - up) * (1.0 - up)) * light;
  return c;
}

vec4 draw(vec2 uv) {
  float aspect = uResolution.x / uResolution.y;
  float x = (uv.x - 0.5) * aspect;
  float above = 1.0 - horizon;
  vec2 sun = vec2(0.18 * aspect, 0.12 + 0.3 * light);
  float y = uv.y - horizon;
  float t = uPhase;
  if (y > 0.0) {
    float up = y / above;
    vec3 c = sky(up, x, sun);
    // Clouds: long streaks that drift, darker against the light.
    vec2 q = vec2(x * 1.2 + t * 0.01, y * 5.0 / (0.12 + y));
    float cloud = smoothstep(0.5, 0.85, fbm(q * vec2(1.1, 0.6))) * clouds * smoothstep(0.0, 0.06, y);
    c = mix(c, mix(uBackground.rgb, ramp(0.66), 0.25) * 0.8 + ramp(0.0) * 0.15 * light, cloud * 0.8);
    float disc = 1.0 - smoothstep(0.028, 0.034, length(vec2(x - sun.x, up - sun.y) * vec2(1.0, above)));
    c = mix(c, ramp(0.0) * 0.6 + 0.5, disc * (0.3 + 0.7 * light) * (1.0 - cloud * 0.8));
    return vec4(c + grain() / 255.0, 1.0);
  }
  // The water: a point on the plane, its waves and their slope. Waves shorter than a few pixels fade, or they'd flicker.
  // Seen from about a meter and a half above the water.
  float depth = 0.6 / max(-y, 0.004);
  vec2 at = vec2(x * depth, depth);
  vec2 slope = vec2(0.0);
  for (int i = 0; i < 8; i++) {
    vec2 dir = normalize(WAVES[i].xy);
    float len = WAVES[i].z;
    float k = TAU / len;
    // Deep water: long waves are faster (as the root of their length).
    float phase = dot(dir, at) * k - t * sqrt(9.8 * k) * 0.3;
    float size = i < 3 ? 0.35 + 1.3 * swell : (0.4 + 1.6 * wind) * 1.6;
    float seen = smoothstep(2.0, 8.0, len / depth * uResolution.y * 0.6);
    slope += dir * len * 0.016 * size * k * cos(phase) * seen;
  }
  float near = 1.0 - smoothstep(4.0, 20.0, depth);
  vec2 fine = vec2(noise(at * 5.0 + t * 0.5), noise(at * 5.0 - t * 0.47 + 7.0)) - 0.5;
  fine += (vec2(noise(at * 13.0 - t * 0.8 + 3.0), noise(at * 13.0 + t * 0.75 + 11.0)) - 0.5) * 0.6;
  slope += fine * (0.25 + 0.6 * wind) * near;
  vec3 n = normalize(vec3(-slope.x, 1.0, -slope.y));
  vec3 view = normalize(vec3(x, y, 1.0));
  vec3 r = reflect(view, n);
  float fresnel = 0.03 + 0.97 * pow(1.0 - max(dot(-view, n), 0.0), 5.0);
  vec3 deep = mix(uBackground.rgb, ramp(1.0) * 0.3, 0.4) * 0.5;
  vec3 c = mix(deep, sky(r.y * 1.4, x + r.x * 0.4, sun), fresnel);
  // The path of light under the sun: a sheen, and glitter where the slopes catch it.
  vec3 toSun = normalize(vec3(sun.x, sun.y * above, 1.0));
  float facing = max(dot(r, toSun), 0.0);
  c += ramp(0.0) * light * (0.35 * pow(facing, 60.0) + pow(facing, 1400.0) * (2.0 + 8.0 * glitter));
  // Haze at the horizon.
  c = mix(c, sky(0.0, x, sun), exp(y * 30.0) * 0.8);
  return vec4(c + grain() / 255.0, 1.0);
}
`;

const sea = codeLayer("sea", CODE);

export default definePreset({
  name: "Ocean",
  description: "The sea under a low light. The swell follows the bass, glitter on the water follows the high notes.",
  category: "ambient",
  tags: ["calm", "water", "landscape"],
  palette: { colors: ["#ffc27a", "#f0846a", "#7b6fd6", "#2b5f8a"], background: "#0d1a33", text: "#f2f6ff" },
  layers: [sea.layer],
  mappings: [
    sea.move("bass", "swell", 0.15, 0.75, { attack: 400, release: 2200 }),
    sea.move("treble", "glitter", 0.1, 0.9, { attack: 120, release: 600 }),
    move("energy", "layers.sea.params.speed", 0.7, 1.3, { attack: 2000, release: 5000 }),
  ],
  flashing: "none",
  motion: "low",
  controls: [
    { label: "Wind", targets: [sea.target("wind")] },
    { label: "Light", targets: [sea.target("light")] },
    { label: "Clouds", targets: [sea.target("clouds")] },
    { label: "Horizon", targets: [sea.target("horizon")] },
  ],
  fallback: {
    layers: [{ id: "sky", type: "aurora", params: { brightness: 0.55, height: 0.3, density: 0.45, rays: 0.15, stars: 0.3, water: true, horizon: 0.42, speed: 0.6 } }],
  },
});
