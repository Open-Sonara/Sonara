/**
 * 4×4 matrices (column-major, as WebGL takes them) and 3-vectors on Float32Arrays. Every function writes into `out`
 * and returns it, so a frame allocates nothing. World units: y up, the camera looks along −z when it isn't turned.
 */

export type Mat4 = Float32Array;
export type Vec3 = Float32Array;

export const mat4 = (): Mat4 => identity(new Float32Array(16));
export const vec3 = (x = 0, y = 0, z = 0): Vec3 => new Float32Array([x, y, z]);

export function identity(out: Mat4): Mat4 {
  out.fill(0);
  out[0] = out[5] = out[10] = out[15] = 1;
  return out;
}

/** a × b: b is applied first. `out` may be a or b. */
export function multiply(out: Mat4, a: Mat4, b: Mat4): Mat4 {
  const a00 = a[0], a01 = a[1], a02 = a[2], a03 = a[3];
  const a10 = a[4], a11 = a[5], a12 = a[6], a13 = a[7];
  const a20 = a[8], a21 = a[9], a22 = a[10], a23 = a[11];
  const a30 = a[12], a31 = a[13], a32 = a[14], a33 = a[15];
  for (let i = 0; i < 4; i += 1) {
    const b0 = b[i * 4], b1 = b[i * 4 + 1], b2 = b[i * 4 + 2], b3 = b[i * 4 + 3];
    out[i * 4] = a00 * b0 + a10 * b1 + a20 * b2 + a30 * b3;
    out[i * 4 + 1] = a01 * b0 + a11 * b1 + a21 * b2 + a31 * b3;
    out[i * 4 + 2] = a02 * b0 + a12 * b1 + a22 * b2 + a32 * b3;
    out[i * 4 + 3] = a03 * b0 + a13 * b1 + a23 * b2 + a33 * b3;
  }
  return out;
}

/** Perspective with a vertical field of view in degrees; depth −1…1 between near and far. */
export function perspective(out: Mat4, fovDegrees: number, aspect: number, near: number, far: number): Mat4 {
  const f = 1 / Math.tan((fovDegrees * Math.PI) / 360);
  out.fill(0);
  out[0] = f / Math.max(1e-6, aspect);
  out[5] = f;
  out[10] = (far + near) / (near - far);
  out[11] = -1;
  out[14] = (2 * far * near) / (near - far);
  return out;
}

/** A camera at `eye` that looks at `target`; `up` need not be exactly upright. */
export function lookAt(out: Mat4, eye: Vec3, target: Vec3, up: Vec3): Mat4 {
  let zx = eye[0] - target[0], zy = eye[1] - target[1], zz = eye[2] - target[2];
  let len = Math.hypot(zx, zy, zz) || 1;
  zx /= len; zy /= len; zz /= len;
  let xx = up[1] * zz - up[2] * zy, xy = up[2] * zx - up[0] * zz, xz = up[0] * zy - up[1] * zx;
  len = Math.hypot(xx, xy, xz);
  // Looking straight up or down: any side will do.
  if (len < 1e-6) {
    xx = 1;
    xy = xz = 0;
    len = 1;
  }
  xx /= len; xy /= len; xz /= len;
  const yx = zy * xz - zz * xy, yy = zz * xx - zx * xz, yz = zx * xy - zy * xx;
  out[0] = xx; out[1] = yx; out[2] = zx; out[3] = 0;
  out[4] = xy; out[5] = yy; out[6] = zy; out[7] = 0;
  out[8] = xz; out[9] = yz; out[10] = zz; out[11] = 0;
  out[12] = -(xx * eye[0] + xy * eye[1] + xz * eye[2]);
  out[13] = -(yx * eye[0] + yy * eye[1] + yz * eye[2]);
  out[14] = -(zx * eye[0] + zy * eye[1] + zz * eye[2]);
  out[15] = 1;
  return out;
}

/**
 * Place, turn and size in one: scale, then roll (around z), pitch (around x), yaw (around y), then move. Angles in
 * radians; yaw turns from −z toward +x.
 */
