/**
 * Bars and lines as lists of numbers, in pixels with y down. A layer works them out once per frame; shapes-gl.ts and
 * shapes-2d.ts draw the same list, so a picture looks the same with and without a graphics card.
 */

/** Numbers per box: foot x, y · direction x, y · half width · from, to (px along the direction) · radius · color · alpha. */
export const BOX = 10;

/** Rounded bars that stand on a line, on a wall or on a circle. */
export class Boxes {
  data: Float32Array;
  count = 0;

  constructor(capacity = 64) {
    this.data = new Float32Array(capacity * BOX);
  }

  clear(): void {
    this.count = 0;
  }

  /** Makes room; only when the number of bars changes. */
  reserve(capacity: number): void {
    if (this.data.length >= capacity * BOX) return;
    const larger = new Float32Array(capacity * BOX);
    larger.set(this.data);
    this.data = larger;
  }

  /**
   * `radius` negative: only the far end is round. `color`: 0–1 in the gradient, −1 = the accent color.
   * `from` and `to` count from the foot, so a gradient along the height is the same for every bar.
   */
  add(x: number, y: number, dx: number, dy: number, halfWidth: number, from: number, to: number, radius: number, color: number, alpha: number): void {
    const { data } = this;
    let at = this.count * BOX;
    if (at + BOX > data.length) return;
    data[at++] = x;
    data[at++] = y;
    data[at++] = dx;
    data[at++] = dy;
    data[at++] = halfWidth;
    data[at++] = from;
    data[at++] = to;
    data[at++] = radius;
    data[at++] = color;
    data[at] = alpha;
    this.count += 1;
  }
}

/** Numbers per point: x, y · place in the gradient · height 0–1 · alpha. */
export const POINT = 5;

/** A line through points, close enough together that they can be joined straight. */
export class Path {
  data: Float32Array;
  count = 0;

  constructor(capacity = 512) {
    this.data = new Float32Array(capacity * POINT);
  }

  clear(): void {
    this.count = 0;
  }

  reserve(capacity: number): void {
    if (this.data.length < capacity * POINT) this.data = new Float32Array(capacity * POINT);
  }

  add(x: number, y: number, color: number, height = 1, alpha = 1): void {
    const { data } = this;
    const at = this.count * POINT;
    if (at + POINT > data.length) return;
    data[at] = x;
    data[at + 1] = y;
    data[at + 2] = color;
    data[at + 3] = height;
    data[at + 4] = alpha;
    this.count += 1;
  }

  /** The first point again: a ring. */
  close(): void {
    if (this.count < 2) return;
    const { data } = this;
    this.add(data[0], data[1], data[this.count * POINT - POINT + 2], data[3], data[4]);
  }
}

export interface BoxLook {
  /** Px: how long a bar at full level is. For gradients along the height, fading and reflections. */
  full: number;
  /** Colors run along the height instead of from bar to bar. */
  byHeight: boolean;
  /** 0–1: transparent towards the foot. */
  fade: number;
  /** Px of one block and of the gap between two; 0 = solid bars. */
  block: number;
  gap: number;
}

export interface LineLook {
  /** Px. */
  width: number;
  /** Strength (0–1) and reach (px) of the light around it. */
  glow: number;
  reach: number;
  byHeight: boolean;
  alpha: number;
  /** In the accent color instead of the gradient. */
  accent: boolean;
}

/** What bars and lines stand on. For gradients and cuts that are the same for all of them (Canvas 2D). */
export interface Ground {
  /** "x": a horizontal line, "y": a vertical one, "ring": a circle. */
  kind: "x" | "y" | "ring";
  /** Px: y (or x) of the line. */
  foot: number;
  /** Which way is up: 1 = towards larger pixels or outwards, −1 the other way, 0 = both. */
  way: -1 | 0 | 1;
  /** For the ring. */
  cx: number;
  cy: number;
  radius: number;
  /** Px at full level. */
  full: number;
}

/** The mirror image in a floor below a line: only for pictures that stand on one. */
export interface Floor {
  /** Px from the top. */
  y: number;
  /** 0–1. */
  strength: number;
  /** Px until it's gone. */
  depth: number;
}

/** A value between samples, without steps and without dipping below 0 (Catmull–Rom). `closed`: the ends are neighbors. */
export function smoothAt(values: Float32Array, count: number, at: number, closed = false): number {
  const i = Math.floor(at);
  const f = at - i;
  const a = values[wrap(i - 1, count, closed)];
  const b = values[wrap(i, count, closed)];
  const c = values[wrap(i + 1, count, closed)];
  const d = values[wrap(i + 2, count, closed)];
  const y = b + 0.5 * f * (c - a + f * (2 * a - 5 * b + 4 * c - d + f * (3 * (b - c) + d - a)));
  return y > 0 ? y : 0;
}

function wrap(i: number, count: number, closed: boolean): number {
  if (closed) return ((i % count) + count) % count;
  return i < 0 ? 0 : i >= count ? count - 1 : i;
}
