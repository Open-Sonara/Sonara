/**
 * Lines, dots, borders and shapes of a frame as triangles in one array, so a preset with a thousand shapes is still a
 * few draw calls. Positions are −1…1 with y up, the way MilkDrop's equations mean them after their conversion.
 */

/** x, y, u, v, r, g, b, a, kind */
export const STRIDE = 9;
export const FILL = 0;
/** Soft across its width: u is the distance from the middle in pixels, v half the line's width. */
export const LINE = 1;
/** Colored by the previous picture at u, v. */
export const TEXTURED = 2;

/** More than this in one frame is left out. */
export const MOST_VERTICES = 240_000;
/** Beyond the edge of any picture; keeps the maths of far away points sane. */
const FAR = 50;

export interface Batch {
  additive: boolean;
  first: number;
  count: number;
}

const near = (x: number): number => (x > -FAR ? (x < FAR ? x : FAR) : -FAR);

export class Geometry {
  data = new Float32Array(STRIDE * 8192);
  /** Vertices so far. */
  count = 0;
  batches = 0;
  private readonly pool: Batch[] = [];
  private r = 1;
  private g = 1;
  private b = 1;
  private a = 1;
  private fresh = true;
  private readonly normals = new Float32Array(2 * 2048);

  reset(): void {
    this.count = 0;
    this.batches = 0;
    this.fresh = true;
  }
  batch(i: number): Batch {
    return this.pool[i];
  }

  /** What follows is drawn like this. */
  start(additive: boolean): void {
    const last = this.batches > 0 ? this.pool[this.batches - 1] : null;
    if (last && !this.fresh && last.additive === additive) return;
    this.fresh = false;
    let next = this.pool[this.batches];
    if (!next) this.pool.push((next = { additive, first: 0, count: 0 }));
    next.additive = additive;
    next.first = this.count;
    next.count = 0;
    this.batches += 1;
  }
  /** Something else is drawn between what was added so far and what follows. Returns how many batches there are. */
  split(): number {
    this.fresh = true;
    return this.batches;
  }

  color(r: number, g: number, b: number, a: number): void {
    this.r = r;
    this.g = g;
    this.b = b;
    this.a = a;
  }

  /** Room for `vertices` more, or false. */
  room(vertices: number): boolean {
    const need = (this.count + vertices) * STRIDE;
    if (need <= this.data.length) return true;
    if (this.count + vertices > MOST_VERTICES) return false;
    const bigger = new Float32Array(Math.min(MOST_VERTICES * STRIDE, Math.max(need, this.data.length * 2)));
    bigger.set(this.data.subarray(0, this.count * STRIDE));
    this.data = bigger;
    return true;
  }

  vertex(x: number, y: number, u: number, v: number, kind: number): void {
    const { data } = this;
    const at = this.count * STRIDE;
    data[at] = near(x);
    data[at + 1] = near(y);
    data[at + 2] = u;
    data[at + 3] = v;
    data[at + 4] = this.r;
    data[at + 5] = this.g;
    data[at + 6] = this.b;
    data[at + 7] = this.a;
    data[at + 8] = kind;
    this.count += 1;
    this.pool[this.batches - 1].count += 1;
  }

  /** A square dot of `size` pixels. */
  dot(x: number, y: number, size: number, width: number, height: number): void {
    if (!this.room(6)) return;
    const w = size / width;
    const h = size / height;
    this.rectangle(x - w, y - h, x + w, y + h);
  }

  rectangle(x0: number, y0: number, x1: number, y1: number): void {
    if (!this.room(6)) return;
    this.vertex(x0, y0, 0, 0, FILL);
    this.vertex(x1, y0, 0, 0, FILL);
    this.vertex(x1, y1, 0, 0, FILL);
    this.vertex(x0, y0, 0, 0, FILL);
    this.vertex(x1, y1, 0, 0, FILL);
    this.vertex(x0, y1, 0, 0, FILL);
  }

  /**
   * A line through points, `size` pixels wide, with soft edges and joined corners: where two pieces overlap, a half
   * transparent line would show knots. `colors` (r, g, b, a per point) is optional.
   */
  line(xs: Float32Array, ys: Float32Array, count: number, closed: boolean, size: number, width: number, height: number, colors: Float32Array | null = null): void {
    if (count < 2) return;
    const pieces = closed ? count : count - 1;
    if (!this.room(pieces * 6)) return;
    const { normals } = this;
    const px = width / 2;
    const py = height / 2;
    const core = size / 2;
    const half = core + 0.75;
    for (let i = 0; i < count; i += 1) {
      const before = i > 0 ? i - 1 : closed ? count - 1 : 0;
      const after = i < count - 1 ? i + 1 : closed ? 0 : count - 1;
      const x = near(xs[i]);
      const y = near(ys[i]);
      let ax = (x - near(xs[before])) * px;
      let ay = (y - near(ys[before])) * py;
      let bx = (near(xs[after]) - x) * px;
      let by = (near(ys[after]) - y) * py;
      const la = Math.sqrt(ax * ax + ay * ay);
      const lb = Math.sqrt(bx * bx + by * by);
      if (la > 1e-4) {
        ax /= la;
        ay /= la;
      }
      if (lb > 1e-4) {
        bx /= lb;
        by /= lb;
      }
      if (la <= 1e-4) {
        ax = bx;
        ay = by;
      } else if (lb <= 1e-4) {
        bx = ax;
        by = ay;
      }
      // The normal in the middle of both pieces, longer the sharper the corner (but not without end).
      let nx = -(ay + by);
      let ny = ax + bx;
      const ln = Math.sqrt(nx * nx + ny * ny);
      if (ln < 1e-3) {
        nx = -ay;
        ny = ax;
      } else {
        nx /= ln;
        ny /= ln;
      }
      const reach = Math.max(0.4, Math.abs(nx * -ay + ny * ax));
      normals[i * 2] = nx / reach / px;
      normals[i * 2 + 1] = ny / reach / py;
    }
    for (let i = 0; i < pieces; i += 1) {
      const j = i + 1 < count ? i + 1 : 0;
      const x0 = near(xs[i]);
      const y0 = near(ys[i]);
      const x1 = near(xs[j]);
      const y1 = near(ys[j]);
      const ax = normals[i * 2] * half;
      const ay = normals[i * 2 + 1] * half;
      const bx = normals[j * 2] * half;
      const by = normals[j * 2 + 1] * half;
      if (colors) this.color(colors[i * 4], colors[i * 4 + 1], colors[i * 4 + 2], colors[i * 4 + 3]);
      this.vertex(x0 + ax, y0 + ay, half, core, LINE);
      this.vertex(x0 - ax, y0 - ay, -half, core, LINE);
      if (colors) this.color(colors[j * 4], colors[j * 4 + 1], colors[j * 4 + 2], colors[j * 4 + 3]);
      this.vertex(x1 + bx, y1 + by, half, core, LINE);
      this.vertex(x1 + bx, y1 + by, half, core, LINE);
      this.vertex(x1 - bx, y1 - by, -half, core, LINE);
      if (colors) this.color(colors[i * 4], colors[i * 4 + 1], colors[i * 4 + 2], colors[i * 4 + 3]);
      this.vertex(x0 - ax, y0 - ay, -half, core, LINE);
    }
  }
}
