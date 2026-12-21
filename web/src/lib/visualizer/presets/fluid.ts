import { definePreset, move } from "./define";

const INK = [
  { at: 0, color: "palette:3" },
  { at: 0.35, color: "palette:0" },
  { at: 0.7, color: "palette:1" },
  { at: 1, color: "palette:2" },
];

export default definePreset({
  name: "Fluid",
  description: "Colored ink poured into dark water: each stream is moved by its own part of the sound, from the bass to the treble, and a beat pushes the water outward.",
  category: "fluid",
  tags: ["ink", "smoke", "flowing"],
  palette: { colors: ["#ff4d8d", "#ffaa45", "#38d9ff", "#7d5cff"], background: "#03040a", text: "#f2f4ff" },
  layers: [
    { id: "water", type: "gradient", params: { shape: "radial", brightness: 0.55, spread: 0.15, speed: 0.1, colors: [{ at: 0, color: "#0b1024" }, { at: 1, color: "palette:bg" }] } },
    { id: "ink", type: "fluid", params: { jets: 4, force: 1, calm: 0.4, curls: 0.3, thickness: 0.15, kick: 0.45, radius: 0.09, fade: 0.4, shading: 0.45, colors: INK } },
  ],
  effects: [{ type: "bloom", params: { amount: 0.3, threshold: 0.45, radius: 0.5 } }],
  mappings: [
    move("bass", "layers.ink.params.force", 1, 1.6, { mode: "multiply", attack: 80, release: 500 }),
    move("energy", "layers.ink.params.ink", 0.8, 1.3, { mode: "multiply", attack: 400, release: 1500 }),
  ],
  controls: [
    { label: "Streams", targets: [{ path: "layers.ink.params.jets" }] },
    { label: "Force", targets: [{ path: "layers.ink.params.force", min: 0.2, max: 2 }] },
    { label: "Curls", targets: [{ path: "layers.ink.params.curls" }] },
    { label: "Ink fades", targets: [{ path: "layers.ink.params.fade" }] },
    { label: "Relief", targets: [{ path: "layers.ink.params.shading" }] },
  ],
  // Without WebGL 2, or where the processor draws it: slow clouds in the same colors.
  fallback: {
    layers: [
      {
        id: "clouds",
        type: "gradient",
        params: { shape: "clouds", brightness: 0.6, scale: 0.75, spread: 0.3, speed: 0.35, colors: [{ at: 0, color: "palette:bg" }, { at: 0.4, color: "palette:bg" }, { at: 0.65, color: "palette:3" }, { at: 0.85, color: "palette:0" }, { at: 1, color: "palette:2" }] },
      },
    ],
    mappings: [move("bass", "layers.clouds.params.brightness", 0.5, 0.7, { attack: 150, release: 900 })],
  },
});
