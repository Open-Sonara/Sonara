/** What the code of a shader layer reads, set as uniforms before each pass: Sonara's own kind of code. */
import { ParamUniforms } from "../../render/gl/shader-layer";
import type { Program } from "../../render/gl/program";
import type { GlScope } from "../../render/gl/scope";
import type { GlTexture, RenderTarget } from "../../render/gl/targets";
import type { LayerEnv, UpdateContext } from "../../render/types";
import type { PlanPass, ShaderPlan } from "./common";
import { fromSlot, type DeclaredParam } from "./declare";

export type FeedEnv = Pick<LayerEnv, "params" | "media" | "quality">;

export interface Feed {
  /** Once per frame. `phase`: seconds that run with the layer's speed. */
  update(ctx: UpdateContext, phase: number): void;
  /** Before the first pass: pictures that have to be drawn themselves. */
  prepare?(target: RenderTarget): void;
  /** Into a program that is in use, before it draws into `target`. */
  apply(program: Program, pass: PlanPass, target: RenderTarget): void;
  /** Set by the layer: what a pass drew last. */
  picture?: (name: string) => GlTexture | null;
}

/** The values the code declared itself, under their own names. */
export class DeclaredUniforms {
  constructor(
    private readonly env: FeedEnv,
    private readonly params: readonly DeclaredParam[],
    private readonly table: (slot: string) => GlTexture | null,
    private readonly picture: (slot: string) => GlTexture | null,
    private readonly empty: GlTexture,
  ) {}

  /** `event`: whether something just happened, for inputs that wait for it. */
  apply(program: Program, event: boolean): void {
    const { params: values } = this.env;
    for (let i = 0; i < this.params.length; i += 1) {
      const p = this.params[i];
      if (!program.has(p.name)) continue;
      switch (p.type) {
        case "float":
          program.f(p.name, fromSlot(p, values.num(p.slots[0])));
          break;
        case "vec2":
          program.f(p.name, fromSlot(p, values.num(p.slots[0])), fromSlot(p, values.num(p.slots[1]), 1));
          break;
        case "event":
          program.i(p.name, event ? 1 : 0);
          break;
        case "color": {
          const c = values.color(p.slots[0]);
          if (p.size === 3) program.f(p.name, c[0], c[1], c[2]);
          else program.f(p.name, c[0], c[1], c[2], c[3]);
          break;
        }
        case "gradient":
          program.t(p.name, this.table(p.slots[0]) ?? this.empty);
          break;
        case "image":
          program.t(p.name, this.picture(p.slots[0]) ?? this.empty);
          break;
        default:
          program.i(p.name, fromSlot(p, values.num(p.slots[0])));
      }
    }
  }
}

export class OwnFeed implements Feed {
  private readonly uniforms: ParamUniforms;
  private readonly declared: DeclaredUniforms;
  private readonly bands = new Float32Array(32);
  private ctx: UpdateContext | null = null;
  private phase = 0;

  constructor(env: FeedEnv, scope: GlScope, plan: ShaderPlan) {
    this.uniforms = new ParamUniforms(scope, env.params, env.media, env.quality.textureSize);
    this.declared = new DeclaredUniforms(
      env,
      plan.params,
      (slot) => this.uniforms.table(slot),
      (slot) => this.uniforms.picture(slot),
      scope.context.shared.empty,
    );
  }

  update(ctx: UpdateContext, phase: number): void {
    this.ctx = ctx;
    this.phase = phase;
    this.uniforms.update(ctx.media);
    const { bands, lift } = ctx.frame;
    for (let i = 0; i < this.bands.length; i += 1) this.bands[i] = bands[i] > 0 ? Math.max(0, Math.min(1, bands[i] + lift)) : 0;
  }

  apply(program: Program): void {
    this.uniforms.apply(program, this.ctx!, this.phase);
    this.declared.apply(program, false);
    if (program.has("uBands")) program.v("uBands", this.bands, 1);
  }
}
