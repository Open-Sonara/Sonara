import { definePreset, move } from "./define";

export default definePreset({
  name: "Pulse",
  description: "A shape of light in the middle, rings that turn slowly around it, and circles that spread out on the beat. The bass makes it larger, the middle turns it round.",
  category: "geometry",
  tags: ["minimal", "rhythm", "glow"],
  motion: "medium",
  palette: { colors: ["#ff5c8a", "#ffb35c", "#5cd6ff", "#a184ff"], background: "#07060c", text: "#f4f0ff" },
  layers: [
    {
      id: "rings",
      type: "shapes",
      params: {
        shape: "polygon",
        sides: 6,
        repeat: "rings",
        copies: 9,
        size: 0.5,
        radius: 1.5,
        twist: 5,
        turn: 2,
        wave: 0.08,
        wave_speed: 0.25,
        line: 0.2,
        glow: 0.2,
        brightness: 0.35,
        colors: [
          { at: 0, color: "palette:2" },
          { at: 1, color: "palette:3" },
        ],
      },
    },
    {
      id: "ripples",
      type: "shapes",
      params: { shape: "circle", repeat: "ripples", every: 2, life: 2.8, size: 0.3, radius: 1.5, line: 0.45, glow: 0.4, brightness: 0.8, colors: [{ at: 0, color: "palette:0" }, { at: 0.5, color: "palette:1" }, { at: 1, color: "palette:3" }] },
    },
    {
      id: "core",
      type: "shapes",
      params: { shape: "polygon", sides: 3, morph_to: "circle", morph: 0.25, size: 0.27, turn: 8, line: 1, glow: 0.75, jitter: 0.08, fill: 0.04, colors: [{ at: 0, color: "palette:0" }] },
    },
  ],
  effects: [{ type: "bloom", params: { amount: 0.55, threshold: 0.25, radius: 0.6 } }],
  mappings: [
    move("bass", "layers.core.params.size", 1, 1.3, { mode: "multiply", attack: 70, release: 380 }),
    move("mid", "layers.core.params.morph", 0.1, 0.9, { attack: 300, release: 1200 }),
    move("treble", "layers.core.params.jitter", 0.04, 0.3, { attack: 60, release: 300 }),
    move("energy", "layers.rings.params.brightness", 0.3, 0.6, { attack: 500, release: 1500 }),
    move("bass", "layers.rings.params.wave", 0.05, 0.3, { attack: 150, release: 700 }),
  ],
  controls: [
    { label: "Shape", targets: [{ path: "layers.core.params.shape" }] },
    { label: "Corners", targets: [{ path: "layers.core.params.sides" }, { path: "layers.rings.params.sides" }] },
    { label: "Circles on beats", targets: [{ path: "layers.ripples.params.on_beat" }] },
    { label: "Rings", targets: [{ path: "layers.rings.params.copies", min: 1, max: 30 }] },
    { label: "Glow", targets: [{ path: "effects.0.amount", min: 0, max: 1.2 }] },
  ],
});
