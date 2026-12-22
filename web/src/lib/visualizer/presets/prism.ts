import { codeLayer } from "./code";
import { definePreset } from "./define";

/**
 * Cut glass before a few soft lights: the picture is a grid of triangles (three families of lines at 60°), and each
 * triangle bends what is behind it its own way, red, green and blue a little apart, as glass does. The lights are the
 * music: lows, mids and highs, one each. The bass spreads the colors, the high notes catch on the edges.
 */
const CODE = `// Prism: facets of glass before soft lights; the bass spreads the colors, high notes catch on the edges.
uniform float facets;   // "Facets" 1..6 = 2.4
uniform float spread;   // "Spread of the colors" 0..1 = 0.25
uniform float edges;    // "Edges" 0..1 = 0
uniform float drift;    // "Movement" 0..1 = 0.5
uniform float bending;  // "Bending" 0..1 = 0.5
uniform float brightness; // "Brightness" 0.3..1.5 = 1
uniform float lows;     // "Lows" 0..1 = 0
uniform float mids;     // "Mids" 0..1 = 0
uniform float highs;    // "Highs" 0..1 = 0

/** The lights behind the glass: three that wander, one for the lows, the mids and the highs, and a faint haze. */
vec3 behind(vec2 q, float t) {
  vec3 c = uBackground.rgb * 0.6 + ramp(0.5) * 0.05 * fbm(q * 1.5 + t * 0.02);
  for (int i = 0; i < 3; i++) {
    float k = float(i);
    vec2 at = vec2(sin(t * (0.21 + 0.07 * k) + k * 2.4) * 0.9, cos(t * (0.17 + 0.05 * k) + k * 1.7) * 0.55);
    float level = i == 0 ? lows : i == 1 ? mids : highs;
    float r = 0.48 + 0.12 * level;
    c += ramp(k / 2.0) * exp(-dot(q - at, q - at) / (r * r)) * (0.6 + 0.4 * level);
  }
  return c;
}

vec4 draw(vec2 uv) {
  float t = uPhase * (0.3 + 1.4 * drift);
  vec2 p = centered(uv);
  float a = t * 0.012;
  vec2 q = mat2(cos(a), sin(a), -sin(a), cos(a)) * p * facets;
  // Three families of lines, 60° apart, make the triangles.
  vec3 at = vec3(q.y, dot(q, vec2(0.8660254, -0.5)), dot(q, vec2(-0.8660254, -0.5)));
  vec3 cell = floor(at);
  vec3 side = min(fract(at), 1.0 - fract(at));
  float edge = min(min(side.x, side.y), side.z) / facets;
  float h = hash(cell.xy + cell.z * 7.31);
  // Each facet's tilt: like its neighbors' (the glass is one piece), a little of its own.
  vec2 middle = (cell.xy + 0.5) / facets;
  float turn = noise(middle * 0.8 + t * 0.02) * TAU * 2.0 + h * 1.5;
  vec2 tilt = vec2(cos(turn), sin(turn)) * (0.04 + 0.3 * bending) * (0.6 + 0.8 * h);
  float apart = 0.08 + 0.5 * spread;
  vec3 c = vec3(behind(p + tilt * (1.0 + apart), t).r, behind(p + tilt, t).g, behind(p + tilt * (1.0 - apart), t).b);
  c *= 0.8 + 0.4 * h;
  // Edges: a fine line of light, brighter with the high notes; thinner than a pixel is a fainter line.
  float px = 1.5 / uResolution.y;
  float line = (1.0 - smoothstep(0.0, px, edge)) * (0.12 + 0.6 * edges);
  c += mix(ramp(0.25), vec3(1.0), 0.6) * line * (0.4 + 0.6 * clamp(luma(c) * 2.0, 0.0, 1.0));
  c *= brightness;
  c *= 1.0 - 0.35 * smoothstep(0.8, 1.7, length(p));
  return vec4(c + grain() / 255.0, 1.0);
}
`;

const glass = codeLayer("glass", CODE);

export default definePreset({
  name: "Prism",
  description: "Facets of glass bend soft light into its colors. The bass spreads them apart, high notes catch on the edges.",
  category: "abstract",
  tags: ["glass", "colorful", "slow"],
  palette: { colors: ["#ffe08a", "#ff7eb6", "#7aa2ff", "#43e0c2"], background: "#0a0a14", text: "#f7f7ff" },
  layers: [glass.layer],
  // Softened: each light is a large part of the picture.
  mappings: [
    glass.move("bass", "spread", 0.1, 0.8, { attack: 220, release: 1200 }),
    glass.move("treble", "edges", 0, 1, { attack: 150, release: 600 }),
    glass.move("bass", "lows", 0, 1, { attack: 400, release: 1400 }),
    glass.move("mid", "mids", 0, 1, { attack: 400, release: 1400 }),
    glass.move("treble", "highs", 0, 1, { attack: 400, release: 1400 }),
  ],
  flashing: "none",
  motion: "low",
  controls: [
    { label: "Facets", targets: [glass.target("facets")] },
    { label: "Bending", targets: [glass.target("bending")] },
    { label: "Movement", targets: [glass.target("drift")] },
    { label: "Brightness", targets: [glass.target("brightness")] },
  ],
  fallback: {
    layers: [{ id: "light", type: "gradient", params: { shape: "clouds", colors: [{ at: 0, color: "palette:bg" }, { at: 0.4, color: "palette:bg" }, { at: 0.65, color: "palette:0" }, { at: 0.85, color: "palette:1" }, { at: 1, color: "palette:2" }], brightness: 0.6, scale: 0.8, speed: 0.3 } }],
    effects: [{ type: "kaleidoscope", params: { segments: 3, speed: 0.2, zoom: 1.2 } }, { type: "chromatic", params: { amount: 0.4 } }],
  },
});
