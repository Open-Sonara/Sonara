/**
 * One preset as numbers: runs its equations step by step and turns the results into a mesh, lines and shapes. No
 * graphics in here (layer.ts draws it), so all of it can be tested by hand.
 *
 * Which value lives how long is half of the format:
 * - Base values start every step at what the file says; q1–q32 at what the init equations left.
 * - What the per-frame equations leave in q1–q32 is what the mesh, waves, shapes and shaders get.
 * - Changes of q in per-vertex and per-point equations carry on to the next vertex or point.
 * - t1–t8 start every step, and every copy of a shape, at what the wave's or shape's init equations left.
 * - A preset's own variables stay, each block's (init and per-frame together) for itself.
 */
import { parseEquations } from "../../formats/milk/eel";
import { parseScript } from "../../formats/milk/js";
import { type Code, lineOf, type MilkPreset, type ShapeSource, type WaveSource } from "../../formats/milk/preset";
import { type Block, FRAME_BUDGET, Machine, Pool, Q_AT, Q_COUNT, T_AT, T_COUNT } from "../../formats/milk/program";
import { carries, MilkError } from "../../formats/milk/tree";
import { PRESET_VALUES, SHAPE_VALUES, type ValueSpec, type Values, WAVE_VALUES } from "../../formats/milk/values";
import { FILL, Geometry, TEXTURED } from "./geometry";
import { BINS, type MilkSound, WAVE } from "./sound";

const TAU = Math.PI * 2;
/** What per-vertex equations may change, in the order of the mesh's numbers. */
export const MOTION = ["zoom", "zoomexp", "rot", "warp", "cx", "cy", "dx", "dy", "sx", "sy"] as const;
export const MOTION_COUNT = MOTION.length;
/** Every block can read these. */
export const GLOBALS = ["time", "fps", "frame", "progress", "bass", "mid", "treb", "bass_att", "mid_att", "treb_att", "meshx", "meshy", "pixelsx", "pixelsy", "aspectx", "aspecty"] as const;
const BASS_AT = 4;
const PLACE = ["x", "y", "rad", "ang"];
const POINT = ["sample", "value1", "value2", "x", "y", "r", "g", "b", "a"];
/** Points of the basic wave, and the most of a custom one. */
const POINTS = 480;
const MOST_POINTS = 512;

export interface SceneSize {
  width: number;
  height: number;
}

export interface SceneOptions {
  /** 0–1; the same number gives the same picture. */
  seed: number;
  size: SceneSize;
  /** Fields of the mesh in both directions. */
  mesh: { x: number; y: number };
  /** Waves get a point between each two, so corners are round (twice the lines to draw). Default: yes. */
  smooth?: boolean;
  onError?(part: string, message: string): void;
}

/** Puts back what every step starts from. */
class Reset {
  private readonly at: Int32Array;
  private readonly to: Float64Array;
  constructor(
    private readonly pool: Pool,
    specs: readonly ValueSpec[],
    values: Values,
  ) {
    const seen = specs.filter((s) => !s.fixed);
    this.at = Int32Array.from(seen, (s) => pool.slot(s.name));
    this.to = Float64Array.from(seen, (s) => values[s.name]);
  }
  run(): void {
    const { slots } = this.pool;
    for (let i = 0; i < this.at.length; i += 1) slots[this.at[i]] = this.to[i];
  }
}

/** The places of `GLOBALS` in one pool. */
class Heard {
  private readonly at: Int32Array;
  constructor(private readonly pool: Pool) {
    this.at = Int32Array.from(GLOBALS, (name) => pool.slot(name));
  }
  write(values: Float64Array): void {
    const { slots } = this.pool;
    for (let i = 0; i < values.length; i += 1) slots[this.at[i]] = values[i];
  }
}

interface Part {
  pool: Pool;
  reset: Reset;
  heard: Heard;
  init: Block | null;
  frame: Block | null;
  /** t1–t8 after the init equations. */
  t: Float64Array;
}
interface WaveRun extends Part {
  source: WaveSource;
  points: Pool;
  heardPoints: Heard;
  point: Block | null;
  /** r, g, b, a, samples in `pool`. */
  at: Int32Array;
  /** `POINT` in `points`. */
  atPoint: Int32Array;
}
interface ShapeRun extends Part {
  source: ShapeSource;
  at: Record<string, number>;
}

/** Colors outside 0–1 start again from the other end in the original (it cuts them to a byte); converted presets expect them to stop there. */
export function wrapped(value: number, wraps: boolean): number {
  if (value >= 0 && value <= 1) return value;
  if (!wraps) return value > 1 ? 1 : 0;
  return (Math.trunc(value * 255) & 255) / 255;
}
const unit = (x: number): number => (x > 0 ? (x < 1 ? x : 1) : 0);

