import { codeLayer } from "./code";
import { definePreset, move } from "./define";

/**
 * Mirrors folded around the middle, over the cover when there is one (its own colors, turned into a pattern), or over
 * flowing color without one. The bass pushes the pattern outwards, the mids turn it.
 */
const CODE = `// Kaleidoscope: the cover, or flowing color, folded between mirrors.
uniform float mirrors; // "Mirrors" 3..16 = 8
uniform float zoom;    // "Zoom" 0.5..3 = 1.2
uniform float turning; // "Turning" -1..1 = 0.25
uniform float flow;    // "Flow" 0..1 = 0.5
uniform float push;    // "Push" 0..1 = 0
uniform bool cover;    // "Use the cover" = true

/** Without a cover: marbled color, dark between, with fine bright veins along its contour lines. */
vec3 flowing(vec2 q, float t) {
  vec2 w = q + 0.55 * vec2(fbm(q * 1.2 + t * 0.05), fbm(q * 1.2 - t * 0.04 + 4.0));
  float f = fbm(w * 1.7 + t * 0.03);
  float level = f * 7.0;
  float across = 1.0 - abs(fract(level) - 0.5) * 2.0;
  float vein = 1.0 - smoothstep(0.0, 0.06 + fwidth(level) * 2.0, across);
  // Dark parts in the background's color (a dimmed yellow would be olive), the light ones in the palette's.
  vec3 c = mix(uBackground.rgb + ramp(0.75) * 0.06, palette(f * 1.6 + t * 0.01) * 0.75, smoothstep(0.45, 0.75, f));
  return c + mix(palette(f * 1.6 + 0.35), vec3(1.0), 0.3) * vein * (0.35 + 0.5 * smoothstep(0.3, 0.7, f));
}

vec4 draw(vec2 uv) {
  float t = uPhase;
  vec2 p = centered(uv);
  float r = length(p);
  float n = floor(mirrors + 0.5);
  float wedge = PI / n;
  float a = atan(p.y, p.x) + t * 0.05 * turning;
  // Fold the angle into one wedge, mirrored every other time.
  a = mod(a, 2.0 * wedge);
  a = abs(a - wedge);
  float s = r / zoom * (1.0 - 0.18 * push) + t * 0.006 * flow;
  vec2 q = vec2(cos(a), sin(a)) * s;
  vec3 c;
  if (cover && uHasArtwork > 0.5) {
    // Tiled back and forth, so the pattern has no seams.
    vec2 m = abs(fract(q * 0.9 + vec2(0.5 + t * 0.004 * flow, 0.2) ) * 2.0 - 1.0);
    c = artwork(m).rgb;
    // More contrast, and a light cover doesn't fill the screen with white.
    c = mix(c, c * c * 1.6, 0.35) * (0.95 - 0.3 * luma(c));
  } else c = flowing(q * 2.2, t * (0.3 + 1.4 * flow));
  // Light along the mirrors' edges, and a darker rim.
  float seam = exp(-a * r * uResolution.y * 0.02);
  c += ramp(0.0) * seam * 0.12;
  c *= 1.0 - 0.45 * smoothstep(0.7, 1.6, r);
  return vec4(c + grain() / 255.0, 1.0);
}
`;

const glass = codeLayer("glass", CODE);

export default definePreset({
  name: "Kaleidoscope",
  description: "The cover, or flowing color without one, folded between mirrors. The bass pushes the pattern outwards.",
  category: "kaleidoscope",
  tags: ["symmetry", "cover", "colorful"],
  palette: { colors: ["#ffcf5c", "#ff6f91", "#845ec2", "#00c9a7"], background: "#0b0614", text: "#fff6ec" },
  layers: [glass.layer],
  mappings: [glass.move("bass", "push", 0, 1, { attack: 180, release: 900 }), move("mid", "layers.glass.params.speed", 0.7, 1.3, { mode: "multiply", attack: 1200, release: 3000 })],
  flashing: "none",
  motion: "medium",
  controls: [
    { label: "Mirrors", targets: [glass.target("mirrors")] },
    { label: "Zoom", targets: [glass.target("zoom")] },
    { label: "Turning", targets: [glass.target("turning")] },
    { label: "Flow", targets: [glass.target("flow")] },
    { label: "Use the cover", type: "boolean", targets: [glass.target("cover")] },
  ],
  fallback: {
    layers: [
      { id: "color", type: "gradient", params: { shape: "clouds", colors: [{ at: 0, color: "palette:bg" }, { at: 0.3, color: "palette:2" }, { at: 0.55, color: "palette:1" }, { at: 0.8, color: "palette:0" }, { at: 1, color: "palette:3" }], brightness: 0.7, scale: 0.6, speed: 0.5 } },
    ],
    effects: [{ type: "kaleidoscope", params: { segments: 8, speed: 0.6 } }, { type: "vignette", params: { amount: 0.4 } }],
  },
});
