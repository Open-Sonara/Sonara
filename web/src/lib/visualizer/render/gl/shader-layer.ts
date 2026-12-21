/**
 * Layers that are a fragment shader. The type's parameters arrive as uniforms by themselves, `u_` before the key:
 *   number, integer → float · boolean → float 0/1 · choice → int (its place in the list) · color → vec4 (not
 *   premultiplied) · gradient → sampler2D for `pick()` · image → sampler2D for `picture()`, with `vec2 u_<key>_size`
 *   (0 without one) · band → float, the level of that range now
 * `uPhase` is time that runs with the parameter `speed`, if there is one, and never jumps when it changes.
 */
import { bandLevel } from "../../analysis/features";
import type { ParamReader } from "../../scene/params";
import type { ParamList, ParamSpec } from "../../scene/schema";
import type { LayerEnv, LayerInstance, LayerModule, StageMedia, UpdateContext } from "../types";
import type { QualitySettings } from "../quality";
import type { Program } from "./program";
import type { GlScope } from "./scope";
import type { GlTexture, PingPong, RenderTarget } from "./targets";

/** A picture drawn before the main one, in its own size, that later passes read as `uniform sampler2D <name>`. */
export interface ShaderPass {
  name: string;
  fragment: string;
  /** Of the layer's size: a number, or worked out from the quality. */
  scale?: number | ((quality: QualitySettings) => number);
  /**
   * The pass can read its own last frame under its own name (trails, simulations, averages over time). The first time
   * it is empty: an alpha of 0 says so.
   */
  feedback?: boolean;
}

export interface ShaderLayerOptions<P extends ParamList = ParamList> {
  /** Defines `vec4 draw(vec2 uv)`. */
  fragment: string | ((env: LayerEnv<P>) => string);
  passes?: ShaderPass[];
  /** GLSL before every pass: helper functions they share. */
  common?: string;
  /** Resolution, depth … (see `LayerInstance.target`), asked when the quality changes. */
  target?: (quality: QualitySettings) => LayerInstance["target"];
}

export function uniformLines(specs: ParamList): string {
  const lines = ["uniform float uPhase;"];
  for (const spec of specs) {
    const name = `u_${spec.key}`;
    if (spec.type === "number" || spec.type === "integer" || spec.type === "boolean" || spec.type === "band") lines.push(`uniform float ${name};`);
    else if (spec.type === "choice") lines.push(`uniform int ${name};`);
    else if (spec.type === "color") lines.push(`uniform vec4 ${name};`);
    else if (spec.type === "gradient") lines.push(`uniform sampler2D ${name};`);
    else if (spec.type === "image") lines.push(`uniform sampler2D ${name};\nuniform vec2 ${name}_size;`);
  }
  return `${lines.join("\n")}\n`;
}

interface Picture {
  key: string;
  ref: string;
  texture: GlTexture | null;
}

/** Turns parameters into uniforms. Also useful for layers with programs of their own (particles, meshes). */
export class ParamUniforms {
  private readonly specs: { spec: ParamSpec; name: string }[];
  private readonly sizes: string[];
  // Lists, not maps: walking a map every frame makes garbage.
  private readonly gradients: { key: string; texture: GlTexture; version: number }[] = [];
  private readonly images: Picture[] = [];

  constructor(
    private readonly scope: GlScope,
    private readonly params: ParamReader,
    private media: StageMedia,
    private readonly maxImage: number,
  ) {
    this.specs = params.list.filter((s) => s.type !== "text" && s.type !== "code").map((spec) => ({ spec, name: `u_${spec.key}` }));
    this.sizes = this.specs.map(({ name }) => `${name}_size`);
    for (const { spec } of this.specs) {
      if (spec.type === "gradient") this.gradients.push({ key: spec.key, texture: scope.texture({ width: 256, height: 1 }, new Uint8Array(1024)), version: -1 });
      else if (spec.type === "image") this.images.push({ key: spec.key, ref: "", texture: null });
    }
  }

  /** Once per frame: uploads what changed, starts loading images. */
  update(media: StageMedia): void {
    this.media = media;
    for (let i = 0; i < this.gradients.length; i += 1) {
      const held = this.gradients[i];
      const table = this.params.gradient(held.key);
      if (table.version === held.version) continue;
      held.version = table.version;
      this.scope.upload(held.texture, table.data);
    }
    for (let i = 0; i < this.images.length; i += 1) {
      const held = this.images[i];
      const ref = this.params.str(held.key);
      if (ref !== held.ref) this.load(held, ref);
    }
  }

  private load(held: Picture, ref: string): void {
    held.ref = ref;
    this.scope.free(held.texture);
    held.texture = null;
    if (!ref.startsWith("asset:")) return;
    void this.media.image(ref.slice(6)).then(
      (bitmap) => {
        if (bitmap && !this.scope.disposed && !this.scope.context.lost && held.ref === ref) held.texture = this.scope.image(bitmap, { maxSize: this.maxImage, mipmaps: true, wrap: "mirror" });
      },
      () => undefined,
    );
  }

  /** A gradient parameter as a texture. */
  table(key: string): GlTexture | null {
    for (let i = 0; i < this.gradients.length; i += 1) if (this.gradients[i].key === key) return this.gradients[i].texture;
    return null;
  }
  /** An image parameter, first row at v = 0; null = none, or still loading. */
  picture(key: string): GlTexture | null {
    let held: Picture | null = null;
    for (let i = 0; i < this.images.length; i += 1) if (this.images[i].key === key) held = this.images[i];
    const { shared } = this.scope.context;
    return held?.ref === "artwork" ? (shared.hasArtwork ? shared.artwork : null) : (held?.texture ?? null);
  }

