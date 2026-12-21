import { definePreset } from "./define";

export default definePreset({
  name: "Karaoke",
  description: "The words, large and in time, two lines at once so there is time to read ahead. Dots count the seconds until singing starts again. Songs without lyrics show their title.",
  category: "lyrics",
  tags: ["lyrics", "sing along", "party"],
  palette: { source: "artwork", colors: ["#ffd166", "#ef476f", "#06d6a0", "#118ab2"], background: "#0b0a14", text: "#ffffff" },
  layers: [
    { id: "backdrop", type: "backdrop", params: { blur: 0.9, brightness: 0.3, flow: 0.7, drift: 0.5, vignette: 0.5, react: 0.4 } },
    { id: "words", type: "lyrics", params: { style: "karaoke", place: "center", size: 0.115, dim: 0.62, highlight: "palette:0", glow: 0.35, shadow: 0.55 } },
    { id: "song", type: "track-info", params: { place: "top_left", size: 0.042, when: "change", stay: 10, cover: true } },
  ],
  controls: [
    { label: "Lyrics as", targets: [{ path: "layers.words.params.style" }] },
    { label: "Size", targets: [{ path: "layers.words.params.size", min: 0.06, max: 0.18 }] },
    { label: "Color of what’s sung", targets: [{ path: "layers.words.params.highlight" }] },
    { label: "Lines to come", targets: [{ path: "layers.words.params.dim", min: 0.25, max: 1 }] },
    { label: "Background", targets: [{ path: "layers.backdrop.params.brightness", min: 0, max: 0.6 }] },
    { label: "Later", targets: [{ path: "layers.words.params.offset", min: -2, max: 2 }] },
  ],
});
