import { definePreset } from "./define";

export default definePreset({
  name: "Halo",
  description: "The cover in a ring of light. The ring is the spectrum, low sounds at the bottom and high ones at the top, and the whole room takes the cover’s colors.",
  category: "artwork",
  tags: ["cover", "spectrum", "circle"],
  palette: { source: "artwork", colors: ["#ff9a76", "#ff5c8a", "#a05cff", "#5c8aff"], background: "#0c0812", text: "#fff4f7" },
  layers: [
    { id: "room", type: "backdrop", params: { blur: 0.85, brightness: 0.24, flow: 0.6, drift: 0.5, parallax: 0.6, vignette: 0.6, react: 0.5 } },
    { id: "cover", type: "artwork", transform: { y: 0.12 }, params: { style: "circle", size: 0.52, turn: 3, ring: "bars", ring_length: 0.6, glow: 0.8, tilt: 0.2, parallax: 0.5, pulse: 0.45, change: "flip", ring_colors: [{ at: 0, color: "palette:0" }, { at: 0.5, color: "palette:1" }, { at: 1, color: "palette:2" }] } },
    { id: "song", type: "track-info", params: { place: "bottom", size: 0.042, album: false } },
  ],
  controls: [
    { label: "The cover as", targets: [{ path: "layers.cover.params.style" }] },
    { label: "Around it", targets: [{ path: "layers.cover.params.ring" }] },
    { label: "Length of the bars", targets: [{ path: "layers.cover.params.ring_length", min: 0.1, max: 0.8 }] },
    { label: "Light", targets: [{ path: "layers.cover.params.glow", min: 0, max: 1 }, { path: "layers.room.params.brightness", min: 0.05, max: 0.55 }] },
    { label: "Beats with the bass", targets: [{ path: "layers.cover.params.pulse", min: 0, max: 1 }] },
    { label: "Title and artists", targets: [{ path: "layers.song.visible" }] },
  ],
});