export function compose(out: Mat4, x: number, y: number, z: number, yaw: number, pitch: number, roll: number, sx: number, sy = sx, sz = sx): Mat4 {
  const cy = Math.cos(yaw), sny = Math.sin(-yaw);
  const cp = Math.cos(pitch), sp = Math.sin(pitch);
  const cr = Math.cos(roll), sr = Math.sin(roll);
  // R = Ry · Rx · Rz
  const r00 = cy * cr + sny * sp * sr, r01 = cp * sr, r02 = -sny * cr + cy * sp * sr;
  const r10 = -cy * sr + sny * sp * cr, r11 = cp * cr, r12 = sny * sr + cy * sp * cr;
  const r20 = sny * cp, r21 = -sp, r22 = cy * cp;
  out[0] = r00 * sx; out[1] = r01 * sx; out[2] = r02 * sx; out[3] = 0;
  out[4] = r10 * sy; out[5] = r11 * sy; out[6] = r12 * sy; out[7] = 0;
  out[8] = r20 * sz; out[9] = r21 * sz; out[10] = r22 * sz; out[11] = 0;
  out[12] = x; out[13] = y; out[14] = z; out[15] = 1;
  return out;
}

/**
 * A point through a matrix with perspective: writes x, y in clip space (−1…1), z the depth and returns w (≤ 0 = behind
 * the camera, then out isn't meaningful).
 */
export function project(out: Float32Array, m: Mat4, x: number, y: number, z: number): number {
  const w = m[3] * x + m[7] * y + m[11] * z + m[15];
  const k = w > 1e-6 ? 1 / w : 0;
  out[0] = (m[0] * x + m[4] * y + m[8] * z + m[12]) * k;
  out[1] = (m[1] * x + m[5] * y + m[9] * z + m[13]) * k;
  out[2] = (m[2] * x + m[6] * y + m[10] * z + m[14]) * k;
  return w;
}

export function set3(out: Vec3, x: number, y: number, z: number): Vec3 {
  out[0] = x;
  out[1] = y;
  out[2] = z;
  return out;
}

export function normalize3(out: Vec3, v: Vec3): Vec3 {
  const len = Math.hypot(v[0], v[1], v[2]) || 1;
  return set3(out, v[0] / len, v[1] / len, v[2] / len);
}

/** Moves `current` toward `goal` by a share of the way: the same easing for every frame rate. */
export function approach(current: number, goal: number, dt: number, seconds: number): number {
  if (seconds <= 0 || !Number.isFinite(current)) return goal;
  return current + (goal - current) * (1 - Math.exp(-dt / (seconds / 3)));
}

/** A memo for `renew`: differs from anything at first. */
export const memo = (): Float64Array => new Float64Array(4).fill(Number.NaN);

/** Whether any value differs from what `held` holds, which then holds them: a cache check that makes no key. */
export function renew(held: Float64Array, a: number, b: number, c = 0, d = 0): boolean {
  if (held[0] === a && held[1] === b && held[2] === c && held[3] === d) return false;
  held[0] = a;
  held[1] = b;
  held[2] = c;
  held[3] = d;
  return true;
}

/** Smooth noise of one value, −1…1, for sway and shake: sums of sines at unrelated rates never repeat visibly. */
export function drift(t: number, seed: number): number {
  return (Math.sin(t * 0.73 + seed * 6.1) * 0.5 + Math.sin(t * 1.37 + seed * 2.3) * 0.3 + Math.sin(t * 2.11 + seed * 4.7) * 0.2);
}

const part = (x: number) => x - Math.floor(x);
/** The engine's GLSL `hash(vec2)`, 0–1: no sine, so it stays even for large inputs. */
export function hash2(x: number, y: number): number {
  let a = part(x * 0.1031);
  let b = part(y * 0.1031);
  let c = a;
  const d = a * (b + 33.33) + b * (c + 33.33) + c * (a + 33.33);
  a += d;
  b += d;
  c += d;
  return part((a + b) * c);
}
