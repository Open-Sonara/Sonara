/**
 * What the shapes layer draws, worked out on the processor for both backends: the outlines (as a radius for every
 * direction, so that one shape can turn into another) and where each copy is, how big, turned how far, in which color.
 * Directions are measured from straight up, clockwise; places in picture units (y −1…1 upwards).
 */

export const KINDS = ["circle", "polygon", "star", "flower", "arc", "line"] as const;
export const REPEATS = ["one", "circle", "grid", "rings", "ripples"] as const;
/** Floats per copy: x, y, size, angle, color 0–1, opacity, where on the waveform its outline starts. */
export const COPY = 7;
/** Copies at most (a fine grid). */
export const MOST = 1536;
/** Ripples alive at most. */
export const RIPPLES = 24;
/** How far the waveform moves an outline at jitter 1, in shape units. */
export const JITTER = 0.25;

/** Kinds with a closed outline: these can turn into each other. */
export const closed = (kind: number) => kind >= 0 && kind <= 3;

/**
 * The radius of a closed outline in a direction, 1 at its outer points. A polygon is a star whose inner corners lie on
 * its sides; a flower's radius swings between 1 and `inner`.
 */
export function outlineRadius(kind: number, sides: number, inner: number, angle: number): number {
  if (kind === 0) return 1;
  const n = Math.max(3, Math.round(sides));
  if (kind === 3) return 1 - (1 - inner) * (0.5 - 0.5 * Math.cos(n * angle));
  const half = Math.PI / n;
  const ri = kind === 1 ? Math.cos(half) : inner;
  // From the nearest outer point: 0 there, π/n at the inner corner.
  let phi = (((angle + half) % (2 * half)) + 2 * half) % (2 * half);
  phi = Math.abs(phi - half);
  const s = Math.sin(half);
  return (ri * s) / (ri * s * Math.cos(phi) - (ri * Math.cos(half) - 1) * Math.sin(phi));
}

/** `outlineRadius` at `count` directions evenly around, into `out`; written out so that a loop makes nothing new. */
export function outlineRadii(kind: number, sides: number, inner: number, out: Float32Array, count: number): void {
  const n = Math.max(3, Math.round(sides));
  const half = Math.PI / n;
  const ri = kind === 1 ? Math.cos(half) : inner;
  const s = Math.sin(half);
  for (let i = 0; i < count; i += 1) {
    const angle = (i / count) * Math.PI * 2;
    if (kind === 0) out[i] = 1;
    else if (kind === 3) out[i] = 1 - (1 - inner) * (0.5 - 0.5 * Math.cos(n * angle));
    else {
      const phi = Math.abs(((angle + half) % (2 * half)) - half);
      out[i] = (ri * s) / (ri * s * Math.cos(phi) - (ri * Math.cos(half) - 1) * Math.sin(phi));
    }
  }
}

/** The same in GLSL. `kind` as above; `n` the corners. */
export const OUTLINE_GLSL = `
float outlineRadius(int kind, float n, float inner, float angle) {
  if (kind == 0) return 1.0;
  if (kind == 3) return 1.0 - (1.0 - inner) * (0.5 - 0.5 * cos(n * angle));
  float sector = PI / n;
  float ri = kind == 1 ? cos(sector) : inner;
  float phi = abs(mod(angle + sector, 2.0 * sector) - sector);
  float s = sin(sector);
  return (ri * s) / (ri * s * cos(phi) - (ri * cos(sector) - 1.0) * sin(phi));
}
`;

/** Everything the layout reads, from the parameters once per frame. Angles in radians. */
export interface Arrangement {
  repeat: number;
  copies: number;
  aspect: number;
  x: number;
  y: number;
  size: number;
  radius: number;
  twist: number;
  wave: number;
  /** For ripples. */
  every: number;
  onBeat: boolean;
  life: number;
}

export function defaultArrangement(): Arrangement {
  return { repeat: 0, copies: 8, aspect: 16 / 9, x: 0, y: 0, size: 0.35, radius: 0.55, twist: 0, wave: 0, every: 2, onBeat: true, life: 3 };
}

/** The copies and what moves them. All arrays are made once. */
export class Copies {
  readonly data = new Float32Array(MOST * COPY);
  count = 0;
  /** Of the whole, of each copy (radians), and of the wave (turns). */
  turned = 0;
  spun = 0;
  waved = 0;
  private readonly born = new Float64Array(RIPPLES);
  private readonly tint = new Float32Array(RIPPLES);
  private ripples = 0;
  private made = 0;
  private time = 0;
  private lastRipple = -1e9;

