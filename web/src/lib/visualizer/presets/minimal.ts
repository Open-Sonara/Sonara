import { definePreset } from "./define";

export default definePreset({
  name: "Minimal",
  description: "A row of thin lines in one color that breathes with the music. Easy on the eyes and on the device.",
  category: "spectrum",
  tags: ["calm", "simple", "light"],
  palette: { colors: ["#f2f3f7", "#8d93a8"], background: "#0b0c10", text: "#f2f3f7" },
  layers: [
    {
      id: "lines",
      type: "spectrum",
      opacity: 0.92,
      transform: { scale: 0.7 },
      params: { bars: 40, gap: 0.72, height: 0.5, base: "center", fall: 1.1, colors: [{ at: 0, color: "palette:0" }, { at: 1, color: "palette:1" }] },
    },
  ],
  controls: [
    { label: "Lines", targets: [{ path: "layers.lines.params.bars", min: 12, max: 96 }] },
    { label: "Height", targets: [{ path: "layers.lines.params.height", min: 0.15, max: 0.9 }] },
    { label: "Size", targets: [{ path: "layers.lines.transform.scale", min: 0.3, max: 1 }] },
    { label: "Color", targets: [{ path: "layers.lines.params.colors" }] },
  ],
});
