/** The land's shape, for both versions: what the music left in each row, and the height of any point. */
import { History, HISTORY_GLSL } from "../../render/gl3d/history";

export { History };

/** World units the grid reaches ahead, and across. */
export const DEPTH = 110;
export const WIDTH = 160;
/** Half the width of the valley in which the music shows; mountains outside. */
export const VALLEY = 7;

/** The same shape in GLSL. */
export const LAND_GLSL = `${HISTORY_GLSL}
uniform vec4 uGrid;
uniform vec4 uLand;
float landHeight(vec2 p) {
  float row = p.y / uGrid.w;
  float side = abs(p.x) / ${VALLEY.toFixed(1)};
  float hills = fbm(p * 0.045 + 13.7);
  float rise = smoothstep(0.7, 2.6, side);
  float bass = heard(0.06, row);
  float mountains = pow(hills, 1.8) * 20.0 * uLand.y * rise * (1.0 + uLand.z * (bass - 0.3) * 0.9);
  float valley = 1.0 - smoothstep(0.85, 1.3, side);
  // Low sounds at the foot of the mountains, high ones in the middle.
  float ridge = heard(1.0 - side, row) * 3.0 * uLand.z * valley;
  float ground = (noise(p * 0.19) - 0.5) * 0.6;
  return ground + mountains + ridge;
}
`;

const part = (x: number) => x - Math.floor(x);
const hash = (x: number, y: number) => part(Math.sin(x * 127.1 + y * 311.7) * 43758.5453);
function noise(x: number, y: number): number {
  const ix = Math.floor(x);
  const iy = Math.floor(y);
  const fx = x - ix;
  const fy = y - iy;
  const ux = fx * fx * (3 - 2 * fx);
  const uy = fy * fy * (3 - 2 * fy);
  const a = hash(ix, iy);
  const b = hash(ix + 1, iy);
  const c = hash(ix, iy + 1);
  const d = hash(ix + 1, iy + 1);
  return a + (b - a) * ux + (c - a) * uy + (a - b - c + d) * ux * uy;
}
function fbm(x: number, y: number): number {
  let sum = 0;
  let amp = 0.5;
  for (let i = 0; i < 4; i += 1) {
    sum += amp * noise(x, y);
    const nx = 1.6 * x - 1.2 * y + 17.3;
    y = 1.2 * x + 1.6 * y + 17.3;
    x = nx;
    amp *= 0.5;
  }
  return sum / 0.9375;
}

/** Height at x (across) and w (along the land) for the Canvas 2D version; close to the shader's, not the same. */
export function landShape(x: number, w: number, step: number, mountains: number, music: number, history: History): number {
  const row = w / step;
  const side = Math.abs(x) / VALLEY;
  const hills = fbm(x * 0.045 + 13.7, w * 0.045 + 13.7);
  const t = Math.max(0, Math.min(1, (side - 0.7) / 1.9));
  const rise = t * t * (3 - 2 * t);
  const bass = history.at(0.06, row);
  const high = Math.pow(hills, 1.8) * 20 * mountains * rise * (1 + music * (bass - 0.3) * 0.9);
  const v = Math.max(0, Math.min(1, (side - 0.85) / 0.45));
  const valley = 1 - v * v * (3 - 2 * v);
  const ridge = history.at(1 - Math.min(1, side), row) * 3 * music * valley;
  return (noise(x * 0.19, w * 0.19) - 0.5) * 0.6 + high + ridge;
}
