import { definePreset, move } from "./define";

/**
 * Clouds of gas far away: soft glow and finer wisps of noise bent by noise, thicker towards the middle, colored by how
 * dense they are, with dark lanes of dust in front.
 */
const CLOUDS = `uniform float gas_glow;   // "Glow of the gas" 0..1 = 0.45
uniform float gas_size;   // "Size of the clouds" 0..1 = 0.5
uniform float dust_lanes; // "Dark lanes" 0..1 = 0.55
uniform float gas_drift;  // "Drift" 0..1 = 0.4
vec4 draw(vec2 uv) {
  vec2 p = centered(uv) * mix(1.1, 0.5, gas_size);
  float t = uPhase * (0.008 + 0.04 * gas_drift);
  vec2 q = vec2(fbm(p + vec2(t, -0.7 * t)), fbm(p + vec2(5.2 - 0.5 * t, 1.3 + t))) - 0.5;
  vec2 w = p + 1.1 * q;
  float d = fbm(w * 1.5 + vec2(1.7, 9.2));
  float glow = smoothstep(0.4, 0.85, d);
  float wisps = smoothstep(0.55, 0.95, fbm(w * 3.4 + q * 2.5 + 4.0));
  float middle = smoothstep(1.25, 0.15, length(p * vec2(0.75, 1.15) / mix(1.1, 0.5, gas_size) + q * 0.7));
  vec3 tint = pick(u_colors, clamp(d * 1.4 - 0.35 + q.x * 0.8, 0.0, 1.0)).rgb;
  vec3 c = tint * (glow * 0.8 + wisps * wisps * 1.6) * middle * (0.5 + 1.3 * gas_glow);
  float lanes = smoothstep(0.52, 0.8, fbm(w * 2.4 + 11.0 - q));
  c *= 1.0 - lanes * dust_lanes * 0.8;
  return vec4(c + uBackground.rgb + grain() / 255.0, 1.0);
}`;

const STARS = [
  { at: 0, color: "#ffffff" },
  { at: 0.6, color: "palette:2" },
  { at: 1, color: "palette:0" },
];

const DUST = { count: 2500, rate: 0.9, life: 10, extent: 1.15, speed: 0.01, drag: 0.6, turbulence: 0.12, eddies: 1.6, swirl: 0.12, attract: 0.015, size: 0.3, variety: 0.8, size_end: 0.5, glow: 0.6, color_by: "each", brightness: 0.8 };

export default definePreset({
  name: "Nebula",
  description: "Slow clouds of colored gas between stars, and dust that circles the middle. The bass makes the gas glow, high sounds make the stars sparkle.",
  category: "space",
  tags: ["space", "calm", "clouds"],
  palette: { colors: ["#ff6fa8", "#8b6bff", "#4fc8ff", "#ffcf8a"], background: "#03030a", text: "#eef0ff" },
  layers: [
    { id: "gas", type: "shader", params: { code: CLOUDS, speed: 1, p1: 0.45, p2: 0.5, p3: 0.55, p4: 0.4, colors: [{ at: 0, color: "palette:1" }, { at: 0.4, color: "palette:0" }, { at: 0.75, color: "palette:2" }, { at: 1, color: "palette:3" }] } },
    { id: "stars", type: "particles", params: { count: 700, rate: 1, life: 16, life_varies: 0.7, extent: 1.1, speed: 0, turbulence: 0, size: 0.1, variety: 1, glow: 0.5, color_by: "each", brightness: 0.9, colors: STARS } },
    { id: "dust", type: "particles", params: { ...DUST, colors: [{ at: 0, color: "palette:0" }, { at: 0.5, color: "palette:1" }, { at: 1, color: "palette:3" }] } },
  ],
  effects: [{ type: "bloom", params: { amount: 0.45, threshold: 0.35, radius: 0.8 } }],
  mappings: [
    move("bass", "layers.gas.params.p1", 0.35, 0.75, { attack: 150, release: 900 }),
    move("treble", "layers.stars.params.sparks", 0, 0.35, { attack: 60, release: 300 }),
    move("energy", "layers.dust.params.swirl", 0.08, 0.3, { attack: 800, release: 2500 }),
  ],
  controls: [
    { label: "Glow of the gas", targets: [{ path: "layers.gas.params.p1" }] },
    { label: "Size of the clouds", targets: [{ path: "layers.gas.params.p2" }] },
    { label: "Dark lanes", targets: [{ path: "layers.gas.params.p3" }] },
    { label: "Stars", targets: [{ path: "layers.stars.params.count", min: 100, max: 2500 }] },
    { label: "Dust", targets: [{ path: "layers.dust.params.count", min: 100, max: 8000 }] },
  ],
  fallback: {
    layers: [
      {
        id: "gas",
        type: "gradient",
        params: { shape: "clouds", brightness: 0.5, scale: 0.8, spread: 0.25, speed: 0.12, colors: [{ at: 0, color: "palette:bg" }, { at: 0.45, color: "palette:bg" }, { at: 0.7, color: "palette:1" }, { at: 0.9, color: "palette:0" }, { at: 1, color: "palette:2" }] },
      },
      // Without WebGL every dot is a call and its glow is pixels to fill: fewer, tighter ones keep it light.
      { id: "stars", type: "particles", params: { count: 400, rate: 1, life: 16, life_varies: 0.7, extent: 1.1, speed: 0, turbulence: 0, size: 0.12, variety: 1, glow: 0.5, color_by: "each", brightness: 0.9, colors: STARS } },
      { id: "dust", type: "particles", params: { ...DUST, count: 700, glow: 0.35, brightness: 0.9, colors: [{ at: 0, color: "palette:0" }, { at: 0.5, color: "palette:1" }, { at: 1, color: "palette:3" }] } },
    ],
    mappings: [move("treble", "layers.stars.params.sparks", 0, 0.35, { attack: 60, release: 300 })],
  },
});
