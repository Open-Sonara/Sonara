/**
 * Effects that are one shader over the finished picture, with a version for Canvas 2D where that is possible. The body
 * defines `vec4 draw(vec2 uv)` and reads the picture with `source(uv)`; the type's parameters arrive as `u_<key>`, as in
 * layers. Effects with more passes use `EffectUniforms` by themselves.
 */
import type { ParamReader } from "../scene/params";
import type { ParamList } from "../scene/schema";
import type { Program } from "./gl/program";
import type { GlScope } from "./gl/scope";
import { ParamUniforms, uniformLines } from "./gl/shader-layer";
import type { GlTexture, RenderTarget } from "./gl/targets";
import type { EffectEnv, EffectInstance, EffectModule, Size, StageMedia, UpdateContext } from "./types";

export const SOURCE = `uniform sampler2D uSource;
vec4 source(vec2 uv) { return texture(uSource, uv); }
/** Beyond the edge it goes on mirrored. */
vec4 sourceMirrored(vec2 uv) { return texture(uSource, 1.0 - abs(1.0 - mod(uv, 2.0))); }
`;

/** Parameters as uniforms, and time that runs with a parameter `speed`. */
export class EffectUniforms {
  ctx!: UpdateContext;
  phase = 0;
  private readonly uniforms: ParamUniforms;
  private readonly hasSpeed: boolean;

  constructor(
    private readonly params: ParamReader,
    scope: GlScope,
    maxImage: number,
  ) {
    // No effect loads images; what the app shows comes with every frame.
    this.uniforms = new ParamUniforms(scope, params, null as unknown as StageMedia, maxImage);
    this.hasSpeed = params.spec("speed")?.type === "number";
  }

  update(ctx: UpdateContext): void {
    this.ctx = ctx;
    this.phase += ctx.dt * (this.hasSpeed ? this.params.num("speed") : 1);
    this.uniforms.update(ctx.media);
  }

  use(program: Program, source: GlTexture): Program {
    program.use();
    this.uniforms.apply(program, this.ctx, this.phase);
    return program.t("uSource", source);
  }
}

/** `uniform` lines and `source()` for the passes of an effect. */
export const effectHead = (params: ParamList) => `${uniformLines(params)}${SOURCE}`;

/** Canvases an effect needs beside the picture; they stay for the next frame. */
export class Scratch {
  private readonly list: CanvasRenderingContext2D[] = [];

  /** The n-th one, empty, in this size. */
  get(n: number, width: number, height: number): CanvasRenderingContext2D {
    const ctx = this.keep(n, width, height);
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, ctx.canvas.width, ctx.canvas.height);
    ctx.globalAlpha = 1;
    ctx.globalCompositeOperation = "source-over";
    return ctx;
  }

  /** The same with what it held, unless its size changes. */
  keep(n: number, width: number, height: number): CanvasRenderingContext2D {
    let ctx = this.list[n];
    if (!ctx) {
      const made = document.createElement("canvas").getContext("2d");
      if (!made) throw new Error("This browser gives no 2D canvas.");
      this.list[n] = ctx = made;
    }
    const w = Math.max(1, Math.round(width));
    const h = Math.max(1, Math.round(height));
    if (ctx.canvas.width !== w || ctx.canvas.height !== h) {
      ctx.canvas.width = w;
      ctx.canvas.height = h;
    }
    return ctx;
  }

  dispose(): void {
    for (const ctx of this.list) if (ctx) ctx.canvas.width = ctx.canvas.height = 0;
    this.list.length = 0;
  }
}

/**
 * A soft copy without `ctx.filter`, which Safari doesn't have: made smaller in steps of two, so nothing flickers, and
 * drawn large again by whoever uses it. `radius` in pixels of the source. Uses scratch canvases from `n` on.
 */
export function softCopy(scratch: Scratch, n: number, source: HTMLCanvasElement, radius: number): HTMLCanvasElement {
  let from = source;
  let { width, height } = source;
  for (let k = Math.min(6, Math.max(1, Math.round(Math.log2(Math.max(2, radius))))), i = 0; i < k; i += 1) {
    if (Math.min(width, height) <= 8) break;
    width = Math.max(4, Math.round(width / 2));
    height = Math.max(4, Math.round(height / 2));
    const to = scratch.get(n + i, width, height);
    to.imageSmoothingEnabled = true;
    to.imageSmoothingQuality = "low";
    to.drawImage(from, 0, 0, width, height);
    from = to.canvas;
  }
  return from;
}

export interface FlatTools<P extends ParamList> {
  params: ParamReader<P>;
  ctx: UpdateContext;
  scratch: Scratch;
  /** Seconds that run with the parameter `speed`. */
  phase: number;
}

/** Draws `source` with the effect onto an empty canvas of the same size. */
export type FlatDraw<P extends ParamList> = (to: CanvasRenderingContext2D, source: HTMLCanvasElement, size: Size, tools: FlatTools<P>) => void;

export interface PassEffectOptions<P extends ParamList> {
  /** GLSL that defines `vec4 draw(vec2 uv)`. */
  fragment: string;
  /** False: nothing to do with these values, the pass is skipped. */
  active?(params: ParamReader<P>): boolean;
  flat?: FlatDraw<P>;
}

class PassEffect<P extends ParamList> implements EffectInstance {
  active = true;
  private readonly uniforms: EffectUniforms;

  constructor(
    private readonly env: EffectEnv<P>,
    private readonly program: Program,
    private readonly options: PassEffectOptions<P>,
  ) {
    this.uniforms = new EffectUniforms(env.params as unknown as ParamReader, env.gl!, env.quality.textureSize);
  }

  update(ctx: UpdateContext): void {
    this.uniforms.update(ctx);
    this.active = this.options.active?.(this.env.params) ?? true;
  }
  drawGl(input: GlTexture, output: RenderTarget): void {
    this.env.gl!.draw(this.uniforms.use(this.program, input), output);
  }
  dispose(): void {
    // The scope frees everything.
  }
}

class FlatEffect<P extends ParamList> implements EffectInstance {
  active = true;
  private readonly tools: FlatTools<P>;

  constructor(
    env: EffectEnv<P>,
    private readonly options: PassEffectOptions<P>,
  ) {
    this.tools = { params: env.params, ctx: null as unknown as UpdateContext, scratch: new Scratch(), phase: 0 };
  }

  update(ctx: UpdateContext): void {
    const { tools } = this;
    const params = tools.params as unknown as ParamReader;
    tools.ctx = ctx;
    tools.phase += ctx.dt * (params.has("speed") ? params.num("speed") : 1);
    this.active = this.options.active?.(tools.params) ?? true;
  }
  draw2d(to: CanvasRenderingContext2D, source: HTMLCanvasElement, size: Size): void {
    this.options.flat?.(to, source, size, this.tools);
  }
  dispose(): void {
    this.tools.scratch.dispose();
  }
}

export function flatEffect<P extends ParamList>(env: EffectEnv, options: Omit<PassEffectOptions<P>, "fragment">): EffectInstance {
  return new FlatEffect(env as unknown as EffectEnv<P>, { fragment: "", ...options });
}

/** Makes an effect module of a shader and, where there is one, of its Canvas 2D version. */
export function passEffect<P extends ParamList>(options: PassEffectOptions<P>): EffectModule {
  return {
    async create(plain) {
      const env = plain as unknown as EffectEnv<P>;
      if (!env.gl) return new FlatEffect(env, options);
      const program = await env.gl.program(options.fragment, { before: effectHead(env.params.list), label: "effect" });
      return new PassEffect(env, program, options);
    },
  };
}