/**
 * Where a point of the picture comes from in the last one, in texture coordinates (y down). `x`, `y` in −1…1 (y up),
 * `m` the ten numbers of `MOTION` from `at` on. The vertex shader (WARP in shaders.ts) does the same for the mesh.
 * `io`: x, y in, u, v out; `frame`: warp time, warp scale, aspect x, aspect y. (Arrays, since numbers given one by one
 * would be wrapped into objects for each point.)
 */
export function warpedPoint(io: Float64Array, m: ArrayLike<number>, at: number, frame: Float64Array): void {
  const x = io[0];
  const y = io[1];
  const time = frame[0];
  const scale = frame[1];
  const aspectX = frame[2];
  const aspectY = frame[3];
  const zoom = Math.max(1e-4, m[at]);
  const zoomexp = Math.max(1e-4, m[at + 1]);
  const warp = m[at + 3];
  const cx = m[at + 4];
  const cy = m[at + 5];
  const rad = Math.sqrt(x * aspectX * (x * aspectX) + y * aspectY * (y * aspectY));
  const inverse = 1 / Math.pow(zoom, Math.pow(zoomexp, rad * 2 - 1));
  let u = x * aspectX * 0.5 * inverse + 0.5;
  let v = -y * aspectY * 0.5 * inverse + 0.5;
  u = (u - cx) / (m[at + 8] || 1) + cx;
  v = (v - cy) / (m[at + 9] || 1) + cy;
  if (warp !== 0) {
    const k = 1 / scale;
    const f0 = 11.68 + 4 * Math.cos(time * 1.413 + 10);
    const f1 = 8.77 + 3 * Math.cos(time * 1.113 + 7);
    const f2 = 10.54 + 3 * Math.cos(time * 1.233 + 3);
    const f3 = 11.49 + 4 * Math.cos(time * 0.933 + 5);
    const w = warp * 0.0035;
    u += w * Math.sin(time * 0.333 + k * (x * f0 - y * f3));
    v += w * Math.cos(time * 0.375 - k * (x * f2 + y * f1));
    u += w * Math.cos(time * 0.753 - k * (x * f1 - y * f2));
    v += w * Math.sin(time * 0.825 + k * (x * f0 + y * f3));
  }
  const du = u - cx;
  const dv = v - cy;
  const c = Math.cos(m[at + 2]);
  const s = Math.sin(m[at + 2]);
  u = du * c - dv * s + cx - m[at + 6];
  v = du * s + dv * c + cy - m[at + 7];
  io[0] = (u - 0.5) / aspectX + 0.5;
  io[1] = (v - 0.5) / aspectY + 0.5;
}

export class MilkScene {
  readonly machine: Machine;
  readonly geometry = new Geometry();
  /** The batches before this one belong on the last picture (motion vectors), the rest on the new one. */
  onLast = 0;
  /** Seconds and steps since the preset started. */
  time = 0;
  steps = 0;
  aspectX = 1;
  aspectY = 1;
  size: SceneSize;
  readonly mesh: { x: number; y: number };
  /** `MOTION` for each vertex, row by row from the top; with `even`, only the first ten count, for all of them. */
  readonly motion: Float32Array;
  even = true;
  readonly preset: MilkPreset;
  private readonly pool: Pool;
  private readonly vertices: Pool;
  private readonly init: Block | null;
  private readonly frame: Block | null;
  private readonly pixel: Block | null;
  private readonly alike: boolean;
  private readonly reset: Reset;
  private readonly heard: Heard;
  private readonly heardVertices: Heard;
  private readonly at = new Map<string, number>();
  private readonly atMotion: Int32Array;
  private readonly atVertex: Int32Array;
  private readonly firstQ = new Float64Array(Q_COUNT);
  private readonly globals = new Float64Array(GLOBALS.length);
  private readonly waves: WaveRun[];
  private readonly shapes: ShapeRun[];
  private readonly wraps: boolean;
  private readonly xs = new Float32Array(MOST_POINTS);
  private readonly ys = new Float32Array(MOST_POINTS);
  private readonly colors = new Float32Array(MOST_POINTS * 4);
  private readonly fineX = new Float32Array(MOST_POINTS * 2);
  private readonly fineY = new Float32Array(MOST_POINTS * 2);
  private readonly fineColors = new Float32Array(MOST_POINTS * 8);
  private readonly left = new Float32Array(WAVE);
  private readonly right = new Float32Array(WAVE);
  /** Shapes' texture coordinates, two colors for their fill, ends of motion vectors, a point for `warpedPoint`. */
  private readonly us = new Float32Array(MOST_POINTS);
  private readonly vs = new Float32Array(MOST_POINTS);
  private readonly tint = new Float32Array(8);
  private readonly endX = new Float32Array(2 * 64 * 48);
  private readonly endY = new Float32Array(2 * 64 * 48);
  private readonly io = new Float64Array(2);
  private readonly warpFrame = new Float64Array(4);
  private started = false;
  private readonly smooth: boolean;

