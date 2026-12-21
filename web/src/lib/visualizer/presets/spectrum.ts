import { definePreset, move } from "./define";

export default definePreset({
  name: "Spectrum",
  description: "One bar for each range of frequencies, low notes on the left, high ones on the right, over a soft glow.",
  category: "spectrum",
  tags: ["bars", "classic"],
  palette: { colors: ["#2dd4f0", "#5b7cfa", "#b45cf0", "#ff6aa9"], background: "#080a14", text: "#f3f5ff" },
  layers: [
    { id: "ground", type: "gradient", params: { shape: "linear", angle: 270, brightness: 0.3, spread: 0.16, speed: 0.2, colors: [{ at: 0, color: "palette:bg" }, { at: 1, color: "palette:1" }] } },
    {
      id: "bars",
      type: "spectrum",
      transform: { y: 0.12, scale: 0.92 },
      params: { bars: 72, gap: 0.34, height: 0.72, colors: [{ at: 0, color: "palette:0" }, { at: 0.35, color: "palette:1" }, { at: 0.7, color: "palette:2" }, { at: 1, color: "palette:3" }] },
    },
  ],
  effects: [{ type: "bloom", params: { amount: 0.55, threshold: 0.35, radius: 0.6 } }],
  mappings: [move("bass", "layers.ground.params.brightness", 0.2, 0.5, { attack: 90, release: 600 })],
  controls: [
    { label: "Bars", targets: [{ path: "layers.bars.params.bars", min: 16, max: 160 }] },
    { label: "Space between them", targets: [{ path: "layers.bars.params.gap", min: 0, max: 0.8 }] },
    { label: "Rounded ends", targets: [{ path: "layers.bars.params.rounding", min: 0, max: 1 }] },
    { label: "They stand", targets: [{ path: "layers.bars.params.base" }] },
    { label: "Glow", targets: [{ path: "effects.0.amount", min: 0, max: 1.2 }] },
  ],
});
