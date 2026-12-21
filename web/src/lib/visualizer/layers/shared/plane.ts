/** A flat thing in space, seen through a camera that stands still in front of the picture. */

export interface PlaneAt {
  /** Its middle, in halves of the picture's height from the center: x to the right, y up, z towards the viewer. */
  x: number;
  y: number;
  z: number;
  /** Degrees: turned to its side, tipped backwards, turned like a wheel. */
  yaw: number;
  pitch: number;
  roll: number;
  scale: number;
}

/** How far away the camera stands, in the same units. What lies at z = 0 is drawn as large as it is. */
export const CAMERA = 3.4;

/** From places on the plane (in the same units, times `scale`) to clip space, column by column. */
export function planeMatrix(out: Float32Array, at: PlaneAt, aspect: number): Float32Array {
  const rad = Math.PI / 180;
  const cy = Math.cos(at.yaw * rad);
  const sy = Math.sin(at.yaw * rad);
  const cx = Math.cos(at.pitch * rad);
  const sx = Math.sin(at.pitch * rad);
  const cz = Math.cos(at.roll * rad);
  const sz = Math.sin(at.roll * rad);
  const s = at.scale;
  // Around z, then x, then y.
  column(out, 0, (cy * cz + sy * sx * sz) * s, cx * sz * s, (-sy * cz + cy * sx * sz) * s, 0, aspect);
  column(out, 4, (-cy * sz + sy * sx * cz) * s, cx * cz * s, (sy * sz + cy * sx * cz) * s, 0, aspect);
  column(out, 8, sy * cx * s, -sx * s, cy * cx * s, 0, aspect);
  column(out, 12, at.x, at.y, at.z, 1, aspect);
  return out;
}

function column(out: Float32Array, i: number, x: number, y: number, z: number, one: number, aspect: number): void {
  out[i] = x / aspect;
  out[i + 1] = y;
  out[i + 2] = (-z / CAMERA) * 0.5;
  out[i + 3] = one - z / CAMERA;
}