  constructor(preset: MilkPreset, options: SceneOptions) {
    this.preset = preset;
    this.size = options.size;
    this.mesh = { ...options.mesh };
    this.smooth = options.smooth ?? true;
    this.machine = new Machine(options.seed);
    this.wraps = preset.format === "milk";
    const block = (pool: Pool, code: Code, part: string): Block | null => {
      if (!code.text.trim()) return null;
      try {
        return pool.add(code.dialect === "js" ? parseScript(code.text) : parseEquations(code.text));
      } catch (error) {
        if (!(error instanceof MilkError)) throw error;
        options.onError?.(part, code.lines.length > 1 ? `${error.message} (line ${lineOf(code, error.at)})` : error.message);
        return null;
      }
    };

    this.pool = new Pool(this.machine, ["monitor"]);
    this.reset = new Reset(this.pool, PRESET_VALUES, preset.values);
    this.heard = new Heard(this.pool);
    for (const spec of PRESET_VALUES) if (!("fixed" in spec)) this.at.set(spec.name, this.pool.slot(spec.name));
    this.init = block(this.pool, preset.init, "per_frame_init");
    this.frame = block(this.pool, preset.frame, "per_frame");
    this.pool.ready();
    this.atMotion = Int32Array.from(MOTION, (name) => this.pool.slot(name));

    this.vertices = new Pool(this.machine, [...MOTION, ...PLACE]);
    this.heardVertices = new Heard(this.vertices);
    this.pixel = block(this.vertices, preset.pixel, "per_pixel");
    this.vertices.ready();
    this.atVertex = Int32Array.from([...MOTION, ...PLACE], (name) => this.vertices.slot(name));
    this.alike = this.pixel !== null && !PLACE.some((name) => this.pixel!.names.has(name)) && !carries(this.pixel.tree, MOTION);
    if (this.pixel && !this.alike) {
      // Long equations get a coarser mesh: the picture hardly changes, the time does.
      while (this.pixel.cost * (this.mesh.x + 1) * (this.mesh.y + 1) > FRAME_BUDGET / 5 && this.mesh.x > 24) {
        this.mesh.x = Math.max(24, Math.round(this.mesh.x * 0.75));
        this.mesh.y = Math.max(18, Math.round(this.mesh.y * 0.75));
      }
    }
    this.motion = new Float32Array((this.mesh.x + 1) * (this.mesh.y + 1) * MOTION_COUNT);

    this.waves = preset.waves.map((source): WaveRun => {
      const name = `wave ${source.index + 1}`;
      const pool = new Pool(this.machine);
      const reset = new Reset(pool, WAVE_VALUES, source.values);
      const heard = new Heard(pool);
      const init = block(pool, source.init, `${name}, init`);
      const frame = block(pool, source.frame, `${name}, per_frame`);
      const points = new Pool(this.machine, POINT);
      const heardPoints = new Heard(points);
      const point = block(points, source.point, `${name}, per_point`);
      pool.ready();
      points.ready();
      return {
        ...{ source, pool, reset, heard, init, frame, points, heardPoints, point },
        t: new Float64Array(T_COUNT),
        at: Int32Array.from(["r", "g", "b", "a", "samples"], (n) => pool.slot(n)),
        atPoint: Int32Array.from(POINT, (n) => points.slot(n)),
      };
    });
    this.shapes = preset.shapes.map((source): ShapeRun => {
      const name = `shape ${source.index + 1}`;
      const pool = new Pool(this.machine, ["instance"]);
      const reset = new Reset(pool, SHAPE_VALUES, source.values);
      const heard = new Heard(pool);
      const init = block(pool, source.init, `${name}, init`);
      const frame = block(pool, source.frame, `${name}, per_frame`);
      const at = Object.fromEntries([...SHAPE_VALUES.map((s) => s.name), "instance"].map((n) => [n, pool.slot(n)]));
      pool.ready();
      return { source, pool, reset, heard, init, frame, t: new Float64Array(T_COUNT), at };
    });
    this.resize(options.size);
  }

  resize(size: SceneSize): void {
    this.size = size;
    this.aspectX = size.height > size.width ? size.width / size.height : 1;
    this.aspectY = size.width > size.height ? size.height / size.width : 1;
  }