  /** Sets the uniforms of a program that is in use. */
  apply(program: Program, ctx: UpdateContext, phase: number): void {
    const { params } = this;
    program.f("uPhase", phase);
    for (let i = 0; i < this.specs.length; i += 1) {
      const { spec, name } = this.specs[i];
      if (!program.has(name)) continue;
      switch (spec.type) {
        case "number":
        case "integer":
          program.f(name, params.num(spec.key));
          break;
        case "boolean":
          program.f(name, params.bool(spec.key) ? 1 : 0);
          break;
        case "choice":
          program.i(name, Math.max(0, indexOf(spec.choices, params.str(spec.key))));
          break;
        case "color": {
          const c = params.color(spec.key);
          program.f(name, c[0], c[1], c[2], c[3]);
          break;
        }
        case "gradient":
          program.t(name, this.table(spec.key));
          break;
        case "image": {
          const texture = this.picture(spec.key);
          program.t(name, texture ?? this.scope.context.shared.empty).f(this.sizes[i], texture?.width ?? 0, texture?.height ?? 0);
          break;
        }
        case "band": {
          const { from, to } = params.band(spec.key);
          program.f(name, bandLevel(ctx.frame, from, to));
          break;
        }
      }
    }
  }
}

function indexOf(choices: readonly { value: string }[], value: string): number {
  for (let i = 0; i < choices.length; i += 1) if (choices[i].value === value) return i;
  return -1;
}

interface RunningPass {
  pass: ShaderPass;
  program: Program;
  buffers: PingPong | null;
  target: RenderTarget | null;
}

class ShaderInstance implements LayerInstance {
  target: LayerInstance["target"];
  private readonly uniforms: ParamUniforms;
  private readonly hasSpeed: boolean;
  private phase: number;
  private ctx: UpdateContext | null = null;
  private quality: QualitySettings;

  constructor(
    private readonly env: LayerEnv,
    private readonly scope: GlScope,
    private readonly main: Program,
    private readonly passes: RunningPass[],
    private readonly options: ShaderLayerOptions,
  ) {
    this.uniforms = new ParamUniforms(scope, env.params, env.media, env.quality.textureSize);
    this.hasSpeed = env.params.spec("speed")?.type === "number";
    // Every layer starts somewhere else, so two of a kind don't move alike.
    this.phase = env.seed * 100;
    this.quality = env.quality;
    this.target = options.target?.(env.quality);
  }

  update(ctx: UpdateContext): void {
    this.ctx = ctx;
    this.phase += ctx.dt * (this.hasSpeed ? this.env.params.num("speed") : 1);
    if (this.quality !== ctx.quality) {
      this.quality = ctx.quality;
      this.target = this.options.target?.(ctx.quality);
    }
    this.uniforms.update(ctx.media);
  }

  drawGl(target: RenderTarget): void {
    const { ctx, scope } = this;
    if (!ctx) return;
    for (let i = 0; i < this.passes.length; i += 1) {
      const p = this.passes[i];
      const scale = typeof p.pass.scale === "function" ? p.pass.scale(this.quality) : (p.pass.scale ?? 1);
      const width = Math.max(1, Math.round(target.width * scale));
      const height = Math.max(1, Math.round(target.height * scale));
      if (p.pass.feedback) {
        p.buffers ??= scope.pingPong({ width, height, format: "rgba16f" });
        scope.rescale(p.buffers, width, height);
      } else {
        p.target ??= scope.target({ width, height, format: "rgba16f" });
        scope.resize(p.target, width, height);
      }
      this.run(p.program, ctx, p.buffers ? p.buffers.write : p.target!);
      p.buffers?.swap();
    }
    this.run(this.main, ctx, target);
  }

  private run(program: Program, ctx: UpdateContext, target: RenderTarget): void {
    program.use();
    this.uniforms.apply(program, ctx, this.phase);
    for (let i = 0; i < this.passes.length; i += 1) {
      const { pass, buffers, target: single } = this.passes[i];
      const texture = buffers ? buffers.read.texture : single?.texture;
      if (texture) program.t(pass.name, texture);
    }
    this.scope.draw(program, target);
  }

  dispose(): void {
    // The scope frees everything.
  }
}

/** Makes a layer module of a shader. Compiler errors reject `create` with a `ShaderError`. */
export function shaderLayer<P extends ParamList>(options: ShaderLayerOptions<P>): LayerModule {
  return {
    async create(plain) {
      const env = plain as unknown as LayerEnv<P>;
      const scope = env.gl;
      if (!scope) throw new Error("This layer needs WebGL 2.");
      const passes = options.passes ?? [];
      const samplers = passes.length ? `uniform sampler2D ${passes.map((p) => p.name).join(", ")};\n` : "";
      const before = `${uniformLines(env.params.list)}${samplers}${options.common ?? ""}`;
      const fragment = typeof options.fragment === "function" ? options.fragment(env) : options.fragment;
      const [main, ...programs] = await Promise.all([scope.program(fragment, { before, label: "main" }), ...passes.map((p) => scope.program(p.fragment, { before, label: p.name }))]);
      return new ShaderInstance(
        plain,
        scope,
        main,
        passes.map((pass, i) => ({ pass, program: programs[i], buffers: null, target: null })),
        options as unknown as ShaderLayerOptions,
      );
    },
  };
}
