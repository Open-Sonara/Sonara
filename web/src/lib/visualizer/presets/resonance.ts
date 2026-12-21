import { definePreset, move } from "./define";

export default definePreset({
  name: "Resonance",
  description: "The sound as a ring that rings: the wave runs around a circle, the frequencies stand around it, and every note that is held draws a ring of its own.",
  category: "circular",
  tags: ["circle", "rings", "calm"],
  palette: { colors: ["#7cf2e0", "#5aa8ff", "#a77bff", "#ff8fc8"], background: "#05060d", text: "#eef4ff" },
  layers: [
    {
      id: "rings",
      type: "spectrogram",
      opacity: 0.5,
      params: { layout: "ring", seconds: 20, radius: 0.5, range: { from: 60, to: 8000 }, contrast: 1.8, brightness: 0.9, floor: 0.35, colors: [{ at: 0, color: "palette:bg" }, { at: 0.45, color: "palette:2" }, { at: 0.8, color: "palette:1" }, { at: 1, color: "palette:0" }] },
    },
    {
      id: "spectrum",
      type: "spectrum",
      transform: { rotation: 180 },
      params: { layout: "circle", mirror: "middle", bars: 120, gap: 0.5, radius: 0.36, height: 0.26, smoothing: 0.04, colors: [{ at: 0, color: "palette:0" }, { at: 0.5, color: "palette:1" }, { at: 1, color: "palette:3" }] },
    },
    {
      id: "wave",
      type: "waveform",
      params: { layout: "circle", radius: 0.27, height: 0.2, thickness: 2.5, glow: 0.7, beam: true, afterglow: 0.55, spin: 1.5, colors: [{ at: 0, color: "palette:0" }, { at: 0.5, color: "palette:text" }, { at: 1, color: "palette:3" }] },
    },
  ],
  effects: [{ type: "bloom", params: { amount: 0.5, threshold: 0.3, radius: 0.7 } }],
  mappings: [
    move("bass", "layers.spectrum.params.radius", 0.35, 0.38, { attack: 120, release: 500 }),
    move("energy", "layers.rings.opacity", 0.4, 0.62, { attack: 300, release: 1500 }),
  ],
  controls: [
    { label: "Rings", targets: [{ path: "layers.rings.opacity", min: 0, max: 1 }] },
    { label: "Afterglow", targets: [{ path: "layers.wave.params.afterglow", min: 0, max: 0.9 }] },
    { label: "Size", targets: [{ path: "layers.spectrum.transform.scale", min: 0.5, max: 1.4 }, { path: "layers.wave.transform.scale", min: 0.5, max: 1.4 }] },
    { label: "Turns", targets: [{ path: "layers.wave.params.spin", min: -12, max: 12 }] },
    { label: "Glow", targets: [{ path: "effects.0.amount", min: 0, max: 1.2 }] },
  ],
});
