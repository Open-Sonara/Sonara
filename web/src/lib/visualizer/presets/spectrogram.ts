import { definePreset } from "./define";

export default definePreset({
  name: "Spectrogram",
  description: "Every frequency over the last seconds, low notes at the bottom: drums leave upright lines, voices and instruments leave their harmonics as stripes.",
  category: "spectrogram",
  tags: ["analysis", "history", "heat"],
  palette: { colors: ["#ffd36b", "#f0566a", "#6a2fb0", "#fff6dc"], background: "#05040a", text: "#f6f1ff" },
  layers: [
    // Shows through where it's quiet, and keeps a picture without music from standing still.
    { id: "field", type: "gradient", params: { brightness: 0.22, spread: 0.35, speed: 0.25, colors: [{ at: 0, color: "palette:bg" }, { at: 1, color: "palette:2" }] } },
    {
      id: "history",
      type: "spectrogram",
      params: { labels: true, seconds: 12, contrast: 1.4, tilt: 1.5, sensitivity: -6, colors: [{ at: 0, color: "palette:bg" }, { at: 0.3, color: "palette:2" }, { at: 0.62, color: "palette:1" }, { at: 0.85, color: "palette:0" }, { at: 1, color: "palette:3" }] },
    },
  ],
  controls: [
    { label: "Layout", targets: [{ path: "layers.history.params.layout" }] },
    { label: "Shows the last", targets: [{ path: "layers.history.params.seconds", min: 3, max: 30 }] },
    { label: "Contrast", targets: [{ path: "layers.history.params.contrast", min: 0.5, max: 3 }] },
    { label: "Frequencies on the edge", targets: [{ path: "layers.history.params.labels" }] },
    { label: "Spread", targets: [{ path: "layers.history.params.scale" }] },
  ],
});
