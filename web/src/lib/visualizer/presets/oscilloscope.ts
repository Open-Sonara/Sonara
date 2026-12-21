import { definePreset } from "./define";

export default definePreset({
  name: "Oscilloscope",
  description: "The wave of the sound on the glass of an oscilloscope. It stands still where it repeats; left against right draws the figures of the stereo picture.",
  category: "oscilloscope",
  tags: ["wave", "lab", "lines"],
  palette: { colors: ["#4ff3d2", "#9af7ff", "#2f9cff"], background: "#03090c", text: "#e8fbff" },
  layers: [
    {
      id: "scope",
      type: "waveform",
      params: { height: 0.42, thickness: 3, glow: 0.6, beam: true, afterglow: 0.35, grid: 0.6, colors: [{ at: 0, color: "palette:0" }, { at: 0.5, color: "palette:1" }, { at: 1, color: "palette:0" }] },
    },
  ],
  effects: [{ type: "bloom", params: { amount: 0.45, threshold: 0.3, radius: 0.5 } }],
  controls: [
    { label: "Drawn", targets: [{ path: "layers.scope.params.layout" }] },
    { label: "Afterglow", targets: [{ path: "layers.scope.params.afterglow", min: 0, max: 0.9 }] },
    { label: "Shows", targets: [{ path: "layers.scope.params.span", min: 4, max: 42 }] },
    { label: "Grid", targets: [{ path: "layers.scope.params.grid", min: 0, max: 1 }] },
    { label: "Color", targets: [{ path: "layers.scope.params.colors" }] },
  ],
});
