/**
 * Runs the code of a shader layer: up to four passes, each with its own target, a grid of points if the code moves one,
 * and its own last picture where it asks for that. What the code may contain is checked before (plan.ts), how heavy it
 * is gets measured (probe.ts); a watchdog and the quality scaler stand behind both.
 */
import { vertexSource } from "../../render/gl/glsl";
import { type Program, Refusal, ShaderError } from "../../render/gl/program";
import type { GlScope } from "../../render/gl/scope";
import { uniformLines } from "../../render/gl/shader-layer";
import type { GlTexture, PingPong, RenderTarget } from "../../render/gl/targets";
import { SceneUniforms } from "../../render/gl/uniforms";
import type { QualitySettings } from "../../render/quality";
import type { LayerEnv, LayerInstance, LayerModule, Size, UpdateContext } from "../../render/types";
import { rangeOf, type Range, type Token } from "../../scene/shader-check";
import { fromSlot } from "./declare";
import { type Feed, OwnFeed } from "./feed";
import { planShader, type PlanPass, type ShaderPlan } from "./plan";
import { measure, sampleContext, scaleFor } from "./probe";
import type { PARAMS } from "./spec";

type Env = LayerEnv<typeof PARAMS>;

const COPY = "uniform sampler2D uSource;\nvec4 draw(vec2 uv) { return texture(uSource, uv); }\n";
/** Frames between two looks at how long the graphics card really takes. */
const LOOK_EVERY = 45;

/** Part of the resolution for a quality level: code in general has no other knob than how many pixels it paints. */
const detailScale = ({ shaderSteps }: QualitySettings) => (shaderSteps < 0.5 ? 0.6 : shaderSteps < 0.8 ? 0.8 : 1);

interface Step {
  pass: PlanPass;
  program: Program;
  /** Kept between frames: `buffers` when it reads its own last picture. */
  buffers: PingPong | null;
  single: RenderTarget | null;
  /** Drawn into the layer's target itself. */
  direct: boolean;
}

class CodeLayer implements LayerInstance {
  target: LayerInstance["target"];
  /** How much of the resolution fits this device, 0.25–1. */
  part = 1;
  private readonly steps: Step[];
  private phase: number;
  private quality: QualitySettings;
  private size: Size;
  private frames = 0;
  private readonly sizes = new Map<Token[], { width: number; height: number; value: number }>();

  constructor(
    private readonly env: Env,
    private readonly scope: GlScope,
    private readonly plan: ShaderPlan,
    programs: readonly Program[],
    private readonly copy: Program | null,
    private readonly feed: Feed,
    /** Milliseconds per pixel, as measured. */
    private cost: number,
  ) {
    this.steps = plan.passes.map((pass, i) => ({ pass, program: programs[i], buffers: null, single: null, direct: i === plan.passes.length - 1 && !pass.feedback && pass.name === "main" }));
    // Two layers of a kind don't move alike; shaders from elsewhere expect to begin at 0.
    this.phase = plan.dialect === "sonara" ? env.seed * 100 : 0;
    this.quality = env.quality;
    this.size = env.size;
    feed.picture = (name) => this.picture(name);
    this.fit();
  }

  private fit(): void {
    const detail = detailScale(this.quality);
    const pixels = this.size.width * this.size.height * detail * detail;
    this.part = scaleFor(this.cost, pixels, this.quality.maxFps) || 0.25;
    this.target = { scale: detail * this.part, ...(this.plan.grid ? { depth: true, samples: 4 } : {}) };
  }

  update(ctx: UpdateContext): void {
    this.phase += ctx.dt * this.env.params.num("speed");
    if (this.quality !== ctx.quality) {
      this.quality = ctx.quality;
      this.fit();
    }
    this.frames += 1;
    if (this.part < 1 && this.frames % LOOK_EVERY === 0) this.look();
    this.feed.update(ctx, this.phase);
  }

  /** A graphics card that was half asleep during the measuring is faster than it said: a whole frame is the proof. */
  private look(): void {
    const { ms } = this.scope.context.timer;
    const drawn = this.size.width * this.size.height * (this.target?.scale ?? 1) ** 2;
    if (ms === null || !(ms / drawn < this.cost)) return;
    this.cost = ms / drawn;
    this.fit();
  }

  resize(size: Size): void {
    this.size = size;
    this.fit();
  }

  private picture(name: string): GlTexture | null {
    for (let i = 0; i < this.steps.length; i += 1) {
      const { pass, buffers, single } = this.steps[i];
      if (pass.name === name) return buffers?.read.texture ?? single?.texture ?? null;
    }
    return null;
  }

  drawGl(target: RenderTarget): void {
    const { scope, steps } = this;
    this.feed.prepare?.(target);
    for (let i = 0; i < steps.length; i += 1) {
      const step = steps[i];
      this.run(step, step.direct ? target : this.room(step, target));
      step.buffers?.swap();
    }
    const last = steps[steps.length - 1];
    if (last.direct || !this.copy) return;
    this.copy.use().t("uSource", (last.buffers?.read ?? last.single)?.texture ?? null);
    scope.draw(this.copy, target);
  }