  /** A base value after this step's equations. */
  value(name: string): number {
    const at = this.at.get(name);
    return at === undefined ? (this.preset.values[name] ?? 0) : this.pool.slots[at];
  }
  /** `i` = 0 is q1. */
  q(i: number): number {
    return this.pool.slots[Q_AT + i];
  }
  /** One of `GLOBALS` as this step's equations saw it. */
  global(name: (typeof GLOBALS)[number]): number {
    return this.globals[GLOBALS.indexOf(name)];
  }
  /** Whether anything draws the spectrum. */
  get readsSpectrum(): boolean {
    return this.preset.waves.some((w) => w.values.spectrum > 0) || this.preset.values.wave_mode === 8 || (this.frame?.names.has("wave_mode") ?? false);
  }

  private listen(sound: MilkSound, fps: number, progress: number, reaction: number): void {
    const { globals: g, mesh, size } = this;
    g[0] = this.time;
    g[1] = fps;
    g[2] = this.steps;
    g[3] = progress;
    for (let i = 0; i < 3; i += 1) {
      g[BASS_AT + i] = Math.max(0, 1 + (sound.levels[i].now - 1) * reaction);
      g[BASS_AT + 3 + i] = Math.max(0, 1 + (sound.levels[i].soft - 1) * reaction);
    }
    g[10] = mesh.x;
    g[11] = mesh.y;
    g[12] = size.width;
    g[13] = size.height;
    g[14] = 1 / this.aspectX;
    g[15] = 1 / this.aspectY;
  }

  private start(): void {
    this.started = true;
    this.reset.run();
    this.heard.write(this.globals);
    this.init?.run();
    for (let i = 0; i < Q_COUNT; i += 1) this.firstQ[i] = this.pool.slots[Q_AT + i];
    for (const part of [...this.waves, ...this.shapes]) {
      this.machine.left = FRAME_BUDGET;
      this.prepare(part);
      part.init?.run();
      for (let i = 0; i < T_COUNT; i += 1) part.t[i] = part.pool.slots[T_AT + i];
    }
  }

  /** A wave's or shape's variables at the start of a step (or of a copy). */
  private prepare(part: Part): void {
    const { slots } = part.pool;
    part.reset.run();
    part.heard.write(this.globals);
    this.giveQ(slots);
    for (let i = 0; i < T_COUNT; i += 1) slots[T_AT + i] = part.t[i];
  }
  private giveQ(slots: Float64Array): void {
    const from = this.pool.slots;
    for (let i = 0; i < Q_COUNT; i += 1) slots[Q_AT + i] = from[Q_AT + i];
  }

  /** One step: everything the picture needs is in `motion`, `geometry`, `value()` and `q()` afterwards. */
  step(sound: MilkSound, fps: number, progress = 0, reaction = 1): void {
    const { machine } = this;
    const { slots } = this.pool;
    machine.left = FRAME_BUDGET;
    this.listen(sound, fps, progress, reaction);
    if (!this.started) this.start();
    machine.left = FRAME_BUDGET;
    this.reset.run();
    this.heard.write(this.globals);
    for (let i = 0; i < Q_COUNT; i += 1) slots[Q_AT + i] = this.firstQ[i];
    this.frame?.run();

    this.bend();
    this.geometry.reset();
    const one = this.lineWidth();
    this.geometry.pens(one, one * 2, this.size.width, this.size.height);
    this.vectors();
    this.onLast = this.geometry.split();
    for (const shape of this.shapes) this.shape(shape);
    for (const wave of this.waves) this.wave(wave, sound);
    this.basicWave(sound);
    this.middleAndBorders();
    this.steps += 1;
    this.time += 1 / fps;
  }

  /** The per-vertex equations, for every vertex of the mesh. */
  private bend(): void {
    const { motion, pixel, atVertex, atMotion, machine, aspectX, aspectY } = this;
    const own = this.pool.slots;
    this.even = pixel === null || this.alike;
    if (!pixel) {
      for (let k = 0; k < MOTION_COUNT; k += 1) motion[k] = own[atMotion[k]];
      return;
    }
    const s = this.vertices.slots;
    this.heardVertices.write(this.globals);
    this.giveQ(s);
    const nx = this.mesh.x;
    const ny = this.mesh.y;
    const first = atVertex[0];
    const atX = atVertex[MOTION_COUNT];
    let at = 0;
    for (let j = 0; j <= ny; j += 1) {
      const ay = (1 - (2 * j) / ny) * aspectY;
      for (let i = 0; i <= nx; i += 1) {
        const ax = ((2 * i) / nx - 1) * aspectX;
        for (let k = 0; k < MOTION_COUNT; k += 1) s[first + k] = own[atMotion[k]];
        s[atX] = ax * 0.5 + 0.5;
        s[atX + 1] = 0.5 - ay * 0.5;
        s[atX + 2] = Math.sqrt(ax * ax + ay * ay);
        const angle = Math.atan2(ay, ax);
        s[atX + 3] = angle < 0 ? angle + TAU : angle;
        pixel.run();
        for (let k = 0; k < MOTION_COUNT; k += 1) motion[at + k] = s[first + k];
        at += MOTION_COUNT;
        if (this.even) return;
        if (machine.left > 0) continue;
        // Out of steps: the rest of the picture moves as the per-frame equations say.
        for (; at < motion.length; at += 1) motion[at] = own[atMotion[at % MOTION_COUNT]];
        return;
      }
    }
  }

