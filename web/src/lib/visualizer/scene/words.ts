/** Choices that several layers with text, covers and pictures share. Data only: spec files import this. */
import { choice, color, integer, number } from "./schema";

/** Where something stands. The halves turn with the picture: side by side when it's wide, one above the other when it's tall. */
export const PLACES = {
  center: "In the middle",
  top: "Top",
  bottom: "Bottom",
  left: "Left",
  right: "Right",
  top_left: "Top left",
  top_right: "Top right",
  bottom_left: "Bottom left",
  bottom_right: "Bottom right",
  start: "First half (left, on tall pictures above)",
  end: "Second half (right, on tall pictures below)",
};
export const place = (fallback: keyof typeof PLACES) => choice("place", "Place", fallback, PLACES);

export const FONTS = { heading: "Headings of the theme", body: "Text of the theme", sans: "Sans serif", serif: "Serif", rounded: "Rounded", mono: "Typewriter" };
export const font = (fallback: keyof typeof FONTS) => choice("font", "Font", fallback, FONTS);
export const weight = (fallback: number) => integer("weight", "Weight", fallback, 100, 900, { step: 100, advanced: true });
export const ink = (key = "color", label = "Color", fallback = "palette:text") => color(key, label, fallback);
export const shadow = (fallback = 0.5) => number("shadow", "Shadow", fallback, 0, 1, { advanced: true });
export const plate = (fallback = 0) => number("plate", "Panel behind it", fallback, 0, 1, { flash: 0.1 });