  /** The target of a pass, in the size it wants. */
  private room(step: Step, target: RenderTarget): RenderTarget {
    const { scope } = this;
    const { scale, size, feedback } = step.pass;
    const width = size?.width ? this.length(size.width, target, target.width) : Math.max(1, Math.round(target.width * scale));
    const height = size?.height ? this.length(size.height, target, target.height) : Math.max(1, Math.round(target.height * scale));
    if (feedback) {
      step.buffers ??= scope.pingPong({ width, height, format: "rgba16f" });
      scope.rescale(step.buffers, width, height);
      return step.buffers.write;
    }
    step.single ??= scope.target({ width, height, format: "rgba16f" });
    scope.resize(step.single, width, height);
    return step.single;
  }

  /** ISF: a size as a sum. Worked out again when the picture's size changes, and now and then for its other numbers. */
  private length(sum: Token[], target: RenderTarget, otherwise: number): number {
    let known = this.sizes.get(sum);
    if (!known) this.sizes.set(sum, (known = { width: 0, height: 0, value: 1 }));
    if (known.width === target.width && known.height === target.height && this.frames % LOOK_EVERY !== 0) return known.value;
    known.width = target.width;
    known.height = target.height;
    const [least] = rangeOf(sum, (name): Range | undefined => {
      if (name === "$WIDTH") return [target.width, target.width];
      if (name === "$HEIGHT") return [target.height, target.height];
      const param = this.plan.params.find((p) => `$${p.name}` === name && (p.type === "float" || p.type === "choice"));
      const value = param && fromSlot(param, this.env.params.num(param.slots[0] as "p1"));
      return value === undefined ? undefined : [value, value];
    });
    const most = Math.min(4096, this.scope.caps.maxTexture);
    known.value = Number.isFinite(least) ? Math.max(1, Math.min(most, Math.floor(least))) : otherwise;
    return known.value;
  }

  private run(step: Step, out: RenderTarget): void {
    const { scope, steps, plan } = this;
    const { program, pass } = step;
    program.use();
    this.feed.apply(program, pass, out);
    for (let i = 0; i < steps.length; i += 1) {
      const { name } = steps[i].pass;
      // What is being drawn can't be read at the same time, unless there are two of it.
      if (name !== "main" && program.has(name)) program.t(name, (steps[i] !== step || step.buffers ? this.picture(name) : null) ?? scope.context.shared.empty);
    }
    if (pass.feedback && plan.dialect === "sonara") program.t("uPrevious", step.buffers!.read.texture);
    if (plan.grid && pass.name === "main") this.mesh(program, out);
    else scope.draw(program, out);
  }

  private mesh(program: Program, out: RenderTarget): void {
    const { scope } = this;
    const { gl } = scope;
    const detail = Math.min(1, 0.4 + 0.6 * this.quality.detail3d);
    const columns = Math.max(1, Math.round(this.plan.grid!.columns * detail));
    const rows = Math.max(1, Math.round(this.plan.grid!.rows * detail));
    scope.bind(out);
    if (out.depth) gl.enable(gl.DEPTH_TEST);
    program.f("uResolution", out.width, out.height).i2("uGrid", columns, rows);
    gl.drawArrays(gl.TRIANGLES, 0, columns * rows * 6);
    gl.disable(gl.DEPTH_TEST);
  }

  dispose(): void {
    // The scope frees everything.
  }
}

function hash(text: string): number {
  let h = 5381;
  for (let i = 0; i < text.length; i += 1) h = (Math.imul(h, 33) ^ text.charCodeAt(i)) >>> 0;
  return h;
}

export const create: LayerModule["create"] = async (plain) => {
  const env = plain as unknown as Env;
  const { gl: scope } = env;
  if (!scope) throw new Error("This layer needs WebGL 2.");
  const code = env.params.str("code");
  const plan = planShader(code, uniformLines(env.params.list));
  if (plan.issues.length) throw new ShaderError(plan.issues.map(({ line, message }) => ({ line, message })), "main");

  const vertex = plan.grid ? vertexSource(plan.grid.body, plan.grid.before) : null;
  const last = plan.passes[plan.passes.length - 1];
  const [copy, ...programs] = await Promise.all([
    last.feedback || last.name !== "main" ? scope.program(COPY) : null,
    ...plan.passes.map(({ body, before, main, raw, name }) => scope.program(body, { before, main, raw, label: name, ...(vertex && name === "main" ? { vertex: vertex.source, vertexLines: vertex.headerLines } : {}) })),
  ]);
  const make = async (own: GlScope, cost: number) => {
    const feed = plan.dialect === "sonara" ? new OwnFeed(plain, own, plan) : await (await import("./foreign")).foreignFeed(plain, own, plan);
    return new CodeLayer(env, own, plan, programs as Program[], copy, feed, cost);
  };

  const { width, height } = env.size;
  const detail = detailScale(env.quality);
  const trial = scope.context.scope("probe");
  let cost: number;
  try {
    const sample = sampleContext(env);
    const uniforms = new SceneUniforms(trial, env.seed);
    const layer = await make(trial, 0);
    const { shared } = scope.context;
    const ready = () => {
      uniforms.write(sample, shared, 1);
      uniforms.bind(shared);
      layer.update(sample);
    };
    cost = await measure(trial, `${code.length}:${hash(code)}:${env.quality.shaderSteps}`, ready, (target) => layer.drawGl(target));
  } finally {
    trial.dispose();
  }
  if (scaleFor(cost, width * height * detail * detail, env.quality.maxFps) === 0) throw new Refusal("it’s too slow for this device.");
  const layer = await make(scope, cost);
  if (layer.part <= 0.5) env.report(`This shader is heavy for this device: it’s drawn with ${Math.round(layer.part * 100)} % of the resolution.`);
  return layer;
};