  /** Where the mesh takes the point in `io` from (that of the nearest vertex): x, y in −1…1 → u, v. */
  private flow(io: Float64Array): void {
    const { motion, mesh } = this;
    let at = 0;
    if (!this.even) {
      const i = Math.max(0, Math.min(mesh.x, Math.round((io[0] * 0.5 + 0.5) * mesh.x)));
      const j = Math.max(0, Math.min(mesh.y, Math.round((0.5 - io[1] * 0.5) * mesh.y)));
      at = (j * (mesh.x + 1) + i) * MOTION_COUNT;
    }
    warpedPoint(io, motion, at, this.warpFrame);
  }

  /** Short lines that show where things move. */
  private vectors(): void {
    const a = this.value("mv_a");
    const wide = this.value("mv_x");
    const high = this.value("mv_y");
    if (!(a > 0.001) || wide < 1 || high < 1) return;
    const { geometry, size, endX, endY, io, warpFrame, preset } = this;
    const nx = Math.min(64, Math.floor(wide));
    const ny = Math.min(48, Math.floor(high));
    const shiftX = this.value("mv_dx");
    const shiftY = this.value("mv_dy");
    const length = this.value("mv_l");
    warpFrame[0] = this.time * preset.values.warp_speed;
    warpFrame[1] = preset.values.warp_scale;
    warpFrame[2] = this.aspectX;
    warpFrame[3] = this.aspectY;
    geometry.start(false);
    geometry.color(unit(this.value("mv_r")), unit(this.value("mv_g")), unit(this.value("mv_b")), unit(a));
    geometry.thick(false);
    let n = 0;
    for (let j = 0; j < ny; j += 1)
      for (let i = 0; i < nx; i += 1) {
        const x = ((i + 0.25) / (nx + wide - Math.floor(wide) - 0.5) - shiftX) * 2 - 1;
        const y = 1 - ((j + 0.25) / (ny + high - Math.floor(high) - 0.5) + shiftY) * 2;
        if (!(x > -1 && x < 1 && y > -1 && y < 1)) continue;
        io[0] = x;
        io[1] = y;
        this.flow(io);
        let dx = (io[0] * 2 - 1 - x) * length;
        const dy = (1 - io[1] * 2 - y) * length;
        // Where nothing moves, a dot.
        if (Math.abs(dx) * size.width + Math.abs(dy) * size.height < 2) dx = 2 / size.width;
        endX[n] = x;
        endY[n] = y;
        endX[n + 1] = x + dx;
        endY[n + 1] = y + dy;
        n += 2;
      }
    for (let k = 0; k < n; k += 2) geometry.line(endX, endY, 2, false, null, k);
  }

  /** Of a thin line, in pixels (thick ones are twice that). Presets were made on pictures of about 768 lines, where a line is one pixel. */
  private lineWidth(): number {
    return Math.max(1, Math.min(this.size.width, this.size.height) / 720);
  }

