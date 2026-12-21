import { codeLayer } from "./code";
import { definePreset, move } from "./define";

/**
 * A Julia set (z → z² + c) whose c goes slowly along the edge of the Mandelbrot set's heart, a little in and out: there
 * the set winds into spirals, opens into branches and grows together again, into new forms all the time. Its edge glows (distance estimate), its
 * outside is lit by how fast each point escapes.
 */
const CODE = `// Genesis: a fractal that keeps growing into new forms.
uniform float zoom;    // "Zoom" 0.6..3 = 1.5
uniform float change;  // "How fast it changes" 0..1 = 0.35
uniform float glow;    // "Glow" 0..1 = 0.5
uniform float depth;   // "Depth" 32..160 = 96
uniform float swell;   // "Swell" 0..1 = 0
uniform float shimmer; // "Shimmer" 0..1 = 0

vec4 draw(vec2 uv) {
  float t = uPhase * (0.01 + 0.05 * change);
  float a = t * 0.6;
  vec2 p = mat2(cos(a), sin(a), -sin(a), cos(a)) * centered(uv) / (zoom * (1.0 + 0.1 * swell));
  // On the edge of the cardioid (e^iθ / 2 − e^2iθ / 4), breathing in and out of it.
  float th = t * 1.3 + 1.2;
  vec2 c = (0.5 * vec2(cos(th), sin(th)) - 0.25 * vec2(cos(2.0 * th), sin(2.0 * th))) * (0.985 + 0.03 * sin(t * 2.3));
  vec2 z = p;
  vec2 dz = vec2(1.0, 0.0);
  float m2 = dot(z, z);
  float trap = 10.0;
  float n = 0.0;
  int steps = int(depth * clamp(uDetail, 0.5, 1.0));
  for (int i = 0; i < 160; i++) {
    if (i >= steps || m2 > 1024.0) break;
    dz = 2.0 * vec2(z.x * dz.x - z.y * dz.y, z.x * dz.y + z.y * dz.x);
    z = vec2(z.x * z.x - z.y * z.y, 2.0 * z.x * z.y) + c;
    m2 = dot(z, z);
    trap = min(trap, length(z - vec2(0.25, 0.1)));
    n += 1.0;
  }
  float pixel = 2.0 / (uResolution.y * zoom);
  vec3 col;
  if (m2 > 1024.0) {
    // Outside: a soft light by how fast it escapes, and a bright edge where the set is close.
    float smoothN = n - log2(log2(m2) * 0.5);
    float distance = 0.5 * sqrt(m2 / dot(dz, dz)) * log(m2);
    float edge = exp(-distance / (pixel * mix(2.0, 14.0, glow)));
    float bands = smoothN * 0.06 + atan(z.y, z.x) / TAU * 0.15 + t * 0.4;
    col = palette(bands) * (0.04 + 0.7 * pow(min(smoothN / 40.0, 1.0), 1.4)) + mix(palette(0.1 + smoothN * 0.02), vec3(1.0), 0.25) * edge * (0.8 + 0.6 * shimmer);
  } else {
    // Inside: dark, with the paths of the points shining through as rings of color.
    float k = -log(max(trap, 1e-4));
    col = palette(0.45 + k * 0.12 + t * 0.2) * (0.03 + 0.4 * exp(-trap * 9.0)) * (0.9 + 0.5 * shimmer);
    // Where the points end up turning, a quiet field of color.
    col += palette(atan(z.y, z.x) / TAU + t * 0.3) * 0.07 * (0.5 + 0.5 * sin(k * 2.0));
  }
  col *= 1.0 - 0.35 * smoothstep(0.7, 1.6, length(centered(uv)));
  return vec4(col + grain() / 255.0, 1.0);
}
`;

const art = codeLayer("form", CODE, { params: { speed: 1 } });

export default definePreset({
  name: "Genesis",
  description: "A fractal that keeps growing into new forms. The bass lets it breathe, bright sounds add fine light.",
  category: "fractal",
  tags: ["fractal", "slow", "deep"],
  palette: { colors: ["#ff9a3c", "#e8457a", "#7a4cf0", "#2fb7d8"], background: "#05030c", text: "#f4ecff" },
  layers: [art.layer],
  mappings: [art.move("bass", "swell", 0, 1, { attack: 260, release: 1400 }), art.move("treble", "shimmer", 0, 1, { attack: 120, release: 700 }), move("energy", "layers.form.params.speed", 0.7, 1.6, { attack: 1500, release: 4000 })],
  flashing: "none",
  motion: "low",
  controls: [
    { label: "How fast it changes", targets: [art.target("change")] },
    { label: "Zoom", targets: [art.target("zoom")] },
    { label: "Glow", targets: [art.target("glow")] },
    { label: "Depth", targets: [art.target("depth")] },
  ],
  fallback: {
    layers: [{ id: "glow", type: "gradient", params: { shape: "clouds", colors: [{ at: 0, color: "palette:bg" }, { at: 0.3, color: "palette:bg" }, { at: 0.6, color: "palette:2" }, { at: 0.85, color: "palette:1" }, { at: 1, color: "palette:0" }], brightness: 0.85, scale: 0.6, speed: 0.3 } }],
    effects: [{ type: "kaleidoscope", params: { segments: 6, speed: 0.3 } }, { type: "vignette", params: { amount: 0.5 } }],
  },
});