  /**
   * Moves on by `dt`: `turn` and `spin` in radians per second, `waveSpeed` in turns per second. A beat may start a
   * ripple, but never sooner than a fifth of a second after the last, and there are never more than RIPPLES.
   */
  step(dt: number, a: Arrangement, turn: number, spin: number, waveSpeed: number, beat: boolean): void {
    if (!(dt > 0)) return;
    this.time += dt;
    this.turned = (this.turned + turn * dt) % (Math.PI * 2);
    this.spun = (this.spun + spin * dt) % (Math.PI * 2);
    this.waved = (this.waved + waveSpeed * dt) % 1;
    if (a.repeat !== 4) {
      this.ripples = 0;
      return;
    }
    // Old ones go first: the list stays in order of birth.
    let gone = 0;
    while (gone < this.ripples && this.time - this.born[gone] >= a.life) gone += 1;
    if (gone > 0) {
      this.born.copyWithin(0, gone, this.ripples);
      this.tint.copyWithin(0, gone, this.ripples);
      this.ripples -= gone;
    }
    const since = this.time - this.lastRipple;
    if (since >= a.every || (beat && a.onBeat && since >= 0.2)) this.ripple();
  }

  private ripple(): void {
    if (this.ripples === RIPPLES) {
      this.born.copyWithin(0, 1);
      this.tint.copyWithin(0, 1);
      this.ripples -= 1;
    }
    this.born[this.ripples] = this.time;
    // Each next one a little further along the colors, never twice the same.
    this.tint[this.ripples] = (this.made * 0.618034) % 1;
    this.ripples += 1;
    this.made += 1;
    this.lastRipple = this.time;
  }

  /**
   * Fills `data`; returns how many. Written out case by case: numbers handed to helper calls could each cost an
   * object, every frame.
   */
  layout(a: Arrangement): number {
    const { data } = this;
    const TAU = Math.PI * 2;
    const swing = 0.6 * a.wave;
    const count = Math.max(1, Math.min(MOST, Math.round(a.copies)));
    const last = Math.max(1, count - 1);
    let n = 0;
    switch (a.repeat) {
      case 1:
        for (let i = 0; i < count; i += 1) {
          const at = this.turned + (TAU * i) / count;
          const o = n * COPY;
          data[o] = a.x + Math.sin(at) * a.radius;
          data[o + 1] = a.y + Math.cos(at) * a.radius;
          data[o + 2] = a.size * (1 + swing * Math.sin(TAU * (this.waved - i / count)));
          data[o + 3] = at + this.spun + a.twist * i;
          data[o + 4] = count > 1 ? i / last : 0;
          data[o + 5] = 1;
          data[o + 6] = i / count;
          n += 1;
        }
        break;
      case 2: {
        // Columns across the picture, rows as many as fit with the same spacing.
        const cell = (2 * a.aspect) / count;
        const rows = Math.max(1, Math.min(Math.ceil(2 / cell) + 1, Math.floor(MOST / count)));
        const corner = Math.hypot(a.aspect, 1);
        for (let j = 0; j < rows; j += 1)
          for (let i = 0; i < count; i += 1) {
            const dx = (i - (count - 1) / 2) * cell;
            const dy = (j - (rows - 1) / 2) * cell;
            const far = Math.sqrt(dx * dx + dy * dy);
            const o = n * COPY;
            data[o] = a.x + dx;
            data[o + 1] = a.y + dy;
            data[o + 2] = a.size * cell * 0.5 * (1 + swing * Math.sin(TAU * (this.waved - far * 0.8)));
            data[o + 3] = this.turned + this.spun + a.twist * (i + j);
            data[o + 4] = Math.min(1, far / corner);
            data[o + 5] = 1;
            data[o + 6] = (i + j * 0.37) % 1;
            n += 1;
          }
        break;
      }
      case 3:
        // With "each turns", every ring turns the other way to its neighbours.
        for (let i = 0; i < count; i += 1) {
          const t = count > 1 ? i / last : 0;
          const o = n * COPY;
          data[o] = a.x;
          data[o + 1] = a.y;
          data[o + 2] = (a.size + a.radius * t) * (1 + swing * Math.sin(TAU * (this.waved - t * 0.5)));
          data[o + 3] = this.turned + a.twist * i + (i % 2 === 0 ? this.spun : -this.spun);
          data[o + 4] = t;
          data[o + 5] = 1;
          data[o + 6] = i / count;
          n += 1;
        }
        break;
      case 4:
        for (let k = 0; k < this.ripples; k += 1) {
          const age = this.time - this.born[k];
          const f = Math.min(1, age / a.life);
          const o = n * COPY;
          data[o] = a.x;
          data[o + 1] = a.y;
          data[o + 2] = a.size * 0.15 + (a.size + a.radius) * (1 - (1 - f) * (1 - f));
          data[o + 3] = this.turned + this.spun + a.twist * k;
          data[o + 4] = this.tint[k];
          data[o + 5] = Math.min(1, age / 0.15) * (1 - f) * Math.sqrt(1 - f);
          data[o + 6] = this.tint[k];
          if (data[o + 5] > 0.002) n += 1;
        }
        break;
      default:
        data[0] = a.x;
        data[1] = a.y;
        data[2] = a.size * (1 + swing * Math.sin(TAU * this.waved));
        data[3] = this.turned + this.spun;
        data[4] = 0;
        data[5] = 1;
        data[6] = 0;
        n = 1;
    }
    this.count = n;
    return n;
  }
}
