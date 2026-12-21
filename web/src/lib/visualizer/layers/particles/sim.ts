/**
 * The particles' life, on the processor, the same for both backends: born at an emitter, moved by the air (wind and
 * swirling currents), gravity, a center that pulls or turns them, the pointer, a circle and the frame's edges, and
 * gone when their time is up. Everything is in arrays made once; the same seed and the same frames give the same
 * picture. Positions are in picture units: y −1…1 upwards, x −aspect…aspect.
 */
import { FlowField } from "../shared/flow";
import { Random } from "../shared/random";

/** Floats per particle. */
export const STRIDE = 16;
/** Floats per drawn particle: x, y, radius, angle · color, opacity, stretch, squash · u, v. */
export const INSTANCE = 10;
/** The share of the pool steady flow fills; the rest is for bursts and sparks. */
export const STEADY = 0.7;
/** At most this many new ones in one frame, as a share of the pool. */
const MOST_PER_FRAME = 0.2;

const X = 0;
const Y = 1;
const VX = 2;
const VY = 3;
const AGE = 4;
const LIFE = 5;
const SIZE = 6;
const TINT = 7;
const TURN = 8;
const SPIN = 9;
const FLIP = 10;
const FLIP_RATE = 11;
const U = 12;
const V = 13;
const KIND = 14;

export const EMITTERS = ["point", "line", "ring", "area", "cover", "edge"] as const;
export const SIDES = ["top", "bottom", "left", "right", "around"] as const;

/** Everything the simulation reads, filled from the parameters once per frame. */
export interface Settings {
  aspect: number;
  emitter: number;
  side: number;
  x: number;
  y: number;
  extent: number;
  /** Radians, clockwise. */
  angle: number;
  rate: number;
  burst: number;
  sparks: number;
  life: number;
  lifeVaries: number;
  speed: number;
  /** Radians, 0 = up, clockwise. */
  direction: number;
  spread: number;
  outward: boolean;
  gravity: number;
  wind: number;
  drag: number;
  turbulence: number;
  eddies: number;
  attract: number;
  swirl: number;
  cx: number;
  cy: number;
  obstacle: number;
  /** 0 leave, 1 bounce, 2 wrap. */
  edges: number;
  /** −1…1 from the center, y up; null = not pushing. */
  pointerX: number;
  pointerY: number;
  pointerOn: boolean;
  pointerPressed: boolean;
  /** Radius in picture units, before size over life. */
  size: number;
  variety: number;
  sizeEnd: number;
  streak: number;
  tumble: number;
  /** 0 over life, 1 each its own, 2 from the cover. */
  colorBy: number;
  /** Turned along their way (sparks). */
  alongPath: boolean;
  /** Extent of the drawn square around the radius (glow). */
  reach: number;
}

export function defaultSettings(): Settings {
  return {
    aspect: 16 / 9,
    emitter: 3,
    side: 0,
    x: 0,
    y: 0,
    extent: 1,
    angle: 0,
    rate: 0.8,
    burst: 0,
    sparks: 0,
    life: 4,
    lifeVaries: 0.5,
    speed: 0.15,
    direction: 0,
    spread: Math.PI * 2,
    outward: false,
    gravity: 0,
    wind: 0,
    drag: 1,
    turbulence: 0.3,
    eddies: 0.8,
    attract: 0,
    swirl: 0,
    cx: 0,
    cy: 0,
    obstacle: 0,
    edges: 0,
    pointerX: 0,
    pointerY: 0,
    pointerOn: false,
    pointerPressed: false,
    size: 0.008,
    variety: 0.5,
    sizeEnd: 1,
    streak: 0,
    tumble: 0,
    colorBy: 0,
    alongPath: false,
    reach: 1,
  };
}

/** Random numbers one particle needs when it starts. */
const ROLLS = 17;

/** Particles of one layer, at most `limit` at a time. */
export class ParticleSystem {
  /** Alive ones are packed at the front. */
  count = 0;
  limit: number;
  state: Float32Array;
  readonly field: FlowField;
  private readonly random: Random;
  private flow = 0;
  private bursts = 0;
  private sparkDebt = 0;
  private fieldTime = 0;
  private readonly rolls = new Float64Array(ROLLS);

