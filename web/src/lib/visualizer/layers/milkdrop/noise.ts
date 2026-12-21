/** MilkDrop's noise textures: chance at every texel, or smooth between points further apart. The same on every device. */
import type { GlTexture } from "../../render/gl/targets";
import type { GlScope } from "../../render/gl/scope";

/** Side in texels, and how many texels lie between two random points. */
const KINDS: Record<string, { size: number; zoom: number; dim: 2 | 3 }> = {
  noise_lq: { size: 256, zoom: 1, dim: 2 },
  noise_lq_lite: { size: 32, zoom: 1, dim: 2 },
  noise_mq: { size: 256, zoom: 4, dim: 2 },
  noise_hq: { size: 256, zoom: 8, dim: 2 },
  noisevol_lq: { size: 32, zoom: 1, dim: 3 },
  noisevol_hq: { size: 32, zoom: 4, dim: 3 },
};
export const isNoise = (name: string): boolean => Object.hasOwn(KINDS, name);
export const noiseSize = (name: string): number => KINDS[name].size;

const made = new Map<string, Uint8Array>();

/** Four independent values per texel. */
export function noiseData(name: string): Uint8Array {
  const had = made.get(name);
  if (had) return had;
  const { size, zoom, dim } = KINDS[name];
  const few = size / zoom;
  const count = few ** dim * 4;
  let points = new Float32Array(count);
  let x = 0x1d872b41 ^ (zoom * 7919 + size + dim);
  for (let i = 0; i < count; i += 1) {
    x ^= x << 13;
    x ^= x >>> 17;
    x ^= x << 5;
    points[i] = (x >>> 0) / 4294967296;
  }
  if (zoom > 1) {
    // One direction after the other, along a smooth curve through four neighbors.
    let sides = [few, few, dim === 3 ? few : 1];
    for (let axis = 0; axis < dim; axis += 1) {
      const next = [...sides];
      next[axis] = size;
      points = stretched(points, sides, next, axis, zoom);
      sides = next;
    }
  }
  const out = new Uint8Array(points.length);
  for (let i = 0; i < out.length; i += 1) out[i] = Math.max(0, Math.min(255, Math.round(points[i] * 255)));
  made.set(name, out);
  return out;
}

function stretched(from: Float32Array, sides: number[], next: number[], axis: number, zoom: number): Float32Array<ArrayBuffer> {
  const out = new Float32Array(next[0] * next[1] * next[2] * 4);
  const strides = [4, sides[0] * 4, sides[0] * sides[1] * 4];
  const n = sides[axis];
  const at = [0, 0, 0];
  let to = 0;
  for (at[2] = 0; at[2] < next[2]; at[2] += 1)
    for (at[1] = 0; at[1] < next[1]; at[1] += 1)
      for (at[0] = 0; at[0] < next[0]; at[0] += 1) {
        const i = Math.floor(at[axis] / zoom);
        const t = (at[axis] % zoom) / zoom;
        let base = 0;
        for (let k = 0; k < 3; k += 1) if (k !== axis) base += at[k] * strides[k];
        const p = (k: number) => base + ((i + k + n) % n) * strides[axis];
        const [a, b, c, d] = [p(-1), p(0), p(1), p(2)];
        for (let channel = 0; channel < 4; channel += 1) {
          const v0 = from[a + channel];
          const v1 = from[b + channel];
          const v2 = from[c + channel];
          const v3 = from[d + channel];
          out[to] = v1 + 0.5 * t * (v2 - v0 + t * (2 * v0 - 5 * v1 + 4 * v2 - v3 + t * (3 * (v1 - v2) + v3 - v0)));
          to += 1;
        }
      }
  return out;
}

/** A noise as a texture; freed with the scope. */
export function noiseTexture(scope: GlScope, name: string): GlTexture {
  const { size, dim } = KINDS[name];
  const data = noiseData(name);
  if (dim === 2) return scope.texture({ width: size, height: size, wrap: "repeat" }, data);
  const { gl } = scope;
  const handle = gl.createTexture();
  gl.activeTexture(gl.TEXTURE0 + 15);
  gl.bindTexture(gl.TEXTURE_3D, handle);
  gl.pixelStorei(gl.UNPACK_ALIGNMENT, 1);
  gl.texImage3D(gl.TEXTURE_3D, 0, gl.RGBA8, size, size, size, 0, gl.RGBA, gl.UNSIGNED_BYTE, data);
  gl.texParameteri(gl.TEXTURE_3D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
  gl.texParameteri(gl.TEXTURE_3D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
  gl.bindTexture(gl.TEXTURE_3D, null);
  return scope.keep({ handle, width: size, height: size, format: "rgba8" }, () => gl.deleteTexture(handle));
}