  private shape(shape: ShapeRun): void {
    const { pool, frame, at, source } = shape;
    const { geometry, aspectX, aspectY, wraps, machine, xs, ys, us, vs, tint } = this;
    const s = pool.slots;
    const count = Math.max(1, Math.min(1024, source.values.num_inst));
    for (let instance = 0; instance < count; instance += 1) {
      if (machine.left <= 0) return;
      machine.left -= 100;
      this.prepare(shape);
      s[at.instance] = instance;
      frame?.run();

      const sides = Math.max(3, Math.min(100, Math.floor(s[at.sides])));
      const x = s[at.x] * 2 - 1;
      // Shapes and waves count y from the bottom, the mesh from the top.
      const y = s[at.y] * 2 - 1;
      const wide = s[at.rad] * aspectY;
      const high = s[at.rad] * aspectX;
      const turn = s[at.ang] + Math.PI / 4;
      const additive = Math.abs(s[at.additive]) >= 0.5;
      const inner = wrapped(s[at.a], wraps);
      const outer = wrapped(s[at.a2], wraps);
      if (inner > 0 || outer > 0) {
        if (!geometry.room(sides * 3)) return;
        const kind = Math.abs(s[at.textured]) >= 0.5 ? TEXTURED : FILL;
        const texTurn = s[at.tex_ang] + Math.PI / 4;
        const texZoom = 0.5 / (Math.abs(s[at.tex_zoom]) < 1e-4 ? 1e-4 : s[at.tex_zoom]);
        tint[0] = wrapped(s[at.r], wraps);
        tint[1] = wrapped(s[at.g], wraps);
        tint[2] = wrapped(s[at.b], wraps);
        tint[3] = inner;
        tint[4] = wrapped(s[at.r2], wraps);
        tint[5] = wrapped(s[at.g2], wraps);
        tint[6] = wrapped(s[at.b2], wraps);
        tint[7] = outer;
        for (let k = 0; k <= sides; k += 1) {
          const a = (k / sides) * TAU;
          xs[k] = x + wide * Math.cos(a + turn);
          ys[k] = y + high * Math.sin(a + turn);
          us[k] = 0.5 + texZoom * Math.cos(a + texTurn) * aspectY;
          vs[k] = 0.5 - texZoom * Math.sin(a + texTurn) * aspectX;
        }
        xs[sides + 1] = x;
        ys[sides + 1] = y;
        us[sides + 1] = 0.5;
        vs[sides + 1] = 0.5;
        geometry.start(additive);
        geometry.fan(xs, ys, us, vs, sides, kind, tint);
      }
      const border = wrapped(s[at.border_a], wraps);
      if (!(border > 0)) continue;
      geometry.start(additive);
      tint[0] = wrapped(s[at.border_r], wraps);
      tint[1] = wrapped(s[at.border_g], wraps);
      tint[2] = wrapped(s[at.border_b], wraps);
      tint[3] = border;
      geometry.colorOf(tint, 0);
      for (let i = 0; i < sides; i += 1) {
        const a = (i / sides) * TAU + turn;
        xs[i] = x + wide * Math.cos(a);
        ys[i] = y + high * Math.sin(a);
      }
      geometry.thick(Math.abs(s[at.thick]) >= 0.5);
      geometry.line(xs, ys, sides, true);
    }
  }

  private wave(wave: WaveRun, sound: MilkSound): void {
    const { atPoint, at } = wave;
    const { values } = wave.source;
    const { machine, left, right, xs, ys, colors, wraps } = this;
    const s = wave.pool.slots;
    this.prepare(wave);
    wave.frame?.run();

    const spectrum = values.spectrum > 0;
    const sep = Math.min(MOST_POINTS - 2, values.sep);
    const count = Math.min(spectrum ? BINS : MOST_POINTS - sep, Math.floor(s[at[4]]));
    if (!(count >= 2) || machine.left <= 0) return;

    // The samples, scaled and smoothed forwards and backwards.
    const scale = values.scaling * this.preset.values.wave_scale * (spectrum ? 0.15 : 0.512);
    const l = spectrum ? sound.spectrumL : sound.waveL;
    const r = spectrum ? sound.spectrumR : sound.waveR;
    const step = spectrum ? (BINS - sep) / count : 1;
    const from = spectrum ? 0 : Math.floor((WAVE - count - sep) / 2);
    for (let i = 0; i < count; i += 1) {
      const k = Math.floor(from + i * step);
      left[i] = l[k] * scale;
      right[i] = r[k + sep] * scale;
    }
    const keep = Math.sqrt(values.smoothing * 0.98);
    const give = 1 - keep;
    for (let i = 1; i < count; i += 1) {
      left[i] = left[i] * give + left[i - 1] * keep;
      right[i] = right[i] * give + right[i - 1] * keep;
    }
    for (let i = count - 2; i >= 0; i -= 1) {
      left[i] = left[i] * give + left[i + 1] * keep;
      right[i] = right[i] * give + right[i + 1] * keep;
    }

    const p = wave.points.slots;
    wave.heardPoints.write(this.globals);
    for (let i = 0; i < Q_COUNT + T_COUNT; i += 1) p[i] = s[i];
    const [sample, value1, value2, x, y, red] = atPoint;
    for (let i = 0; i < count; i += 1) {
      p[sample] = i / (count - 1);
      p[value1] = left[i];
      p[value2] = right[i];
      p[x] = 0.5 + left[i];
      p[y] = 0.5 + right[i];
      for (let k = 0; k < 4; k += 1) p[red + k] = s[at[k]];
      wave.point?.run();
      xs[i] = p[x] * 2 - 1;
      ys[i] = p[y] * 2 - 1;
      for (let k = 0; k < 4; k += 1) colors[i * 4 + k] = wrapped(p[red + k], wraps);
    }
    this.geometry.start(values.additive > 0);
    this.draw(count, values.usedots > 0, values.thick > 0, false, true);
  }