  constructor(limit: number, seed: number) {
    this.limit = Math.max(1, Math.floor(limit));
    this.state = new Float32Array(this.limit * STRIDE);
    this.random = new Random(seed);
    this.field = new FlowField(seed + 0.5);
  }

  /** Another most-at-once (another quality): the pool grows or the youngest extras go. */
  setLimit(limit: number): void {
    const next = Math.max(1, Math.floor(limit));
    if (next === this.limit) return;
    if (next * STRIDE > this.state.length) {
      const bigger = new Float32Array(next * STRIDE);
      bigger.set(this.state.subarray(0, this.count * STRIDE));
      this.state = bigger;
    }
    this.limit = next;
    this.count = Math.min(this.count, next);
  }

  /** Moves everything on by `dt` seconds: births, forces, deaths. Nothing happens at dt 0. */
  step(dt: number, s: Settings): void {
    if (!(dt > 0)) return;
    const h = Math.min(dt, 0.1);
    this.emit(h, s);
    this.move(h, s);
  }

  private emit(dt: number, s: Settings): void {
    const { limit } = this;
    const life = Math.max(0.05, s.life);
    this.flow += ((s.rate * STEADY * limit) / life) * dt;
    this.bursts += s.burst * limit * 2 * dt;
    this.sparkDebt += s.sparks * limit * 1.2 * dt;
    let room = Math.min(limit - this.count, Math.ceil(limit * MOST_PER_FRAME));
    // Steady flow first, but never beyond its share: what bursts want stays free.
    const steady = Math.min(Math.floor(this.flow), Math.max(0, Math.floor(limit * STEADY) - this.count), room);
    this.flow -= Math.floor(this.flow);
    this.spawn(s, 0, steady, dt);
    room -= steady;
    const burst = Math.min(Math.floor(this.bursts), room);
    this.bursts = Math.min(this.bursts - burst, limit * 0.1);
    this.spawn(s, 0, burst, dt);
    room -= burst;
    const sparks = Math.min(Math.floor(this.sparkDebt), room);
    this.sparkDebt = Math.min(this.sparkDebt - sparks, limit * 0.1);
    this.spawn(s, 1, sparks, dt);
  }

  /**
   * `n` new ones; each lived a random part of this frame already, so a fast stream isn't drawn in rows. The random
   * numbers come in one batch per particle: numbers returned from calls may each cost an object.
   */
  private spawn(s: Settings, kind: number, n: number, dt: number): void {
    const { random, state } = this;
    const q = this.rolls;
    for (let k = 0; k < n; k += 1) {
      random.fill(q, ROLLS);
      const o = this.count * STRIDE;
      this.count += 1;
      let px = s.x;
      let py = s.y;
      let away = -1;
      switch (s.emitter) {
        case 0: {
          const a = q[0] * Math.PI * 2;
          const d = s.extent * 0.04 * Math.sqrt(q[1]);
          px += Math.sin(a) * d;
          py += Math.cos(a) * d;
          away = a;
          break;
        }
        case 1: {
          const t = (q[0] * 2 - 1) * s.extent * s.aspect;
          px += Math.cos(s.angle) * t;
          py -= Math.sin(s.angle) * t;
          break;
        }
        case 2: {
          const a = q[0] * Math.PI * 2;
          const d = s.extent * 0.5 * (1 + 0.04 * (q[1] + q[2] - 1));
          px += Math.sin(a) * d;
          py += Math.cos(a) * d;
          away = a;
          break;
        }
        case 4: {
          const half = s.extent * 0.5;
          px += (q[14] * 2 - 1) * half;
          py += (q[15] * 2 - 1) * half;
          break;
        }
        case 5: {
          const m = s.size * s.reach * 1.2 + 0.01;
          const wide = s.aspect + m;
          let side = s.side;
          if (side === 4) side = q[0] * (s.aspect + 1) < s.aspect ? (q[1] < 0.5 ? 0 : 1) : q[1] < 0.5 ? 2 : 3;
          if (side < 2) {
            px = (q[2] * 2 - 1) * wide;
            py = side === 0 ? 1 + m : -1 - m;
          } else {
            px = side === 2 ? -wide : wide;
            py = (q[2] * 2 - 1) * (1 + m);
          }
          break;
        }
        default:
          px += (q[0] * 2 - 1) * s.extent * s.aspect;
          py += (q[1] * 2 - 1) * s.extent;
      }
      if (s.outward && away < 0) away = Math.atan2(px - s.x, py - s.y);
      const heading = (s.outward ? away : s.direction) + s.spread * (q[3] - 0.5);
      const speed = s.speed * (0.65 + 0.7 * q[4]) * (kind === 1 ? 1.6 : 1);
      const vx = Math.sin(heading) * speed;
      const vy = Math.cos(heading) * speed;
      const ahead = q[5] * dt;
      state[o + X] = px + vx * ahead;
      state[o + Y] = py + vy * ahead;
      state[o + VX] = vx;
      state[o + VY] = vy;
      state[o + AGE] = ahead;
      // q[6] + q[7] − 1 and the like: about normal, most near 0.
      state[o + LIFE] = Math.max(0.05, s.life * (1 + s.lifeVaries * 0.8 * (q[6] + q[7] - 1)) * (kind === 1 ? 0.3 : 1));
      state[o + SIZE] = Math.exp(s.variety * 1.1 * (q[8] + q[9] - 1)) * (kind === 1 ? 0.4 : 1);
      state[o + TINT] = q[10];
      state[o + TURN] = q[11] * Math.PI * 2;
      state[o + SPIN] = (q[12] * 2 - 1) * s.tumble * 2.5;
      state[o + FLIP] = q[13] * Math.PI * 2;
      state[o + FLIP_RATE] = s.tumble * (1.2 + 2.2 * q[16]);
      // Where on the cover (pieces, colours): the place itself for the area emitter, else anywhere.
      state[o + U] = q[14];
      state[o + V] = q[15];
      state[o + KIND] = kind;
    }
  }

