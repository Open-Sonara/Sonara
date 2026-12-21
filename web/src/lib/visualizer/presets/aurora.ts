import { definePreset, move } from "./define";

export default definePreset({
  name: "Aurora",
  description: "Northern lights over a still lake. The bass lifts the curtains, the voices bend them, bright sounds light up their rays.",
  category: "ambient",
  tags: ["calm", "landscape", "night"],
  palette: { colors: ["#35f0a0", "#2bb8d6", "#7b5cf5", "#e0529c"], background: "#060a1a", text: "#eaf6ff" },
  layers: [{ id: "sky", type: "aurora", params: { brightness: 0.6, height: 0.5, folds: 0.5, rays: 0.5, density: 0.5, colors: [{ at: 0, color: "palette:0" }, { at: 0.35, color: "palette:1" }, { at: 0.75, color: "palette:2" }, { at: 1, color: "palette:3" }] } }],
  mappings: [
    move("bass", "layers.sky.params.height", 0.28, 0.85, { attack: 160, release: 900 }),
    move("energy", "layers.sky.params.brightness", 0.42, 0.88, { attack: 220, release: 1200 }),
    move("mid", "layers.sky.params.folds", 0.35, 0.65, { attack: 1200, release: 3000 }),
    move("treble", "layers.sky.params.rays", 0.3, 0.9, { attack: 120, release: 500 }),
  ],
  controls: [
    { label: "How many lights", targets: [{ path: "layers.sky.params.density", min: 0.1, max: 1 }] },
    { label: "Movement", targets: [{ path: "layers.sky.params.speed", min: 0, max: 2.5 }] },
    { label: "Stars", targets: [{ path: "layers.sky.params.stars", min: 0, max: 1 }] },
    { label: "Horizon", targets: [{ path: "layers.sky.params.horizon", min: 0.05, max: 0.55 }] },
    { label: "Water in front", targets: [{ path: "layers.sky.params.water" }] },
  ],
  fallback: {
    palette: { colors: ["#35f0a0", "#2bb8d6", "#7b5cf5", "#e0529c"], background: "#060a1a", text: "#eaf6ff" },
    layers: [{ id: "sky", type: "gradient", params: { brightness: 0.7, spread: 0.4, speed: 0.6, colors: [{ at: 0, color: "palette:bg" }, { at: 0.4, color: "palette:0" }, { at: 0.75, color: "palette:1" }, { at: 1, color: "palette:2" }] } }],
    mappings: [move("energy", "layers.sky.params.brightness", 0.4, 0.8, { attack: 220, release: 1200 }), move("bass", "layers.sky.params.scale", 0.9, 1.2, { attack: 160, release: 900 })],
  },
});
