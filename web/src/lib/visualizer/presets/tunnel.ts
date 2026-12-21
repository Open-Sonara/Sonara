import { codeLayer } from "./code";
import { definePreset, move } from "./define";

/**
 * Flying down a tube: each pixel's angle and the inverse of its distance from the middle are a place on the wall.
 * The path bends, so the far end wanders; rings of light pass by with the bass, the wall's seams carry the spectrum.
 */
const CODE = `// Tunnel: rings of light pass by with the bass, the seams of the wall carry the spectrum.
uniform float sides;   // "Sides" 3..12 = 6
uniform float bend;    // "Bends" 0..1 = 0.5
uniform float lines;   // "Lines" 0..1 = 0.6
uniform float rings;   // "Rings" 0..1 = 0
uniform float glow;    // "Glow at the end" 0..1 = 0.5
uniform bool round_;   // "Round" = false

vec2 path(float z) { return vec2(sin(z * 0.11), cos(z * 0.083 + 1.3)) * bend; }

vec4 draw(vec2 uv) {
  float t = uPhase * 1.2;
  vec2 p = centered(uv);
  // Where the tunnel goes: the middle moves with the path a little ahead.
  p -= (path(t + 3.0) - path(t)) * 0.35;
  // Turned slowly (the picture, so that the angle still wraps around on a seam).
  float roll = 0.15 * sin(t * 0.05);
  p = mat2(cos(roll), sin(roll), -sin(roll), cos(roll)) * p;
  float angle = atan(p.y, p.x);
  float n = floor(sides + 0.5);
  // A polygon instead of a circle: the distance to its nearest side.
  float wedge = TAU / n;
  float r = round_ ? length(p) : length(p) * cos(mod(angle + wedge * 0.5, wedge) - wedge * 0.5);
  r = max(r, 0.002);
  float z = 1.0 / r;
  float far = z + t;
  float u = (angle / TAU + 0.5) * n;
  // Seams between the sides and a thinner line in the middle of each; rings across.
  float px = 1.0 / (uResolution.y * r);
  float side = abs(fract(u) - 0.5) * 2.0;
  float seam = 1.0 - smoothstep(0.0, 0.06 + px * 2.0, 1.0 - side);
  float strip = 1.0 - smoothstep(0.0, 0.03 + px, abs(side - 0.33));
  float across = abs(fract(far * 2.0) - 0.5) * 2.0;
  float aw = fwidth(far * 2.0) * 2.0;
  float ring = 1.0 - smoothstep(0.0, 0.05 + aw, 1.0 - across);
  float level = spectrumPeak(fract(u / n * 2.0) * 0.6 + 0.02);
  // Panels: each a little different, darker toward its edges.
  vec2 panel = vec2(floor(u), floor(far * 2.0));
  float tone = 0.1 + 0.08 * hash(panel) + 0.05 * noise(vec2(u * 3.0, far * 6.0));
  vec3 base = palette(panel.y * 0.02 + panel.x / n * 0.25) * tone * (0.7 + 0.3 * side);
  vec3 c = base;
  c += palette(0.0 + panel.x / n * 0.5) * seam * lines * (0.6 + 0.6 * level);
  c += palette(0.3 + panel.y * 0.02) * strip * lines * 0.18;
  c += ramp(0.0) * ring * lines * (0.2 + 0.5 * rings);
  // Far away fades into the dark, or into light when the end is lit.
  float fog = exp(-z * 0.11);
  vec3 end = ramp(0.0) * glow * (0.6 + 0.2 * rings) + uBackground.rgb;
  c = mix(end, c, fog);
  c += ramp(0.0) * glow * 0.6 * exp(-r * 9.0);
  return vec4(c + grain() / 255.0, 1.0);
}
`;

const tube = codeLayer("tube", CODE);

export default definePreset({
  name: "Tunnel",
  description: "Flying down a tunnel. Rings of light pass by with the bass, the seams of the walls carry the spectrum.",
  category: "tunnel",
  tags: ["motion", "spectrum", "neon"],
  palette: { colors: ["#39e1ff", "#7a5cff", "#ff4fb8", "#ffb347"], background: "#05040c", text: "#e8f6ff" },
  layers: [tube.layer],
  effects: [{ type: "bloom", params: { amount: 0.45, threshold: 0.45 } }],
  mappings: [tube.move("bass", "rings", 0, 1, { attack: 150, release: 700 }), move("energy", "layers.tube.params.speed", 0.7, 1.4, { mode: "multiply", attack: 1500, release: 3500 })],
  flashing: "mild",
  motion: "high",
  controls: [
    { label: "Speed", targets: [{ path: "layers.tube.params.speed", min: 0.2, max: 2 }] },
    { label: "Sides", targets: [tube.target("sides")] },
    { label: "Bends", targets: [tube.target("bend")] },
    { label: "Glow at the end", targets: [tube.target("glow")] },
    { label: "Round", type: "boolean", targets: [tube.target("round_")] },
  ],
  fallback: {
    // Six mirrored copies and the echo turn every bass hit into a large area: bars that fall back slowly and are a little
    // see-through keep it below what the flash limiter would have to hold (it held 15–31 % of the frames before).
    layers: [{ id: "bars", type: "spectrum", opacity: 0.75, params: { base: "center", height: 0.25, gap: 0.45, fall: 1.6 } }],
    effects: [{ type: "kaleidoscope", params: { segments: 6, speed: 0.4 } }, { type: "feedback", params: { length: 1.5, zoom: 0.35, mode: "light" } }, { type: "bloom", params: { amount: 0.4 } }],
  },
});