  private move(dt: number, s: Settings): void {
    const { state, field } = this;
    const turbulent = s.turbulence > 0.001;
    if (turbulent) {
      this.fieldTime += dt;
      field.update(s.aspect, s.eddies, this.fieldTime);
    }
    const follow = 1 - Math.exp(-s.drag * dt);
    const windX = s.wind * 0.35;
    const air = s.turbulence * 0.35;
    const fall = s.gravity * 0.5 * dt;
    const pull = s.attract * 0.6 * dt;
    const turn = s.swirl * 0.6 * dt;
    const centered = pull !== 0 || turn !== 0;
    const px = s.pointerX * s.aspect;
    const py = s.pointerY;
    const push = s.pointerOn ? (s.pointerPressed ? 14 : 7) * dt : 0;
    const wall = s.aspect;
    const far = 0.3 + s.size * s.reach * 3;
    for (let i = 0; i < this.count; i += 1) {
      const o = i * STRIDE;
      const age = state[o + AGE] + dt;
      if (age >= state[o + LIFE]) {
        this.kill(i);
        i -= 1;
        continue;
      }
      state[o + AGE] = age;
      let x = state[o + X];
      let y = state[o + Y];
      let vx = state[o + VX];
      let vy = state[o + VY];
      let ax = windX;
      let ay = 0;
      if (turbulent) {
        field.at[0] = x;
        field.at[1] = y;
        field.sampleAt();
        ax += field.at[0] * air;
        ay += field.at[1] * air;
      }
      vx += (ax - vx) * follow;
      vy += (ay - vy) * follow - fall;
      if (centered) {
        const dx = s.cx - x;
        const dy = s.cy - y;
        const d = Math.sqrt(dx * dx + dy * dy) + 0.15;
        vx += (pull * dx - turn * dy) / d;
        vy += (pull * dy + turn * dx) / d;
      }
      if (push > 0) {
        const dx = x - px;
        const dy = y - py;
        const d2 = dx * dx + dy * dy;
        if (d2 < 0.1225 && d2 > 1e-8) {
          const d = Math.sqrt(d2);
          const k = (1 - d / 0.35) ** 2 * push;
          vx += (dx / d) * k;
          vy += (dy / d) * k;
        }
      }
      x += vx * dt;
      y += vy * dt;
      if (s.obstacle > 0) {
        const dx = x - s.cx;
        const dy = y - s.cy;
        const reach = s.obstacle + s.size * state[o + SIZE];
        const d2 = dx * dx + dy * dy;
        if (d2 < reach * reach) {
          const d = Math.sqrt(d2) || 1e-6;
          const nx = d2 > 0 ? dx / d : 0;
          const ny = d2 > 0 ? dy / d : 1;
          x = s.cx + nx * reach;
          y = s.cy + ny * reach;
          const toward = vx * nx + vy * ny;
          if (toward < 0) {
            vx -= 1.6 * toward * nx;
            vy -= 1.6 * toward * ny;
          }
        }
      }
      if (s.edges === 1) {
        const r = s.size * state[o + SIZE];
        if (x > wall - r || x < r - wall) {
          x = x > 0 ? wall - r : r - wall;
          vx = (x > 0 ? -Math.abs(vx) : Math.abs(vx)) * 0.8;
        }
        if (y > 1 - r || y < r - 1) {
          y = y > 0 ? 1 - r : r - 1;
          vy = (y > 0 ? -Math.abs(vy) : Math.abs(vy)) * 0.8;
        }
      } else if (s.edges === 2) {
        const m = s.size * s.reach * 1.5 + 0.02;
        const w = wall + m;
        if (x > w) x -= 2 * w;
        else if (x < -w) x += 2 * w;
        if (y > 1 + m) y -= 2 * (1 + m);
        else if (y < -1 - m) y += 2 * (1 + m);
      } else if (x > wall + far || x < -wall - far || y > 1 + far || y < -1 - far) {
        this.kill(i);
        i -= 1;
        continue;
      }
      state[o + X] = x;
      state[o + Y] = y;
      state[o + VX] = vx;
      state[o + VY] = vy;
      state[o + TURN] += state[o + SPIN] * dt;
      state[o + FLIP] += state[o + FLIP_RATE] * dt;
    }
  }

