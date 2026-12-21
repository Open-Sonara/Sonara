/** Where things stand in a picture of any shape, in pixels from the top left. */
import type { Insets, Size } from "../../render/types";

export interface Region {
  x: number;
  y: number;
  width: number;
  height: number;
  /** Which edge the content leans on: −1 left / top, 0 middle, 1 right / bottom. */
  alignX: -1 | 0 | 1;
  alignY: -1 | 0 | 1;
}

/** Pictures wider than this put the two halves side by side. */
const WIDE = 1.15;

/**
 * What sizes of text and margins are a share of: the shorter side of a 16:9 picture. Narrow strips get larger text than
 * their shorter side would give, so it stays readable.
 */
export function unitOf(size: Pick<Size, "width" | "height">): number {
  return 0.75 * Math.sqrt(size.width * size.height);
}

export function newRegion(): Region {
  return { x: 0, y: 0, width: 1, height: 1, alignX: 0, alignY: 0 };
}

/** The part of the picture for a place (scene/words.ts), without the edges the page covers. `margin` in pixels. */
export function regionOf(place: string, size: Pick<Size, "width" | "height">, insets: Insets, margin: number, out: Region): Region {
  const { width, height } = size;
  const x = insets.left * width + margin;
  const y = insets.top * height + margin;
  const w = Math.max(1, width - x - insets.right * width - margin);
  const h = Math.max(1, height - y - insets.bottom * height - margin);
  Object.assign(out, { x, y, width: w, height: h, alignX: 0, alignY: 0 });
  if (place === "start" || place === "end") {
    const gap = margin * 0.5;
    if (width / height > WIDE) {
      out.width = Math.max(1, w / 2 - gap);
      if (place === "end") {
        out.x = x + w / 2 + gap;
        out.alignX = -1;
      }
    } else {
      // The cover above gets a little more than its half: titles below need less.
      const first = h * 0.56;
      out.height = Math.max(1, (place === "start" ? first : h - first) - gap);
      if (place === "end") {
        out.y = y + first + gap;
        out.alignY = -1;
      }
    }
    return out;
  }
  if (place.includes("left")) out.alignX = -1;
  else if (place.includes("right")) out.alignX = 1;
  if (place.startsWith("top")) out.alignY = -1;
  else if (place.startsWith("bottom")) out.alignY = 1;
  return out;
}

/** The left (or top) edge of something `length` long in a region that starts at `from` and is `span` long. */
export function lean(from: number, span: number, length: number, align: -1 | 0 | 1): number {
  return from + ((span - length) * (align + 1)) / 2;
}
