import { definePreset, move } from "./define";

const DUST = [
  { at: 0, color: "palette:0" },
  { at: 0.5, color: "palette:1" },
  { at: 1, color: "palette:2" },
];

export default definePreset({
  name: "Stardust",
  description: "Fine dust of light drifting in slow currents, with soft motes close by. The bass makes the grains larger, bright sounds strike small sparks.",
  category: "particles",
  tags: ["calm", "space", "glow"],
  palette: { colors: ["#62c6ff", "#b47cff", "#ff9d6e", "#5ff0c4"], background: "#04050d", text: "#eef2ff" },
  layers: [
    { id: "sky", type: "gradient", params: { shape: "clouds", brightness: 0.75, scale: 1.1, spread: 0.1, speed: 0.12, colors: [{ at: 0, color: "palette:bg" }, { at: 0.45, color: "#120f33" }, { at: 0.75, color: "#0a2036" }, { at: 1, color: "#22103a" }] } },
    {
      id: "dust",
      type: "particles",
      params: { count: 8000, rate: 0.95, life: 9, extent: 1.1, speed: 0.02, drag: 0.8, turbulence: 0.28, eddies: 1.4, swirl: 0.08, size: 0.2, variety: 0.7, size_end: 0.6, glow: 0.35, trails: 0.18, color_by: "each", brightness: 0.85, colors: DUST },
    },
    {
      id: "motes",
      type: "particles",
      params: { count: 240, rate: 0.9, life: 11, extent: 1.15, speed: 0.025, drag: 0.6, turbulence: 0.18, eddies: 2.2, size: 1.7, variety: 0.6, glow: 1, color_by: "each", brightness: 0.28, colors: DUST },
    },
  ],
  effects: [{ type: "bloom", params: { amount: 0.6, threshold: 0.3, radius: 0.7 } }],
  mappings: [
    move("bass", "layers.dust.params.size", 1, 1.7, { mode: "multiply", attack: 90, release: 450 }),
    move("bass", "layers.motes.params.size", 1, 1.25, { mode: "multiply", attack: 120, release: 600 }),
    move("treble", "layers.dust.params.sparks", 0, 0.5, { attack: 60, release: 250 }),
    move("energy", "layers.dust.params.turbulence", 0.22, 0.55, { attack: 600, release: 2000 }),
  ],
  controls: [
    { label: "How much dust", targets: [{ path: "layers.dust.params.count", min: 2000, max: 20000 }] },
    { label: "Currents", targets: [{ path: "layers.dust.params.turbulence", min: 0, max: 1.2 }] },
    { label: "Size", targets: [{ path: "layers.dust.params.size", min: 0.08, max: 0.8 }] },
    { label: "Trails", targets: [{ path: "layers.dust.params.trails", min: 0, max: 0.9 }] },
    { label: "Glow", targets: [{ path: "effects.0.amount", min: 0, max: 1.2 }] },
  ],
});
