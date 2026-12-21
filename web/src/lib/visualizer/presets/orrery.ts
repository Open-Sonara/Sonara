import { definePreset, move } from "./define";

export default definePreset({
  name: "Orrery",
  description: "Glossy moons circle a soft ball over a dark mirror. The ball swells with the low, middle and high sounds, and each moon grows with its own range of frequencies.",
  category: "space",
  tags: ["objects", "calm", "3d"],
  palette: { colors: ["#ffb86b", "#ff5f8f", "#7a7cff", "#3fe0d0"], background: "#07060f", text: "#fff2e0" },
  camera: { mode: "orbit", height: 0.3, fov: 50, distance: 1.05, speed: 0.25, sway: 0.2 },
  layers: [
    { id: "glow", type: "gradient", params: { shape: "radial", brightness: 0.45, colors: [{ at: 0, color: "palette:2" }, { at: 0.6, color: "palette:bg" }, { at: 1, color: "palette:bg" }] } },
    { id: "dust", type: "particles3d", params: { shape: "sphere", count: 3000, size: 0.9, spread: 3, speed: 0.3, react: 0.4, brightness: 0.8, twinkle: 0.5, colors: [{ at: 0, color: "palette:3" }, { at: 1, color: "palette:2" }] } },
    { id: "moons", type: "objects", params: { shape: "sphere", arrangement: "ring", count: 18, middle: true, material: "glossy", amount: 0.7, spin: 0.4, floor: true } },
  ],
  effects: [{ type: "bloom", params: { amount: 0.35, threshold: 0.6, radius: 0.5 } }],
  mappings: [move("bass", "layers.glow.params.brightness", 0.35, 0.6, { attack: 200, release: 1200 })],
  controls: [
    { label: "Surface", targets: [{ path: "layers.moons.params.material" }] },
    { label: "Shape", targets: [{ path: "layers.moons.params.shape" }] },
    { label: "How many", targets: [{ path: "layers.moons.params.count", min: 4, max: 60 }] },
    { label: "Moved by the music", targets: [{ path: "layers.moons.params.amount", min: 0, max: 1 }] },
    { label: "The cover on them", targets: [{ path: "layers.moons.params.cover" }] },
  ],
});
