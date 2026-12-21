/**
 * Shapes as plain arrays: positions, normals, texture coordinates and triangles (counter-clockwise seen from outside).
 * Made once when a layer starts or its detail changes, never per frame. `gpu.ts` puts them on the graphics card; the
 * Canvas 2D versions of layers read the same arrays.
 */

export interface MeshData {
  positions: Float32Array;
  normals: Float32Array;
  uvs: Float32Array;
  indices: Uint16Array | Uint32Array;
}

/** How many pieces a round thing gets at a quality's `detail3d` (0–1). */
export function segmentsFor(detail: number, min: number, max: number): number {
  const d = Number.isFinite(detail) ? Math.max(0, Math.min(1, detail)) : 0.5;
  return Math.max(3, Math.round(min + (max - min) * d));
}

class Builder {
  readonly p: number[] = [];
  readonly n: number[] = [];
  readonly t: number[] = [];
  readonly i: number[] = [];

  get count(): number {
    return this.p.length / 3;
  }
  vertex(x: number, y: number, z: number, nx: number, ny: number, nz: number, u: number, v: number): number {
    this.p.push(x, y, z);
    this.n.push(nx, ny, nz);
    this.t.push(u, v);
    return this.count - 1;
  }
  triangle(a: number, b: number, c: number): void {
    this.i.push(a, b, c);
  }
  /** a b c d counter-clockwise. */
  quad(a: number, b: number, c: number, d: number): void {
    this.i.push(a, b, c, a, c, d);
  }
  done(): MeshData {
    const big = this.count > 65_535;
    return {
      positions: new Float32Array(this.p),
      normals: new Float32Array(this.n),
      uvs: new Float32Array(this.t),
      indices: big ? new Uint32Array(this.i) : new Uint16Array(this.i),
    };
  }
}

/** A flat grid in x and z around the origin, facing up: `cols` × `rows` cells. */
export function grid(width: number, depth: number, cols: number, rows: number): MeshData {
  const b = new Builder();
  const c = Math.max(1, Math.round(cols));
  const r = Math.max(1, Math.round(rows));
  for (let j = 0; j <= r; j += 1)
    for (let i = 0; i <= c; i += 1) b.vertex((i / c - 0.5) * width, 0, (j / r - 0.5) * depth, 0, 1, 0, i / c, j / r);
  for (let j = 0; j < r; j += 1)
    for (let i = 0; i < c; i += 1) {
      const a = j * (c + 1) + i;
      // Seen from above: +z is toward the viewer.
      b.quad(a + c + 1, a + c + 2, a + 1, a);
    }
  return b.done();
}

/** A box around the origin with a flat normal and its own texture coordinates per face. */
export function box(width: number, height: number, depth: number): MeshData {
  const b = new Builder();
  const x = width / 2;
  const y = height / 2;
  const z = depth / 2;
  // normal, then the face's right and up directions.
  const faces = [
    [0, 0, 1, 1, 0, 0, 0, 1, 0],
    [0, 0, -1, -1, 0, 0, 0, 1, 0],
    [1, 0, 0, 0, 0, -1, 0, 1, 0],
    [-1, 0, 0, 0, 0, 1, 0, 1, 0],
    [0, 1, 0, 1, 0, 0, 0, 0, -1],
    [0, -1, 0, 1, 0, 0, 0, 0, 1],
  ];
  for (const [nx, ny, nz, rx, ry, rz, ux, uy, uz] of faces) {
    const corner = (s: number, t: number) => b.vertex((nx + rx * s + ux * t) * x, (ny + ry * s + uy * t) * y, (nz + rz * s + uz * t) * z, nx, ny, nz, (s + 1) / 2, (t + 1) / 2);
    b.quad(corner(-1, -1), corner(1, -1), corner(1, 1), corner(-1, 1));
  }
  return b.done();
}

/** A sphere: `segments` around, `rings` from pole to pole. */
export function sphere(radius: number, segments: number, rings: number): MeshData {
  const b = new Builder();
  const s = Math.max(3, Math.round(segments));
  const r = Math.max(2, Math.round(rings));
  for (let j = 0; j <= r; j += 1) {
    const v = j / r;
    const phi = v * Math.PI;
    for (let i = 0; i <= s; i += 1) {
      const u = i / s;
      const theta = u * Math.PI * 2;
      const nx = Math.sin(phi) * Math.sin(theta);
      const ny = Math.cos(phi);
      const nz = Math.sin(phi) * Math.cos(theta);
      b.vertex(nx * radius, ny * radius, nz * radius, nx, ny, nz, u, 1 - v);
    }
  }
  for (let j = 0; j < r; j += 1)
    for (let i = 0; i < s; i += 1) {
      const a = j * (s + 1) + i;
      b.quad(a, a + s + 1, a + s + 2, a + 1);
    }
  return b.done();
}