  /** The last one takes the place of the one that's gone. */
  private kill(i: number): void {
    this.count -= 1;
    if (i === this.count) return;
    this.state.copyWithin(i * STRIDE, this.count * STRIDE, (this.count + 1) * STRIDE);
  }

  /**
   * What is to be drawn, INSTANCE floats per particle, into `out`; returns how many. Ones that can't be seen are left
   * out. `boost` raises the opacity when the device allows fewer than the preset wants.
   */
  write(out: Float32Array, s: Settings, boost = 1): number {
    const { state } = this;
    let n = 0;
    const most = Math.floor(out.length / INSTANCE);
    const pathLength = s.streak * 0.3;
    const wall = s.aspect;
    for (let i = 0; i < this.count && n < most; i += 1) {
      const o = i * STRIDE;
      const age = state[o + AGE];
      const f = age / state[o + LIFE];
      const radius = s.size * state[o + SIZE] * (1 + (s.sizeEnd - 1) * f);
      const x = state[o + X];
      const y = state[o + Y];
      const vx = state[o + VX];
      const vy = state[o + VY];
      const speed = Math.sqrt(vx * vx + vy * vy);
      let stretch = 1;
      if (pathLength > 0 || s.alongPath) stretch = Math.min(14, 1 + (pathLength * speed) / Math.max(radius, 1e-4) + (s.alongPath ? 1.6 : 0));
      const seen = radius * s.reach * stretch;
      if (radius <= 0 || x - seen > wall || x + seen < -wall || y - seen > 1 || y + seen < -1) continue;
      const fadeIn = Math.min(1, f / 0.1, age / 0.25);
      const fadeOut = f < 0.65 ? 1 : 1 - smooth((f - 0.65) / 0.35);
      const p = n * INSTANCE;
      out[p] = x;
      out[p + 1] = y;
      out[p + 2] = radius;
      out[p + 3] = stretch > 1 ? Math.atan2(vy, vx) : -state[o + TURN];
      out[p + 4] = s.colorBy === 0 ? f : state[o + TINT];
      out[p + 5] = fadeIn * fadeIn * (3 - 2 * fadeIn) * fadeOut * boost * (state[o + KIND] === 1 ? 1.4 : 1);
      out[p + 6] = stretch;
      out[p + 7] = s.tumble > 0 ? 0.18 + 0.82 * Math.abs(Math.cos(state[o + FLIP])) : 1;
      out[p + 8] = state[o + U];
      out[p + 9] = state[o + V];
      n += 1;
    }
    return n;
  }
}

const smooth = (t: number) => {
  const x = t < 0 ? 0 : t > 1 ? 1 : t;
  return x * x * (3 - 2 * x);
};
