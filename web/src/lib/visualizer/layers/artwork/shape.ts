/** The maths of the cover layer: what goes where, how it turns and falls. Pure, both backends use it. */
import type { Region } from "../shared/place";
import { lean } from "../shared/place";

export type Style = "square" | "circle" | "vinyl" | "record" | "cd";

/** How far a record looks out of its sleeve, in halves of the sleeve. */
export const PEEK = 0.78;
/** The tone arm: where it turns, and how long it is, in radii of the record. */
export const PIVOT = { x: 1.24, y: 0.86 };
export const ARM = 1.56;

export interface Layout {
  /** Middle of the cover (or disc) in pixels, and half its side. */
  x: number;
  y: number;
  half: number;
}

/** How wide and high the whole thing is, in halves of the cover, and where the cover's middle is in it. */
export function extent(style: Style, arm: boolean): { width: number; height: number; x: number } {
  if (style === "record") return { width: 1 + PEEK + 0.97, height: 2, x: 1 };
  if (style === "vinyl" && arm) return { width: 1 + PIVOT.x + 0.2, height: 2, x: 1 };
  return { width: 2, height: 2, x: 1 };
}

export function layoutOf(style: Style, arm: boolean, size: number, region: Region, out: Layout): Layout {
  const { width, height, x } = extent(style, arm);
  const room = Math.min(region.width, region.height);
  // As large as a square would be, unless something beside it needs the room.
  const half = Math.min((size * room) / 2, (Math.max(size, 0.9) * region.width) / width);
  out.half = half;
  out.x = lean(region.x, region.width, width * half, region.alignX) + x * half;
  out.y = lean(region.y, region.height, height * half, region.alignY) + (height * half) / 2;
  return out;
}

/**
 * A place on the edge of a square with round corners (1: a circle), from the middle of its lower side (0) to the
 * middle of its upper side (1) over the right. Writes x, y and the direction outwards.
 */
export function edgeAt(t: number, rounding: number, out: Float32Array | number[]): void {
  const straight = 1 - rounding;
  const bend = (Math.PI / 2) * rounding;
  let s = Math.max(0, Math.min(1, t)) * (4 * straight + 2 * bend);
  const set = (x: number, y: number, nx: number, ny: number) => {
    out[0] = x;
    out[1] = y;
    out[2] = nx;
    out[3] = ny;
  };
  if (s <= straight) return set(s, -1, 0, -1);
  s -= straight;
  if (s < bend) {
    const a = s / rounding;
    return set(straight + Math.sin(a) * rounding, -straight - Math.cos(a) * rounding, Math.sin(a), -Math.cos(a));
  }
  s -= bend;
  if (s <= straight * 2) return set(1, s - straight, 1, 0);
  s -= straight * 2;
  if (s < bend) {
    const a = s / rounding;
    return set(straight + Math.cos(a) * rounding, straight + Math.sin(a) * rounding, Math.cos(a), Math.sin(a));
  }
  return set(straight - (s - bend), 1, 0, 1);
}

/** Direction of the tone arm (radians, from its pivot) when the needle is `share` of the way through the song. */
export function armAngle(share: number): number {
  const distance = Math.hypot(PIVOT.x, PIVOT.y);
  const towards = Math.atan2(-PIVOT.y, -PIVOT.x);
  // Beside the record before anything plays, then from the first groove to the last.
  const r = share < 0 ? 1.2 : 0.94 - 0.44 * Math.min(1, share);
  return towards + Math.acos((distance * distance + ARM * ARM - r * r) / (2 * distance * ARM));
}

/** Up at once, down like something that drops: hits stand out and nothing flickers. */
export class Drops {
  readonly levels: Float32Array;
  private readonly speed: Float32Array;
  constructor(
    count: number,
    private readonly seconds: number,
  ) {
    this.levels = new Float32Array(count);
    this.speed = new Float32Array(count);
  }
  step(goal: ArrayLike<number>, dt: number): void {
    const { levels, speed } = this;
    const gravity = 2 / (this.seconds * this.seconds);
    for (let i = 0; i < levels.length; i += 1) {
      speed[i] += gravity * dt;
      const fallen = levels[i] - speed[i] * dt;
      if (fallen <= goal[i]) speed[i] = 0;
      levels[i] = Math.max(goal[i], fallen, 0);
    }
  }
}

const smooth = (t: number) => {
  const x = t <= 0 ? 0 : t >= 1 ? 1 : t;
  return x * x * (3 - 2 * x);
};

/** A record's way at a change: how far it looks out (1 = as always), and how far the sleeve has changed. */
export function sleeveWay(way: number, out: { out: number; change: number }): { out: number; change: number } {
  out.out = way >= 1 ? 1 : 1 - smooth(way / 0.32) + smooth((way - 0.66) / 0.34);
  out.change = Math.max(0, Math.min(1, (way - 0.3) / 0.4));
  return out;
}
