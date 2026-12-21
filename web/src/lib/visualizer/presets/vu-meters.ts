import { definePreset } from "./define";

export default definePreset({
  name: "VU Meters",
  description: "Two lit needle meters, left and right, that move as slowly as real ones, with peak meters beneath them.",
  category: "meters",
  tags: ["meters", "studio", "calm"],
  palette: { colors: ["#ffb347", "#ffd98a", "#e2553a"], background: "#0d0b0a", text: "#f4e8d6" },
  layers: [
    { id: "room", type: "gradient", params: { brightness: 0.2, spread: 0.22, speed: 0.15, colors: [{ at: 0, color: "palette:bg" }, { at: 1, color: "palette:0" }] } },
    { id: "needles", type: "meters", transform: { y: 0.1 }, params: { lamp: 0.85 } },
    {
      id: "peaks",
      type: "meters",
      transform: { y: -0.72, scale: 0.7 },
      params: { kind: "peaks", thickness: 0.018, blocks: 0, unlit: 0.12, colors: [{ at: 0, color: "palette:0" }, { at: 1, color: "palette:1" }], zone: "palette:2" },
    },
  ],
  controls: [
    { label: "0 VU is at", targets: [{ path: "layers.needles.params.reference", min: -24, max: -6 }] },
    { label: "Set to the level of the song", targets: [{ path: "layers.needles.params.auto" }] },
    { label: "Light behind the face", targets: [{ path: "layers.needles.params.lamp", min: 0, max: 1 }] },
    { label: "Face", targets: [{ path: "layers.needles.params.face" }] },
    { label: "Peak meters", targets: [{ path: "layers.peaks.opacity", min: 0, max: 1 }] },
  ],
});