/** A ring: `radius` to the middle of the tube, `tube` its thickness, around the y axis. */
export function torus(radius: number, tube: number, segments: number, sides: number): MeshData {
  const b = new Builder();
  const s = Math.max(3, Math.round(segments));
  const k = Math.max(3, Math.round(sides));
  for (let j = 0; j <= s; j += 1) {
    const a = (j / s) * Math.PI * 2;
    const ca = Math.cos(a);
    const sa = Math.sin(a);
    for (let i = 0; i <= k; i += 1) {
      const t = (i / k) * Math.PI * 2;
      const ct = Math.cos(t);
      const st = Math.sin(t);
      const nx = ct * sa;
      const ny = st;
      const nz = ct * ca;
      b.vertex(sa * radius + nx * tube, ny * tube, ca * radius + nz * tube, nx, ny, nz, j / s, i / k);
    }
  }
  for (let j = 0; j < s; j += 1)
    for (let i = 0; i < k; i += 1) {
      const a = j * (k + 1) + i;
      b.quad(a, a + k + 1, a + k + 2, a + 1);
    }
  return b.done();
}

/**
 * A flat outline made thick along z: `outline` as x, y pairs, counter-clockwise, every point visible from the origin
 * (stars, polygons). Front and back are fans from the middle; the sides have flat normals.
 */
export function extrude(outline: readonly number[], depth: number): MeshData {
  const b = new Builder();
  const n = Math.floor(outline.length / 2);
  if (n < 3) return b.done();
  const z = depth / 2;
  let reach = 0;
  for (let i = 0; i < n; i += 1) reach = Math.max(reach, Math.hypot(outline[i * 2], outline[i * 2 + 1]));
  const uv = (v: number) => 0.5 + (v / Math.max(1e-6, reach)) * 0.5;
  for (const side of [1, -1]) {
    const middle = b.vertex(0, 0, z * side, 0, 0, side, 0.5, 0.5);
    const first = b.count;
    for (let i = 0; i < n; i += 1) b.vertex(outline[i * 2], outline[i * 2 + 1], z * side, 0, 0, side, uv(side * outline[i * 2]), uv(outline[i * 2 + 1]));
    for (let i = 0; i < n; i += 1) {
      const a = first + i;
      const c = first + ((i + 1) % n);
      if (side > 0) b.triangle(middle, a, c);
      else b.triangle(middle, c, a);
    }
  }
  for (let i = 0; i < n; i += 1) {
    const x0 = outline[i * 2], y0 = outline[i * 2 + 1];
    const k = (i + 1) % n;
    const x1 = outline[k * 2], y1 = outline[k * 2 + 1];
    const len = Math.hypot(x1 - x0, y1 - y0) || 1;
    const nx = (y1 - y0) / len;
    const ny = -(x1 - x0) / len;
    const u0 = i / n;
    const u1 = (i + 1) / n;
    const a = b.vertex(x0, y0, z, nx, ny, 0, u0, 1);
    const c = b.vertex(x0, y0, -z, nx, ny, 0, u0, 0);
    const d = b.vertex(x1, y1, -z, nx, ny, 0, u1, 0);
    const e = b.vertex(x1, y1, z, nx, ny, 0, u1, 1);
    b.quad(a, c, d, e);
  }
  return b.done();
}

/** Outlines for `extrude`: a regular polygon, or a star when `inner` < 1. */
export function polygon(corners: number, radius: number, inner = 1): number[] {
  const n = Math.max(3, Math.round(corners));
  const out: number[] = [];
  const steps = inner < 1 ? n * 2 : n;
  for (let i = 0; i < steps; i += 1) {
    const a = Math.PI / 2 + (i / steps) * Math.PI * 2;
    const r = inner < 1 && i % 2 === 1 ? radius * inner : radius;
    out.push(Math.cos(a) * r, Math.sin(a) * r);
  }
  return out;
}
