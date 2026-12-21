/** Where the city's streets and towers are, for both versions. Everything follows from a lot's place and the seed. */
import { hash2 as hash } from "../../render/gl3d/math";

/** World units of one lot (a tower and the space around it). */
export const LOT = 6;
/** Half the width of the avenue the camera follows, with its pavements. */
export const AVENUE = 5.5;
/** Every so many lots a street crosses. */
export const CROSS = 5;
/** Lots behind the camera that are still drawn (for sway and orbit). */
export const BEHIND = 3;

export { hash };

export interface Tower {
  x: number;
  z: number;
  width: number;
  depth: number;
  height: number;
  /** 0–1: which band lights its windows, how many are lit, which neon color, whether it has neon. */
  band: number;
  lit: number;
  hue: number;
  neon: boolean;
}

/** The tower on a lot: `column` 1, 2 … away from the avenue, negative on the left; `lot` along it. Height 0 = a street. */
export function towerAt(out: Tower, column: number, lot: number, columns: number, seed: number, height: number): Tower {
  const k = Math.abs(column) - 1;
  const side = Math.sign(column);
  const a = hash(column + seed * 13, lot);
  const b = hash(lot * 1.7 + seed * 7, column * 3.1);
  const c = hash(column * 5.3 + lot * 0.37, seed * 29 + 1.3);
  const cross = ((lot % CROSS) + CROSS) % CROSS === 0;
  out.x = side * (AVENUE + LOT * (k + 0.5));
  out.z = -(lot + 0.5) * LOT;
  out.width = LOT * (0.6 + 0.26 * a);
  out.depth = LOT * (0.6 + 0.26 * b);
  out.height = cross ? 0 : (3 + 27 * Math.pow(c, 1.7)) * (0.35 + 1.3 * height) * (1 - (0.45 * k) / Math.max(1, columns));
  out.band = hash(c * 17, a);
  out.lit = 0.4 + 0.6 * hash(b * 11, c);
  out.hue = hash(a * 3 + b, 5.5);
  out.neon = hash(c + 2.2, b * 9) < 0.45;
  return out;
}

/** The same in GLSL: h = (width, depth, height, band) and g = (lit, hue, neon, x) of the tower at (column, lot). */
export const PLAN_GLSL = `
const float LOT = ${LOT.toFixed(1)};
const float AVENUE = ${AVENUE.toFixed(2)};
float cityHash(float x, float y) { return hash(vec2(x, y)); }
void towerAt(float column, float lot, float columns, float seed, float height, out vec4 h, out vec4 g) {
  float k = abs(column) - 1.0;
  float side = sign(column);
  float a = cityHash(column + seed * 13.0, lot);
  float b = cityHash(lot * 1.7 + seed * 7.0, column * 3.1);
  float c = cityHash(column * 5.3 + lot * 0.37, seed * 29.0 + 1.3);
  float cross = mod(lot, ${CROSS.toFixed(1)}) < 0.5 ? 0.0 : 1.0;
  float tall = cross * (3.0 + 27.0 * pow(c, 1.7)) * (0.35 + 1.3 * height) * (1.0 - 0.45 * k / max(1.0, columns));
  h = vec4(LOT * (0.6 + 0.26 * a), LOT * (0.6 + 0.26 * b), tall, cityHash(c * 17.0, a));
  g = vec4(0.4 + 0.6 * cityHash(b * 11.0, c), cityHash(a * 3.0 + b, 5.5), cityHash(c + 2.2, b * 9.0) < 0.45 ? 1.0 : 0.0, side * (AVENUE + LOT * (k + 0.5)));
}
`;
