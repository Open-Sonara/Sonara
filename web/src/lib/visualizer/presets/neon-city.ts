import { definePreset, move } from "./define";

export default definePreset({
  name: "Neon City",
  description: "A slow flight down a rainy avenue at night. Windows light up with the frequencies they belong to, the neon swells with the middle of the song, and traffic streams past below.",
  category: "space",
  tags: ["city", "night", "3d"],
  motion: "high",
  palette: { colors: ["#ff2d95", "#21e6ff", "#b04dff", "#ffb14a"], background: "#05040d", text: "#ffe9c8" },
  camera: { mode: "fly", height: 0.9, fov: 64, speed: 0.3, sway: 0.35, tilt: 2 },
  layers: [{ id: "city", type: "city", params: { height: 0.55, lit: 0.5, music: 0.75, neon: 0.6, traffic: 0.6, rain: 0.45, fog: 0.5 } }],
  effects: [{ type: "bloom", params: { amount: 0.45, threshold: 0.55, radius: 0.5 } }],
  mappings: [move("mid", "layers.city.params.neon", 0.45, 0.85, { attack: 300, release: 1800 })],
  controls: [
    { label: "Rain", targets: [{ path: "layers.city.params.rain", min: 0, max: 1 }] },
    { label: "Towers", targets: [{ path: "layers.city.params.height", min: 0, max: 1 }] },
    { label: "Traffic", targets: [{ path: "layers.city.params.traffic", min: 0, max: 1 }] },
    { label: "Speed", targets: [{ path: "camera.speed", min: 0, max: 0.4 }] },
    { label: "Fog", targets: [{ path: "layers.city.params.fog", min: 0, max: 1 }] },
  ],
});