  /** What stands in `xs` and `ys`, as a line or as dots. */
  private draw(count: number, dots: boolean, thick: boolean, closed: boolean, colored: boolean): void {
    const { geometry, xs, ys, colors } = this;
    geometry.thick(thick);
    if (dots) return geometry.dots(xs, ys, count, colored ? colors : null);
    if (!this.smooth) return geometry.line(xs, ys, count, closed, colored ? colors : null);
    const n = this.refine(count, colored);
    geometry.line(this.fineX, this.fineY, n, closed, colored ? this.fineColors : null);
  }

  /** Puts a point between each two, on a curve through its four neighbors: corners get round. */
  private refine(count: number, colored: boolean): number {
    const { xs, ys, colors, fineX, fineY, fineColors } = this;
    for (let i = 0; i < count; i += 1) {
      const a = i > 0 ? i - 1 : 0;
      const c = i < count - 1 ? i + 1 : i;
      const d = i < count - 2 ? i + 2 : count - 1;
      fineX[i * 2] = xs[i];
      fineY[i * 2] = ys[i];
      fineX[i * 2 + 1] = (1.15 * (xs[i] + xs[c]) - 0.15 * (xs[a] + xs[d])) / 2;
      fineY[i * 2 + 1] = (1.15 * (ys[i] + ys[c]) - 0.15 * (ys[a] + ys[d])) / 2;
      if (!colored) continue;
      for (let k = 0; k < 4; k += 1) {
        fineColors[i * 8 + k] = colors[i * 4 + k];
        fineColors[i * 8 + 4 + k] = (colors[i * 4 + k] + colors[c * 4 + k]) / 2;
      }
    }
    return count * 2 - 1;
  }

  /** The wave every preset has: eight shapes made of the last samples. */
  private basicWave(sound: MilkSound): void {
    let a = this.value("wave_a");
    if (!(a > 0.001)) return;
    const { values } = this.preset;
    const { xs, ys, left: l, right: r, aspectX, aspectY, time, globals } = this;
    const mode = Math.abs(Math.floor(this.value("wave_mode"))) % 9;
    const keep = values.wave_smoothing;
    const scale = values.wave_scale * (1 - keep);
    l[0] = sound.waveL[0] * values.wave_scale;
    r[0] = sound.waveR[0] * values.wave_scale;
    for (let i = 1; i < WAVE; i += 1) {
      l[i] = sound.waveL[i] * scale + l[i - 1] * keep;
      r[i] = sound.waveR[i] * scale + r[i - 1] * keep;
    }
    const x = this.value("wave_x") * 2 - 1;
    const y = this.value("wave_y") * 2 - 1;
    const mystery = Math.max(-1, Math.min(1, this.value("wave_mystery")));
    const volume = (globals[BASS_AT] + globals[BASS_AT + 1] + globals[BASS_AT + 2]) / 3;
    // Many lines over each other: less of each.
    const crowded = 0.07 + 0.02 * Math.max(0, Math.log2(this.size.width / 256));
    switch (mode) {
      case 0: {
        const count = POINTS / 2;
        const end = Math.floor(count * 0.9);
        for (let i = 0; i < count; i += 1) {
          let w = r[i];
          if (i > end) {
            // The last tenth runs back to where the circle starts.
            const t = (i - end) / (count - end);
            w += (r[0] - w) * (t * t * (3 - 2 * t));
          }
          const radius = 0.5 + 0.4 * w + mystery;
          const angle = (i / count) * TAU + time * 0.2;
          xs[i] = radius * Math.cos(angle) * aspectY + x;
          ys[i] = radius * Math.sin(angle) * aspectX + y;
        }
        return this.basicLine(count, a, volume, true);
      }
      case 1: {
        const count = POINTS / 2;
        for (let i = 0; i < count; i += 1) {
          const radius = 0.53 + 0.43 * r[i] + mystery;
          const angle = l[i + 32] * 1.57 + time * 2.3;
          xs[i] = radius * Math.cos(angle) * aspectY + x;
          ys[i] = radius * Math.sin(angle) * aspectX + y;
        }
        return this.basicLine(count, a * 1.25, volume, false);
      }
      case 2:
      case 3: {
        a *= crowded * (mode === 3 ? 1.3 * volume * volume : 1);
        for (let i = 0; i < POINTS; i += 1) {
          xs[i] = r[i] * aspectY + x;
          ys[i] = l[i + 32] * aspectX + y;
        }
        return this.basicLine(POINTS, a, volume, false);
      }
      case 4: {
        const inertia = 0.45 + 0.5 * (mystery * 0.5 + 0.5);
        for (let i = 0; i < POINTS; i += 1) {
          xs[i] = -1 + (2 * i) / POINTS + x + r[i + 25] * 0.44;
          ys[i] = l[i] * 0.47 + y;
          if (i < 2) continue;
          xs[i] = xs[i] * (1 - inertia) + inertia * (xs[i - 1] * 2 - xs[i - 2]);
          ys[i] = ys[i] * (1 - inertia) + inertia * (ys[i - 1] * 2 - ys[i - 2]);
        }
        return this.basicLine(POINTS, a, volume, false);
      }
      case 5: {
        const c = Math.cos(time * 0.3);
        const s = Math.sin(time * 0.3);
        for (let i = 0; i < POINTS; i += 1) {
          const k = i + 32;
          const dx = r[i] * l[k] + l[i] * r[k];
          const dy = r[i] * r[i] - l[k] * l[k];
          xs[i] = (dx * c - dy * s) * aspectY + x;
          ys[i] = (dx * s + dy * c) * aspectX + y;
        }
        return this.basicLine(POINTS, a * crowded, volume, false);
      }
      case 8: {
        // The spectrum from left to right.
        const { spectrumL } = sound;
        const count = BINS / 2;
        for (let i = 0; i < count; i += 1) {
          xs[i] = -1 + (2 * i) / (count - 1);
          ys[i] = y + 0.1 * Math.log(1 + 2 * (spectrumL[i * 2] + spectrumL[i * 2 + 1]));
        }
        return this.basicLine(count, a, volume, false);
      }
      default: {
        // One line across the picture, or two, turned by the "mystery" value.
        const two = mode === 7;
        const c = Math.cos(1.57 * mystery);
        const s = Math.sin(1.57 * mystery);
        const reach = 1.1 / Math.max(Math.abs(c), Math.abs(s));
        const mx = x * Math.abs(s);
        const my = two ? 0 : y * Math.abs(c);
        const apart = two ? Math.pow(y * 0.5 + 0.5, 2) : 0;
        for (let half = 0; half < (two ? 2 : 1); half += 1) {
          const w = half ? r : l;
          for (let i = 0; i < POINTS; i += 1) {
            const along = (-1 + (2 * i) / (POINTS - 1)) * reach;
            const away = 0.25 * w[i + 48] + (half ? -apart : apart);
            xs[i] = mx + along * c - away * s;
            ys[i] = my + along * s + away * c;
          }
          this.basicLine(POINTS, a, volume, false);
        }
      }
    }
  }

