import { codeLayer } from "./code";
import { definePreset } from "./define";

/** A dark disc before a corona: each angle of the corona is a part of the spectrum, so its rays are the music. */
const CODE = `// Eclipse: the corona's rays are the spectrum, the bass makes it wider.
uniform float size;    // "Size" 0.15..0.4 = 0.26
uniform float corona;  // "Corona" 0..1 = 0.35
uniform float rays;    // "Rays" 0..1 = 0.6
uniform float turn;    // "Turning" 0..1 = 0.3
uniform float stars;   // "Stars" 0..1 = 0.5
uniform bool cover;    // "Cover on the moon" = true

vec4 draw(vec2 uv) {
  vec2 p = centered(uv);
  float r = length(p);
  float angle = atan(p.y, p.x);
  float t = uPhase;
  float edge = r - size;

  // The rays: the spectrum mirrored around the circle (lows at the bottom), and slow streaks of their own.
  float around = fract(angle / TAU + 0.25 + t * 0.004 * turn);
  float mirrored = abs(around * 2.0 - 1.0);
  // Peaks fall slowly: the rays grow with the music without flickering.
  float level = spectrumPeak(0.03 + 0.8 * (1.0 - mirrored));
  float streaks = fbm(vec2(around * mix(18.0, 60.0, rays), t * 0.05)) ;
  float reach = size * (0.18 + 0.7 * corona) * (0.55 + 0.9 * streaks * rays + 0.35 * level);
  float glow = exp(-max(edge, 0.0) / max(reach, 1e-3)) * (0.35 + 0.65 * smoothstep(0.0, 0.03, edge));
  float wide = exp(-max(edge, 0.0) / (size * (0.8 + 1.4 * corona))) * 0.25;
  vec3 c = mix(ramp(0.0), ramp(0.55), clamp(edge / (reach * 2.5) + 0.1 * streaks, 0.0, 1.0)) * (glow * (0.9 + 0.2 * level) + wide);

  // The thin bright ring where the light passes the edge.
  c += ramp(0.0) * 1.6 * exp(-abs(edge) * uResolution.y * 0.12);

  // Stars, fewer near the light.
  vec2 cell = floor(uv * uResolution / 3.0);
  float star = step(0.9965, hash(cell)) * hash(cell + 7.0) * stars * smoothstep(size * 1.5, size * 4.0, r);
  c += vec3(star * (0.5 + 0.5 * sin(t * 0.7 + hash(cell + 3.0) * TAU)));

  c += uBackground.rgb * (1.0 - smoothstep(0.0, 1.8, r)) * 0.6;

  // The moon: dark, with a little light from the corona around its rim, or the cover, dimmed, when there is one.
  float inside = 1.0 - smoothstep(-1.5 / uResolution.y, 1.5 / uResolution.y, edge);
  vec3 moon = uBackground.rgb * 0.15 + ramp(0.0) * 0.06 * smoothstep(-size * 0.4, 0.0, edge);
  if (cover) {
    vec2 q = p / (size * 2.0) * 1.42 + 0.5;
    vec4 art = artwork(q);
    moon = mix(moon, art.rgb * 0.42, art.a);
  }
  c = mix(c, moon, inside);
  return vec4(c + grain() / 255.0, 1.0);
}
`;

const sky = codeLayer("sky", CODE);

export default definePreset({
  name: "Eclipse",
  description: "A dark moon before the sun's corona. The rays around it are the music's spectrum, the bass makes the corona wider.",
  category: "circular",
  tags: ["space", "spectrum", "cover"],
  palette: { colors: ["#ffd9a0", "#ff8a4c", "#c2386b", "#3a2a7a"], background: "#04040a", text: "#fff4e6" },
  layers: [sky.layer],
  effects: [{ type: "bloom", params: { amount: 0.35, threshold: 0.55 } }],
  mappings: [sky.move("bass", "corona", 0.2, 0.75, { attack: 200, release: 1100 })],
  flashing: "none",
  motion: "low",
  controls: [
    { label: "Size", targets: [sky.target("size")] },
    { label: "Rays", targets: [sky.target("rays")] },
    { label: "Turning", targets: [sky.target("turn")] },
    { label: "Stars", targets: [sky.target("stars")] },
    { label: "Cover on the moon", type: "boolean", targets: [sky.target("cover")] },
  ],
  fallback: {
    layers: [{ id: "glow", type: "gradient", params: { shape: "radial", colors: [{ at: 0, color: "palette:bg" }, { at: 0.18, color: "palette:bg" }, { at: 0.22, color: "palette:0" }, { at: 0.45, color: "palette:2" }, { at: 1, color: "palette:bg" }], brightness: 0.8, spread: 0.6, speed: 0.2 } }],
    effects: [{ type: "light_rays", params: { amount: 0.5, length: 0.4, threshold: 0.4 } }],
  },
});
