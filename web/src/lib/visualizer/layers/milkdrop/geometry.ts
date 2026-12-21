/**
 * Lines, dots, borders and shapes of a frame as triangles in one array, so a preset with a thousand shapes is still a
 * few draw calls. Positions are −1…1 with y up, the way MilkDrop's equations mean them after their conversion.
 *
 * What runs for every point or piece takes its numbers from arrays and writes them into `data` itself: a number given
 * to a function that isn't inlined is wrapped into an object, and that would be garbage in every frame.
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
/** The two triangles of a piece of line: which end of it, and which side. */
const CORNER_END = [0, 0, 1, 1, 1, 0];
const CORNER_SIDE = [1, -1, 1, 1, -1, -1];
/** The two triangles of a square: −1 or 1 across and up. */
const SQUARE_X = [-1, 1, 1, -1, 1, -1];
const SQUARE_Y = [-1, -1, 1, -1, 1, 1];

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
  /** For thin lines, then for thick ones: half the picture in pixels, half a line's core and its half width, a dot's half size. */
  private readonly sizes = new Float64Array(12);
  /** 0 for thin lines, 6 for thick ones. */
  private pen = 0;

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

  /** How wide thin and thick lines and dots are, in pixels of a picture of `width` × `height`. */
  pens(thin: number, thick: number, width: number, height: number): void {
    const { sizes } = this;
    for (let k = 0; k < 2; k += 1) {
      const size = k === 0 ? thin : thick;
      const at = k * 6;
      sizes[at] = width / 2;
      sizes[at + 1] = height / 2;
      sizes[at + 2] = size / 2;
      sizes[at + 3] = size / 2 + 0.75;
      sizes[at + 4] = size / width;
      sizes[at + 5] = size / height;
    }
  }
  /** Lines and dots that follow are thick ones, or thin ones. */
  thick(on: boolean): void {
    this.pen = on ? 6 : 0;
  }

  /** Square dots at points; `colors` (r, g, b, a per point) is optional. */
  dots(xs: Float32Array, ys: Float32Array, count: number, colors: Float32Array | null): void {
    if (count < 1 || !this.room(count * 6)) return;
    const { data, sizes, pen } = this;
    let at = this.count * STRIDE;
    for (let i = 0; i < count; i += 1) {
      const x = xs[i];
      const y = ys[i];
      for (let k = 0; k < 6; k += 1) {
        data[at] = near(x + SQUARE_X[k] * sizes[pen + 4]);
        data[at + 1] = near(y + SQUARE_Y[k] * sizes[pen + 5]);
        data[at + 2] = 0;
        data[at + 3] = 0;
        this.paint(at, colors, i);
        data[at + 8] = FILL;
        at += STRIDE;
      }
    }
    this.added(count * 6);
    if (colors) this.color(colors[count * 4 - 4], colors[count * 4 - 3], colors[count * 4 - 2], colors[count * 4 - 1]);
  }

  /**
   * A filled polygon: points 0 to `sides` are its rim (the last where the first is), `sides + 1` its middle, in `xs` and
   * `ys` and as texture coordinates in `us` and `vs`. `tint`: r, g, b, a of the middle, then of the rim.
   */
  fan(xs: Float32Array, ys: Float32Array, us: Float32Array, vs: Float32Array, sides: number, kind: number, tint: Float32Array): void {
    if (sides < 3 || !this.room(sides * 3)) return;
    const { data } = this;
    let at = this.count * STRIDE;
    for (let i = 0; i < sides; i += 1)
      for (let k = 0; k < 3; k += 1) {
        const p = k === 0 ? sides + 1 : i + k - 1;
        const c = k === 0 ? 0 : 4;
        data[at] = near(xs[p]);
        data[at + 1] = near(ys[p]);
        data[at + 2] = us[p];
        data[at + 3] = vs[p];
        data[at + 4] = tint[c];
        data[at + 5] = tint[c + 1];
        data[at + 6] = tint[c + 2];
        data[at + 7] = tint[c + 3];
        data[at + 8] = kind;
        at += STRIDE;
      }
    this.added(sides * 3);
    this.color(tint[4], tint[5], tint[6], tint[7]);
  }

  /** The color from `at` on in `values`. */
  colorOf(values: Float32Array, at: number): void {
    this.color(values[at], values[at + 1], values[at + 2], values[at + 3]);
  }

  /** The color of point `i` of `colors`, or the current one, for the vertex at `at`. */
  private paint(at: number, colors: Float32Array | null, i: number): void {
    const { data } = this;
    if (colors) {
      data[at + 4] = colors[i * 4];
      data[at + 5] = colors[i * 4 + 1];
      data[at + 6] = colors[i * 4 + 2];
      data[at + 7] = colors[i * 4 + 3];
    } else {
      data[at + 4] = this.r;
      data[at + 5] = this.g;
      data[at + 6] = this.b;
      data[at + 7] = this.a;
    }
  }

  private added(vertices: number): void {
    this.count += vertices;
    this.pool[this.batches - 1].count += vertices;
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
   * A line through `count` points from `from` on, thin or thick, with soft edges and joined corners: where two
   * pieces overlap, a half transparent line would show knots. `colors` (r, g, b, a per point) is optional.
   */
  line(xs: Float32Array, ys: Float32Array, count: number, closed: boolean, colors: Float32Array | null = null, from = 0): void {
    if (count < 2) return;
    const pieces = closed ? count : count - 1;
    if (!this.room(pieces * 6)) return;
    const { normals, sizes, pen } = this;
    const px = sizes[pen];
    const py = sizes[pen + 1];
    const core = sizes[pen + 2];
    const half = sizes[pen + 3];
    for (let i = 0; i < count; i += 1) {
      const before = i > 0 ? i - 1 : closed ? count - 1 : 0;
      const after = i < count - 1 ? i + 1 : closed ? 0 : count - 1;
      const x = near(xs[from + i]);
      const y = near(ys[from + i]);
      let ax = (x - near(xs[from + before])) * px;
      let ay = (y - near(ys[from + before])) * py;
      let bx = (near(xs[from + after]) - x) * px;
      let by = (near(ys[from + after]) - y) * py;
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
    const { data } = this;
    let at = this.count * STRIDE;
    for (let i = 0; i < pieces; i += 1) {
      const j = i + 1 < count ? i + 1 : 0;
      for (let k = 0; k < 6; k += 1) {
        const end = CORNER_END[k] === 0 ? i : j;
        const side = CORNER_SIDE[k];
        data[at] = near(near(xs[from + end]) + normals[end * 2] * half * side);
        data[at + 1] = near(near(ys[from + end]) + normals[end * 2 + 1] * half * side);
        data[at + 2] = half * side;
        data[at + 3] = core;
        this.paint(at, colors, from + end);
        data[at + 8] = LINE;
        at += STRIDE;
      }
    }
    this.added(pieces * 6);
    // As if each corner had been given its color: the last one stays.
    if (colors) {
      const last = (from + pieces - 1) * 4;
      this.color(colors[last], colors[last + 1], colors[last + 2], colors[last + 3]);
    }
  }
}
