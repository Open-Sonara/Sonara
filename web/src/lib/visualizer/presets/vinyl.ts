import { definePreset, move } from "./define";

export default definePreset({
  name: "Vinyl",
  description: "The song as a record: the cover is its label, and the tone arm moves inwards as the song goes on. Loud moments put more light on the grooves.",
  category: "artwork",
  tags: ["record", "cover", "calm"],
  palette: { source: "artwork", colors: ["#f2b880", "#c96f4a", "#7d4e57", "#5b6c8f"], background: "#120d10", text: "#fff6ec" },
  layers: [
    { id: "room", type: "backdrop", params: { blur: 0.95, brightness: 0.36, flow: 0.35, drift: 0.3, vignette: 0.75, react: 0.2 } },
    { id: "record", type: "artwork", transform: { x: 0.02 }, params: { style: "vinyl", place: "start", size: 1.04, arm: true, label: 0.4, glow: 0.3, tilt: 0.22, pulse: 0.12, change: "flip" } },
    { id: "song", type: "track-info", params: { place: "end", size: 0.085, progress: true } },
  ],
  mappings: [move("energy", "layers.record.params.shine", 0.65, 1.35, { attack: 180, release: 700 })],
  controls: [
    { label: "The cover as", targets: [{ path: "layers.record.params.style" }] },
    { label: "Turns per minute", targets: [{ path: "layers.record.params.turn", min: 0, max: 60 }] },
    { label: "Tone arm", targets: [{ path: "layers.record.params.arm" }] },
    { label: "Size of the label", targets: [{ path: "layers.record.params.label", min: 0.25, max: 1 }] },
    { label: "Light in the room", targets: [{ path: "layers.room.params.brightness", min: 0.05, max: 0.7 }, { path: "layers.record.params.glow", min: 0, max: 0.7 }] },
    { label: "Title and artists", targets: [{ path: "layers.song.visible" }] },
  ],
});
