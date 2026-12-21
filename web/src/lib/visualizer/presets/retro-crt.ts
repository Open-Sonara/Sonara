import { definePreset } from "./define";

export default definePreset({
  name: "Retro CRT",
  description: "A green wave on an old measuring screen behind curved glass, with the light it leaves behind and a row of level lamps below.",
  category: "retro",
  tags: ["retro", "green", "wave"],
  palette: { colors: ["#5dff9a", "#b6ffcf", "#1f9e57"], background: "#020803", text: "#c8ffd9" },
  layers: [
    {
      id: "trace",
      type: "waveform",
      transform: { y: 0.12 },
      params: { height: 0.5, thickness: 3.5, glow: 0.8, beam: true, afterglow: 0.6, grid: 0.45, smooth: 0.25, colors: [{ at: 0, color: "palette:0" }, { at: 0.5, color: "palette:1" }, { at: 1, color: "palette:0" }] },
    },
    {
      id: "lamps",
      type: "spectrum",
      opacity: 0.85,
      transform: { y: -0.06, scale: 0.86 },
      params: { style: "blocks", bars: 32, blocks: 10, unlit: 0.12, gap: 0.3, height: 0.2, rounding: 0.2, colors: [{ at: 0, color: "palette:2" }, { at: 1, color: "palette:0" }], color_by: "height" },
    },
  ],
  effects: [
    { type: "bloom", params: { amount: 0.6, threshold: 0.25, radius: 0.6 } },
    { type: "crt", params: { curve: 0.3, lines: 0.45, rows: 240, mask: 0.3, bleed: 0.35, edges: 0.35 } },
  ],
  controls: [
    { label: "Afterglow", targets: [{ path: "layers.trace.params.afterglow", min: 0, max: 0.9 }] },
    { label: "Grid", targets: [{ path: "layers.trace.params.grid", min: 0, max: 1 }] },
    { label: "Level lamps", targets: [{ path: "layers.lamps.opacity", min: 0, max: 1 }] },
    { label: "Glow", targets: [{ path: "effects.0.amount", min: 0, max: 1.2 }] },
    { label: "Tube", targets: [{ path: "effects.1.curve", min: 0, max: 0.6 }, { path: "effects.1.lines", min: 0, max: 0.8 }, { path: "effects.1.mask", min: 0, max: 0.6 }] },
  ],
});
