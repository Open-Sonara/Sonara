import { codeLayer } from "./code";
import { definePreset, move } from "./define";

/**
 * Light to have on while doing something else: a few large, soft lights of the palette's colors that wander slowly and
 * melt into each other. The music only breathes in it: louder is a little brighter, the bass makes the lights larger.
 */
const CODE = `// Ambient: soft lights that wander and melt into each other.
uniform float lights;  // "Lights" 2..6 = 4
uniform float size;    // "Size" 0.3..1.2 = 0.7
uniform float drift;   // "Movement" 0..1 = 0.35
uniform float bright;  // "Brightness" 0.2..1 = 0.6
uniform float breathe; // "Breathing" 0..1 = 0

vec4 draw(vec2 uv) {
  float t = uPhase * (0.02 + 0.12 * drift);
  vec2 p = centered(uv);
  float aspect = uResolution.x / uResolution.y;
  // On a tall screen the lights are smaller, or they'd fill it.
  float room = min(1.0, sqrt(aspect));
  vec3 sum = vec3(0.0);
  int n = int(lights + 0.5);
  for (int i = 0; i < 6; i++) {
    if (i >= n) break;
    float k = float(i);
    // Each light on a slow path of its own, never all in one place.
    vec2 at = vec2(sin(t * (0.7 + 0.13 * k) + k * 2.1) * aspect * 0.75, cos(t * (0.5 + 0.11 * k) + k * 1.3) * 0.7);
    float radius = size * room * (0.75 + 0.25 * sin(t * 0.9 + k)) * (1.0 + 0.25 * breathe);
    sum += ramp(k / max(float(n - 1), 1.0)) * exp(-dot(p - at, p - at) / (radius * radius));
  }
  // Light adds up where the lights meet, and settles softly instead of clipping.
  vec3 c = sum * bright * (0.85 + 0.25 * breathe);
  c = uBackground.rgb + c / (1.0 + 0.6 * c);
  return vec4(c + grain() * 1.5 / 255.0, 1.0);
}
`;

const room = codeLayer("room", CODE);

export default definePreset({
  name: "Ambient",
  description: "Soft lights in the palette's colors that wander slowly and melt into each other. The music only lets them breathe.",
  category: "ambient",
  tags: ["calm", "background", "soft"],
  palette: { colors: ["#f6b38e", "#d97aa6", "#7f8fe0", "#5cc6c0"], background: "#121019", text: "#f6f2ff" },
  layers: [room.layer],
  mappings: [room.move("bass", "breathe", 0, 1, { attack: 800, release: 3000 }), move("energy", "layers.room.params.speed", 0.8, 1.25, { mode: "multiply", attack: 3000, release: 6000 })],
  flashing: "none",
  motion: "low",
  controls: [
    { label: "Brightness", targets: [room.target("bright")] },
    { label: "Movement", targets: [room.target("drift")] },
    { label: "Lights", targets: [room.target("lights")] },
    { label: "Size", targets: [room.target("size")] },
  ],
  fallback: {
    layers: [{ id: "room", type: "gradient", params: { shape: "clouds", colors: [{ at: 0, color: "palette:bg" }, { at: 0.25, color: "palette:bg" }, { at: 0.5, color: "palette:3" }, { at: 0.75, color: "palette:2" }, { at: 1, color: "palette:1" }], brightness: 0.6, scale: 1.6, speed: 0.15, spread: 0.6 } }],
  },
});