  private basicLine(count: number, a: number, volume: number, closed: boolean): void {
    const { values } = this.preset;
    let alpha = a;
    if (values.wave_by_volume) {
      const from = values.wave_alpha_start;
      const to = values.wave_alpha_end;
      alpha *= to === from ? (volume >= to ? 1 : 0) : unit((volume - from) / (to - from));
    }
    if (!(alpha > 0.001)) return;
    let r = unit(this.value("wave_r"));
    let g = unit(this.value("wave_g"));
    let b = unit(this.value("wave_b"));
    const most = Math.max(r, g, b);
    if (this.value("wave_brighten") >= 0.5 && most > 0.01) {
      r /= most;
      g /= most;
      b /= most;
    }
    this.geometry.start(this.value("wave_additive") >= 0.5);
    this.geometry.color(r, g, b, unit(alpha));
    this.draw(count, this.value("wave_usedots") >= 0.5, this.value("wave_thick") >= 0.5, closed, false);
  }

  private middleAndBorders(): void {
    const { geometry, wraps } = this;
    if (this.value("darken_center") >= 0.5 && geometry.room(12)) {
      const w = 0.05 * this.aspectY;
      const h = 0.05 * this.aspectX;
      geometry.start(false);
      for (let k = 0; k < 4; k += 1) {
        geometry.color(0, 0, 0, 3 / 32);
        geometry.vertex(0, 0, 0, 0, FILL);
        geometry.color(0, 0, 0, 0);
        for (let c = k; c < k + 2; c += 1) geometry.vertex(c % 4 === 0 ? w : c % 4 === 2 ? -w : 0, c % 4 === 1 ? h : c % 4 === 3 ? -h : 0, 0, 0, FILL);
      }
    }
    let edge = 1;
    for (const name of BORDERS) {
      const inside = Math.max(0, edge - Math.max(0, this.value(name.size)));
      const a = wrapped(this.value(name.a), wraps);
      if (a > 0.001 && inside < edge) {
        geometry.start(false);
        geometry.color(wrapped(this.value(name.r), wraps), wrapped(this.value(name.g), wraps), wrapped(this.value(name.b), wraps), a);
        geometry.rectangle(-edge, inside, edge, edge);
        geometry.rectangle(-edge, -edge, edge, -inside);
        geometry.rectangle(-edge, -inside, -inside, inside);
        geometry.rectangle(inside, -inside, edge, inside);
      }
      edge = inside;
    }
  }
}

const BORDERS = [
  { size: "ob_size", r: "ob_r", g: "ob_g", b: "ob_b", a: "ob_a" },
  { size: "ib_size", r: "ib_r", g: "ib_g", b: "ib_b", a: "ib_a" },
] as const;
