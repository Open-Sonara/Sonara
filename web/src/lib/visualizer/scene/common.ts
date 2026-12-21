/** What every layer, and every scene, can be set to: the parts of the catalog that don't belong to one type. */
import { boolean, choice, color, number } from "./schema";

export const LAYER_PARAMS = [
  boolean("visible", "Show", true, { animatable: true, flash: 0.6 }),
  number("opacity", "Opacity", 1, 0, 1, { flash: 1 }),
] as const;

export const TRANSFORM_PARAMS = [
  number("x", "Sideways", 0, -1.5, 1.5, { help: "0 is the center, 1 the right edge" }),
  number("y", "Up and down", 0, -1.5, 1.5, { help: "0 is the center, 1 the top edge" }),
  number("scale", "Size", 1, 0.05, 4, { unit: "×", flash: 0.3 }),
  number("stretch", "Width against height", 1, 0.25, 4, { unit: "×", advanced: true }),
  number("rotation", "Rotation", 0, -360, 360, { unit: "°", step: 1 }),
] as const;

export const BACKGROUND_PARAMS = [color("color", "Background", "palette:bg", { help: "“Transparent” shows what lies under the picture" })] as const;

export const SCENE_PARAMS = [number("speed", "Speed", 1, 0.1, 3, { unit: "×" })] as const;

export const PALETTE_PARAMS = [
  number("shift", "Turn the colors", 0, 0, 1, { flash: 0.15 }),
  number("speed", "How fast the colors move", 0.3, 0, 1, { animatable: false }),
] as const;

export const CAMERA_PARAMS = [
  choice("mode", "Camera", "still", { still: "Stands still", sway: "Sways", orbit: "Circles", fly: "Flies forward", curve: "Follows a curve", dolly: "Moves in and out" }),
  number("fov", "Field of view", 60, 20, 110, { unit: "°", step: 1 }),
  number("distance", "Distance", 1, 0.2, 5, { unit: "×" }),
  number("height", "Height", 0.2, -1, 2),
  number("turn", "Direction", 0, -180, 180, { unit: "°", step: 1 }),
  number("speed", "Camera speed", 0.5, 0, 2, { unit: "×" }),
  number("shake", "Shake", 0, 0, 1, { help: "Off with reduced motion" }),
  number("sway", "Sway", 0.3, 0, 1),
  number("tilt", "Look up or down", 0, -45, 45, { unit: "°", step: 1 }),
  boolean("look", "Look with the pointer", false),
  number("ease", "Smooth changes", 0.8, 0, 3, { unit: "s", animatable: false }),
] as const;

/** Blend modes: as in CSS and Canvas 2D (`canvas` is the composite operation). */
export const BLENDS = [
  { id: "normal", label: "Normal", canvas: "source-over" },
  { id: "add", label: "Add light", canvas: "lighter" },
  { id: "screen", label: "Screen", canvas: "screen" },
  { id: "multiply", label: "Multiply", canvas: "multiply" },
  { id: "overlay", label: "Overlay", canvas: "overlay" },
  { id: "soft_light", label: "Soft light", canvas: "soft-light" },
  { id: "hard_light", label: "Hard light", canvas: "hard-light" },
  { id: "lighten", label: "Lighten", canvas: "lighten" },
  { id: "darken", label: "Darken", canvas: "darken" },
  { id: "color_dodge", label: "Dodge", canvas: "color-dodge" },
  { id: "difference", label: "Difference", canvas: "difference" },
  { id: "exclusion", label: "Exclusion", canvas: "exclusion" },
] as const;
export type BlendId = (typeof BLENDS)[number]["id"];

export const MASKS = [
  { id: "circle", label: "Circle" },
  { id: "rounded", label: "Rounded rectangle" },
  { id: "gradient", label: "Fading edges" },
  { id: "artwork", label: "The cover" },
  { id: "layer", label: "Another layer" },
] as const;

export const CATEGORIES = [
  { id: "spectrum", label: "Spectrum", description: "Bars and lines of the frequencies" },
  { id: "circular", label: "Circular", description: "The spectrum around a center" },
  { id: "waveform", label: "Waveform", description: "The shape of the sound" },
  { id: "oscilloscope", label: "Oscilloscope", description: "Left against right, as on a scope" },
  { id: "spectrogram", label: "Spectrogram", description: "Frequencies over time" },
  { id: "meters", label: "Meters", description: "Levels, as on a mixing desk" },
  { id: "particles", label: "Particles", description: "Many small lights that move with the music" },
  { id: "geometry", label: "Geometry", description: "Shapes and patterns" },
  { id: "gradient", label: "Color fields", description: "Soft colors without outlines" },
  { id: "abstract", label: "Abstract", description: "Flowing forms" },
  { id: "fractal", label: "Fractals", description: "Patterns that repeat in themselves" },
  { id: "kaleidoscope", label: "Kaleidoscope", description: "Mirrored patterns" },
  { id: "fluid", label: "Fluid", description: "Ink and smoke" },
  { id: "space", label: "3D", description: "Landscapes and objects in space" },
  { id: "tunnel", label: "Tunnel", description: "Flying through" },
  { id: "retro", label: "Retro", description: "Screens and lights of earlier days" },
  { id: "artwork", label: "Cover", description: "The album’s cover in motion" },
  { id: "lyrics", label: "Lyrics", description: "The words, in time" },
  { id: "video", label: "Music video", description: "With the song’s video" },
  { id: "ambient", label: "Ambient", description: "Calm, for the background" },
  { id: "shader", label: "Shaders", description: "Pictures written as code" },
] as const;
