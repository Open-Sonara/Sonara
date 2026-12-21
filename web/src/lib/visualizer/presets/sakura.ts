import { definePreset, move } from "./define";

// The sky is the scene's own evening light; petals take the palette's tint around a pale blossom color,
// so they stay petals under it whatever the palette is.
const PETALS = [
  { at: 0, color: "palette:0" },
  { at: 0.5, color: "#ffeef2" },
  { at: 1, color: "palette:1" },
];

/** What near and far petals share: they come in at the top, sink about as fast as leaves do, sway and tumble. */
const FALLING = { emitter: "edge", side: "top", rate: 1, life: 18, life_varies: 0.2, speed: 0.05, direction: 160, spread: 40, gravity: 0.25, wind: 0.12, drag: 0.8, turbulence: 0.22, eddies: 1.2, shape: "petal", tumble: 0.7, color_by: "each", mix: "paint", glow: 0 };

export default definePreset({
  name: "Sakura",
  description: "Blossom petals drifting through soft evening light. The music only stirs the breeze: louder parts carry them a little faster.",
  category: "particles",
  tags: ["calm", "spring", "petals"],
  palette: { colors: ["#ffb7c9", "#ff8fb0", "#ffe3ea", "#8fa8ff"], background: "#1b1630", text: "#fff4f7" },
  layers: [
    {
      id: "sky",
      type: "gradient",
      params: { shape: "linear", angle: 100, brightness: 0.8, spread: 0.6, speed: 0.08, colors: [{ at: 0, color: "#3a2a4d" }, { at: 0.55, color: "#7a4a6e" }, { at: 1, color: "#d78a8f" }] },
    },
    { id: "far", type: "particles", params: { ...FALLING, count: 160, life: 24, gravity: 0.15, size: 1.4, variety: 0.3, speed: 0.035, brightness: 0.55, colors: PETALS } },
    { id: "glints", type: "particles", params: { count: 60, rate: 0.8, life: 9, extent: 1.1, speed: 0.01, turbulence: 0.1, size: 3, variety: 0.5, glow: 1, color_by: "each", brightness: 0.2, colors: [{ at: 0, color: "#ffe6c7" }, { at: 1, color: "palette:2" }] } },
    { id: "near", type: "particles", params: { ...FALLING, count: 70, size: 3.2, variety: 0.35, brightness: 0.95, colors: PETALS } },
  ],
  mappings: [
    move("energy", "layers.near.params.wind", 0, 0.3, { mode: "add", attack: 1500, release: 4000 }),
    move("energy", "layers.far.params.wind", 0, 0.22, { mode: "add", attack: 1500, release: 4000 }),
  ],
  controls: [
    { label: "Petals", targets: [{ path: "layers.near.params.count", min: 15, max: 250 }, { path: "layers.far.params.count", min: 40, max: 600 }] },
    { label: "Wind", targets: [{ path: "layers.near.params.wind", min: 0, max: 1 }, { path: "layers.far.params.wind", min: 0, max: 1 }] },
    { label: "Tumbling", targets: [{ path: "layers.near.params.tumble" }, { path: "layers.far.params.tumble" }] },
    { label: "Size", targets: [{ path: "layers.near.params.size", min: 1.5, max: 6 }, { path: "layers.far.params.size", min: 0.6, max: 2.6 }] },
  ],
});
