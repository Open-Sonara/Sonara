/** Where bars stand: in rows, on a wall or around a circle, mirrored or with left and right apart. */
import type { Ground } from "../shared/shapes";
import type { Size } from "../../render/types";

export type LayoutKind = "vertical" | "horizontal" | "circle";
export type Mirror = "none" | "middle" | "edges";
export type Stereo = "mix" | "side" | "mirror" | "opposite";
export type Base = "bottom" | "center" | "top";

/** Which value each place shows. Changes only with the settings, not from frame to frame. */
export interface Order {
  /** Places along the axis. */
  count: number;
  /** Index into the model's values (`bars` for left, then `bars` for right). */
  index: Int16Array;
  /** The same for bars on the other side of the line, or null. */
  other: Int16Array | null;
}

export function arrange(bars: number, mirror: Mirror, stereo: Stereo): Order {
  const up = (channel: number, out: number[]) => {
    for (let i = 0; i < bars; i += 1) out.push(channel * bars + i);
  };
  const down = (channel: number, out: number[]) => {
    for (let i = bars - 1; i >= 0; i -= 1) out.push(channel * bars + i);
  };
  const row = (left: number, right: number, how: Mirror): Int16Array => {
    const out: number[] = [];
    (how === "middle" ? down : up)(left, out);
    (how === "edges" ? down : up)(right, out);
    return Int16Array.from(out);
  };
  const single = (channel: number): Int16Array => {
    if (mirror !== "none") return row(channel, channel, mirror);
    const out: number[] = [];
    up(channel, out);
    return Int16Array.from(out);
  };
  const index = stereo === "side" ? row(0, 1, mirror) : stereo === "mirror" ? row(0, 1, "middle") : single(0);
  return { count: index.length, index, other: stereo === "opposite" ? single(1) : null };
}

/** The place of one bar: its foot, which way it grows, and half its width. Reused for every bar. */
export interface Spot {
  x: number;
  y: number;
  dx: number;
  dy: number;
  /** Px between two places. */
  step: number;
}

export interface Scene {
  ground: Ground;
  /** Px at full level, on one side. */
  full: number;
  closed: boolean;
}

/** Everything that is the same for all bars. `turned`: how far the circle has turned (radians). */
export function groundOf(layout: LayoutKind, base: Base, both: boolean, size: Size, height: number, radius: number, floor: number, out: Ground): void {
  const { width, height: high } = size;
  const middle = both || base === "center";
  if (layout === "circle") {
    const half = Math.min(width, high) / 2;
    const ring = radius * half;
    out.kind = "ring";
    out.cx = width / 2;
    out.cy = high / 2;
    out.radius = out.foot = ring;
    out.way = middle ? 0 : base === "top" ? -1 : 1;
    // Outwards to the edge of the picture, inwards to the center.
    out.full = height * (middle ? Math.min(half - ring, ring) : base === "top" ? ring : half - ring);
    if (middle && out.full < half * 0.12) out.full = height * half * 0.12;
    return;
  }
  const upright = layout === "vertical";
  const long = upright ? high : width;
  out.kind = upright ? "x" : "y";
  out.cx = out.cy = out.radius = 0;
  out.way = middle ? 0 : (base === "bottom") === upright ? -1 : 1;
  out.foot = middle ? long / 2 : base === "bottom" ? (upright ? long - floor : 0) : upright ? 0 : long;
  out.full = middle ? (height * long) / 2 : height * (long - floor);
}

/** `side` 1: the way the picture grows (or outwards), −1: the other side of the line. `at`: 0–1 along the axis. */
export function place(ground: Ground, at: number, side: 1 | -1, size: Size, arc: number, turned: number, out: Spot): void {
  const way = (ground.way === 0 ? 1 : ground.way) * side;
  if (ground.kind === "ring") {
    // The middle of the row is at the top.
    const angle = turned - Math.PI / 2 + (at - 0.5) * arc;
    const cos = Math.cos(angle);
    const sin = Math.sin(angle);
    out.x = ground.cx + cos * ground.radius;
    out.y = ground.cy + sin * ground.radius;
    out.dx = cos * way;
    out.dy = sin * way;
    out.step = arc * ground.radius;
    return;
  }
  if (ground.kind === "x") {
    out.x = at * size.width;
    out.y = ground.foot;
    out.dx = 0;
    // Bars in the middle stand upwards first.
    out.dy = ground.way === 0 ? -way : way;
    out.step = size.width;
    return;
  }
  // Low notes at the bottom.
  out.x = ground.foot;
  out.y = (1 - at) * size.height;
  out.dx = way;
  out.dy = 0;
  out.step = size.height;
}
