/**
 * Stand-ins for what jsdom doesn't have, and a stage on a clock that tests move. The fake contexts draw nothing, but
 * they are strict: a number that isn't one, a texture that is read while it's drawn into, or an object that isn't freed
 * fails the test. What a picture looks like is for the lab (scripts/visualizer-lab).
 */
import { AnalysisHub } from "../analysis/hub";
import { createDemoSource } from "../analysis/sources/demo";
import { ManualClock } from "../analysis/testing";
import type { Capabilities } from "./capabilities";
import { Stage, type StageEnv, type StageOptions } from "./stage";
import { Ticker } from "./ticker";
import { Watchdog, type KeyStore } from "./watchdog";

type Uniforms = { name: string; sampler: boolean; unit: number }[];
interface FakeProgram {
  kind: "Program";
  sources: string[];
  uniforms: Uniforms;
}
interface FakeThing {
  kind: string;
  source?: string;
  /** For framebuffers: the texture it draws into. */
  color?: unknown;
}

const strict = (name: string, args: unknown[]) => {
  for (const arg of args) if (typeof arg === "number" && !Number.isFinite(arg)) throw new Error(`${name} got ${arg}`);
};

function uniformsOf(sources: string[]): Uniforms {
  const out: Uniforms = [];
  for (const source of sources) {
    const code = source.replace(/\/\*[\s\S]*?\*\/|\/\/.*/g, "");
    for (const [, type, names] of code.matchAll(/^\s*uniform\s+(?:(?:lowp|mediump|highp)\s+)?(\w+)\s+([^;{]+);/gm))
      for (const name of names.split(",").map((n) => n.replace(/\[.*\]/, "").trim())) if (!out.some((u) => u.name === name)) out.push({ name, sampler: type.includes("sampler"), unit: -1 });
  }
  return out;
}

export interface FakeGlOptions {
  /** Programs whose code contains this don't compile. */
  refuse?: string;
  /** Without support for drawing into half floats. */
  noFloat?: boolean;
}

export interface FakeGl {
  gl: WebGL2RenderingContext;
  /** What exists, by kind. */
  alive: Set<FakeThing>;
  draws: number;
  /** Draws of a program with the frame's block (glsl.ts) while no buffer was bound for it: a driver refuses those. */
  unbound: number;
  lost: boolean;
}

export function fakeGl(canvas: HTMLCanvasElement, options: FakeGlOptions = {}): FakeGl {
  const alive = new Set<FakeThing>();
  const state: FakeGl = { gl: null as unknown as WebGL2RenderingContext, alive, draws: 0, unbound: 0, lost: false };
  const units: unknown[] = [];
  let block: unknown = null;
  let unit = 0;
  let program: FakeProgram | null = null;
  let framebuffer: FakeThing | null = null;
  const codes = new Map<string, number>();
  const code = (name: string) => {
    if (name === "TEXTURE0") return 1000;
    if (!codes.has(name)) codes.set(name, 2000 + codes.size);
    return codes.get(name)!;
  };
  const refused = (source: string | undefined) => options.refuse !== undefined && source?.includes(options.refuse);
  const calls: Record<string, (...args: never[]) => unknown> = {
    getExtension: (name: string) => {
      if (name === "WEBGL_lose_context") return { loseContext: () => void (state.lost = true) };
      if (name.startsWith("EXT_color_buffer")) return options.noFloat ? null : {};
      return null;
    },
    getParameter: (name: number) => (name === code("MAX_TEXTURE_SIZE") ? 8192 : name === code("RENDERER") ? "Fake" : 16),
    getInternalformatParameter: () => new Int32Array([4]),
    isContextLost: () => state.lost,
    getError: () => 0,
    checkFramebufferStatus: () => code("FRAMEBUFFER_COMPLETE"),
    shaderSource: (shader: FakeThing, source: string) => void (shader.source = source),
    attachShader: (p: FakeProgram, shader: FakeThing) => void p.sources.push(shader.source ?? ""),
    getShaderParameter: (shader: FakeThing) => !refused(shader.source),
    getShaderInfoLog: (shader: FakeThing) => (refused(shader.source) ? "ERROR: 0:9999: 'x' : undeclared identifier\n" : ""),
    getProgramInfoLog: () => "",
    linkProgram: (p: FakeProgram) => void (p.uniforms = uniformsOf(p.sources)),
    getProgramParameter: (p: FakeProgram, what: number) => {
      if (what === code("ACTIVE_UNIFORMS")) return p.uniforms.length;
      return !p.sources.some(refused);
    },
    getActiveUniform: (p: FakeProgram, i: number) => ({ name: p.uniforms[i].name, size: 1, type: p.uniforms[i].sampler ? code("SAMPLER_2D") : code("FLOAT") }),
    getUniformLocation: (p: FakeProgram, name: string) => p.uniforms.find((u) => u.name === name) ?? null,
    getUniformBlockIndex: () => 0,
    getAttribLocation: () => 0,
    uniform1i: (location: Uniforms[number], value: number) => void (location.sampler && (location.unit = value)),
    useProgram: (p: FakeProgram | null) => void (program = p),
    activeTexture: (at: number) => void (unit = at - 1000),
    bindTexture: (_target: number, texture: unknown) => void (units[unit] = texture),
    bindFramebuffer: (target: number, f: FakeThing | null) => void (target !== code("READ_FRAMEBUFFER") && (framebuffer = f)),
    framebufferTexture2D: (_t: number, _a: number, _k: number, texture: unknown) => void (framebuffer && (framebuffer.color = texture)),
    bindBufferBase: (target: number, index: number, buffer: unknown) => void (target === code("UNIFORM_BUFFER") && index === 0 && (block = buffer)),
    readPixels: () => undefined,
    getQueryParameter: () => 0,
  };
  const draw = () => {
    if (state.lost) return;
    if (!program) throw new Error("Drawn without a program");
    if (framebuffer?.color) for (const u of program.uniforms) if (u.sampler && units[u.unit] === framebuffer.color) throw new Error(`${u.name} reads the texture that is drawn into`);
    if (program.sources.some((source) => source.includes("uniform SonaraFrame")) && !block) state.unbound += 1;
    state.draws += 1;
  };
  for (const name of ["drawArrays", "drawElements", "drawArraysInstanced", "drawElementsInstanced"]) calls[name] = draw;

  state.gl = new Proxy({ canvas } as Record<string, unknown>, {
    get(target, key) {
      const name = String(key);
      if (name in target) return target[name];
      if (name.startsWith("drawingBuffer")) return name.endsWith("Width") ? canvas.width : canvas.height;
      if (/^[A-Z]/.test(name)) return code(name);
      const known = calls[name] as ((...args: unknown[]) => unknown) | undefined;
      return (target[name] = (...args: unknown[]) => {
        strict(name, args);
        if (name.startsWith("create")) {
          const thing: FakeThing = name === "createProgram" ? ({ kind: "Program", sources: [], uniforms: [] } as FakeProgram as FakeThing) : { kind: name.slice(6) };
          alive.add(thing);
          return thing;
        }
        if (name.startsWith("delete")) {
          if (args[0] && !alive.delete(args[0] as FakeThing)) throw new Error(`${name}: it was gone already`);
          // A buffer that goes is no longer bound anywhere.
          if (args[0] === block) block = null;
          return undefined;
        }
        return known?.(...args);
      });
    },
  }) as unknown as WebGL2RenderingContext;
  return state;
}

export interface Fake2d {
  ctx: CanvasRenderingContext2D;
  /** Calls that put something on the canvas. */
  draws: number;
}

export function fake2d(canvas: HTMLCanvasElement): Fake2d {
  const state: Fake2d = { ctx: null as unknown as CanvasRenderingContext2D, draws: 0 };
  const gradient = () => ({
    addColorStop(at: number, color: string) {
      if (!(at >= 0 && at <= 1)) throw new Error(`addColorStop got ${at}`);
      if (/NaN|undefined/.test(color)) throw new Error(`addColorStop got ${color}`);
    },
  });
  const values: Record<string, unknown> = {
    canvas,
    globalAlpha: 1,
    createLinearGradient: (...args: number[]) => (strict("createLinearGradient", args), gradient()),
    createRadialGradient: (...args: number[]) => {
      strict("createRadialGradient", args);
      if (args[2] < 0 || args[5] < 0) throw new Error("createRadialGradient got a negative radius");
      return gradient();
    },
    createConicGradient: (...args: number[]) => (strict("createConicGradient", args), gradient()),
    createPattern: () => ({ setTransform: () => undefined }),
    createImageData: (width: number, height: number) => ({ width, height, data: new Uint8ClampedArray(width * height * 4) }),
    getImageData: (_x: number, _y: number, width: number, height: number) => ({ width, height, data: new Uint8ClampedArray(width * height * 4) }),
    measureText: (text: string) => ({ width: text.length * 8, actualBoundingBoxAscent: 8, actualBoundingBoxDescent: 2, fontBoundingBoxAscent: 9, fontBoundingBoxDescent: 3 }),
    getTransform: () => ({ a: 1, b: 0, c: 0, d: 1, e: 0, f: 0 }),
    isPointInPath: () => false,
  };
  state.ctx = new Proxy(values, {
    get(target, key) {
      const name = String(key);
      if (name in target) return target[name];
      return (target[name] = (...args: unknown[]) => {
        strict(name, args);
        if (name === "arc" && (args[2] as number) < 0) throw new Error("arc got a negative radius");
        if (name === "drawImage" && args[0] instanceof HTMLCanvasElement && (args[0].width === 0 || args[0].height === 0)) throw new Error("drawImage got an empty canvas");
        if (/^(fill|stroke|draw|put)/.test(name)) state.draws += 1;
      });
    },
    set(target, key, value) {
      if (typeof value === "number" && !Number.isFinite(value)) throw new Error(`${String(key)} got ${value}`);
      if (typeof value === "string" && /NaN|undefined/.test(value)) throw new Error(`${String(key)} got ${value}`);
      target[String(key)] = value;
      return true;
    },
  }) as unknown as CanvasRenderingContext2D;
  return state;
}

export interface FakeCanvases {
  gl: FakeGl[];
  flat: Fake2d[];
  restore(): void;
}

/** Every canvas of the page gives fake contexts until `restore()`. */
export function fakeCanvases(options: FakeGlOptions & { without?: ("webgl2" | "2d")[] } = {}): FakeCanvases {
  const proto = HTMLCanvasElement.prototype;
  const original = proto.getContext;
  const known = new WeakMap<HTMLCanvasElement, FakeGl | Fake2d>();
  const made: FakeCanvases = { gl: [], flat: [], restore: () => void (proto.getContext = original) };
  proto.getContext = function (this: HTMLCanvasElement, type: string) {
    if ((type !== "webgl2" && type !== "2d") || options.without?.includes(type)) return null;
    const had = known.get(this);
    if (had) return "gl" in had ? (type === "webgl2" ? had.gl : null) : type === "2d" ? had.ctx : null;
    if (type === "webgl2") {
      const fake = fakeGl(this, options);
      known.set(this, fake);
      made.gl.push(fake);
      return fake.gl;
    }
    const fake = fake2d(this);
    known.set(this, fake);
    made.flat.push(fake);
    return fake.ctx;
  } as typeof proto.getContext;
  (globalThis as { Path2D?: unknown }).Path2D ??= class {
    moveTo(): void {}
    lineTo(): void {}
    arc(): void {}
    rect(): void {}
    roundRect(): void {}
    closePath(): void {}
    bezierCurveTo(): void {}
    quadraticCurveTo(): void {}
    addPath(): void {}
  };
  return made;
}

export const CAPABLE: Capabilities = { webgl2: true, canvas2d: true, renderer: "Fake", software: false, maxTexture: 8192, halfFloat: true, secure: true, cores: 8, touch: false };

export class MemoryStore implements KeyStore {
  readonly values = new Map<string, string>();
  get = (key: string) => this.values.get(key) ?? null;
  set = (key: string, value: string) => void this.values.set(key, value);
  remove = (key: string) => void this.values.delete(key);
  keys = () => [...this.values.keys()];
}

/** A stage with the sample signal, on a clock of the test's own. */
export class StageBench {
  now = 1000;
  hidden = false;
  readonly clock = new ManualClock();
  readonly hub: AnalysisHub;
  readonly stage: Stage;
  readonly store = new MemoryStore();
  readonly container = document.createElement("div");
  /** Whether somebody waits for a frame. */
  waiting = 0;
  resize: (width: number, height: number) => void = () => undefined;
  view: (visible: boolean) => void = () => undefined;
  private queue = new Map<number, (now: number) => void>();
  private handles = 0;
  private turn: () => void = () => undefined;

  constructor(options: Partial<StageOptions> = {}) {
    this.hub = options.hub ?? new AnalysisHub({ clock: this.clock, sources: [createDemoSource()] });
    this.hub.force("demo");
    const ask = (callback: (now: number) => void) => {
      this.queue.set((this.handles += 1), callback);
      return this.handles;
    };
    const ticker = new Ticker({
      request: ask,
      cancel: (handle) => void this.queue.delete(handle),
      later: (callback) => ask(callback),
      clear: (handle) => void this.queue.delete(handle),
      now: () => this.now,
      hidden: () => this.hidden,
      onVisibility: (listener) => {
        this.turn = listener;
        return () => undefined;
      },
    });
    const env: StageEnv = {
      ticker,
      watchdog: new Watchdog(this.store),
      capabilities: () => CAPABLE,
      canvas: () => document.createElement("canvas"),
      pixelRatio: () => 1,
      observeSize: (_element, listener) => {
        this.resize = listener;
        listener(640, 360);
        return () => undefined;
      },
      observeView: (_element, listener) => {
        this.view = listener;
        return () => undefined;
      },
      now: () => this.now,
    };
    this.stage = new Stage(this.container, { ...options, hub: this.hub, env: { ...env, ...options.env } });
  }

  get asked(): number {
    return this.queue.size;
  }

  /** The browser says the page is hidden, or back. */
  hide(hidden: boolean): void {
    this.hidden = hidden;
    this.turn();
  }

  /** `count` frames of the screen, `ms` apart. Frames nobody asked for do nothing. */
  frames(count: number, ms = 1000 / 60): void {
    for (let i = 0; i < count; i += 1) {
      this.now += ms;
      if (this.clock.isPlaying) this.clock.time += ms / 1000;
      const callbacks = [...this.queue.values()];
      this.queue.clear();
      for (const callback of callbacks) callback(this.now);
    }
  }
}
