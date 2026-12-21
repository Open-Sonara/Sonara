import { definePreset, move } from "./define";

export default definePreset({
  name: "Horizon",
  description: "A glowing grid of land flies toward a setting sun. Each moment of the song becomes a ridge along the valley, the bass at its walls, and the grid shines brighter with the high notes.",
  category: "space",
  tags: ["retro", "landscape", "3d"],
  motion: "medium",
  palette: { colors: ["#ff3f8e", "#ffb347", "#ffe66d", "#ff6ad5"], background: "#0b0620", text: "#ffe9f4" },
  camera: { mode: "fly", height: 0.8, fov: 60, speed: 1, sway: 0.3, tilt: -7 },
  layers: [{ id: "land", type: "terrain", params: { style: "lines", mountains: 0.55, music: 0.65, glow: 0.5, sun: 0.75 } }],
  effects: [{ type: "bloom", params: { amount: 0.5, threshold: 0.5, radius: 0.55 } }],
  mappings: [move("energy", "layers.land.params.glow", 0.3, 0.8, { attack: 250, release: 1500 })],
  controls: [
    { label: "Drawn as", targets: [{ path: "layers.land.params.style" }] },
    { label: "Mountains", targets: [{ path: "layers.land.params.mountains", min: 0, max: 0.7 }] },
    { label: "Shaped by the music", targets: [{ path: "layers.land.params.music", min: 0, max: 1 }] },
    { label: "Speed", targets: [{ path: "camera.speed", min: 0, max: 1.2 }, { path: "layers.land.params.speed", min: 0, max: 1.2 }] },
    { label: "Water", targets: [{ path: "layers.land.params.water", min: 0, max: 0.6 }] },
  ],
});
