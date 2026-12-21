import { definePreset, move } from "./define";

export default definePreset({
  name: "Cinema",
  description: "The song’s music video on a dark wall, its colors on the wall around it and the spectrum along the floor. Songs without a video show their cover instead.",
  category: "video",
  tags: ["video", "cover", "dark"],
  palette: { source: "artwork", colors: ["#6ea8ff", "#8f7bff", "#e07bc7"], background: "#07080c", text: "#f4f5fa" },
  layers: [
    { id: "wall", type: "backdrop", params: { blur: 1, brightness: 0.13, flow: 0.3, drift: 0.2, vignette: 0.9, react: 0.3 } },
    { id: "bars", type: "spectrum", opacity: 0.8, params: { bars: 120, gap: 0.5, height: 0.2, fall: 1.1, colors: [{ at: 0, color: "palette:0" }, { at: 0.5, color: "palette:1" }, { at: 1, color: "palette:2" }] } },
    { id: "video", type: "video", transform: { y: 0.07 }, params: { size: 0.8, rounding: 0.05, around: 0.85, without: "nothing" } },
    { id: "cover", type: "artwork", transform: { y: 0.07 }, params: { when: "no_video", style: "square", size: 0.66, rounding: 0.06, glow: 0.7, tilt: 0.25, pulse: 0.2, change: "flip" } },
    { id: "song", type: "track-info", params: { place: "top_left", size: 0.045, when: "change", stay: 12, album: false } },
    { id: "subtitles", type: "lyrics", visible: false, params: { style: "subtitle", place: "bottom", size: 0.075, plate: 0.6, shadow: 0, without: "nothing" } },
  ],
  mappings: [move("bass", "layers.video.params.around", 0.6, 0.95, { attack: 120, release: 600 })],
  controls: [
    { label: "Size of the video", targets: [{ path: "layers.video.params.size", min: 0.5, max: 1 }, { path: "layers.cover.params.size", min: 0.4, max: 0.9 }] },
    { label: "Spectrum below it", targets: [{ path: "layers.bars.opacity", min: 0, max: 1 }] },
    { label: "Light on the wall", targets: [{ path: "layers.wall.params.brightness", min: 0, max: 0.45 }] },
    { label: "Subtitles", targets: [{ path: "layers.subtitles.visible" }] },
    { label: "Title and artists", targets: [{ path: "layers.song.params.when" }] },
  ],
});
