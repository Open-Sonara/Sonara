/**
 * Puts a scene together on the graphics card: each layer in its own target (or its 2D canvas as a texture), then placed,
 * masked and blended onto the picture, then the effects, then the safety pass. Everything is premultiplied sRGB, in half
 * floats where the card can, so soft gradients don't band and bright layers may add up beyond white.
 */
import { BLENDS } from "../scene/common";
import type { Compositor, Drawing, FrameInput } from "./compositor";
import { newSurface, sizeSurface, visible } from "./compositor";
import { GlContext } from "./gl/context";
import type { Program } from "./gl/program";
import type { GlScope } from "./gl/scope";
import type { GlTexture, RenderTarget } from "./gl/targets";
import { FinalPass } from "./safety-gl";
import type { RunEffect, RunLayer, SceneRun } from "./run";
import type { TransitionModule } from "./types";

/** One layer onto the picture. `uBackdrop` is only read by blend modes the hardware doesn't have. */
const PLACE = `
uniform sampler2D uLayer, uBackdrop, uMaskLayer;
uniform vec4 uPlace;      // x, y, scale, stretch
uniform float uTurn, uOpacity;
uniform int uBlend, uMask, uInvert, uFlipped, uMaskFlipped;
uniform vec2 uMaskShape;  // size, softness

vec4 sampleLayer(sampler2D s, vec2 uv, int flipped) { return texture(s, flipped == 1 ? vec2(uv.x, 1.0 - uv.y) : uv); }

float maskAt(vec2 uv, vec2 screen) {
  float aspect = uResolution.x / uResolution.y;
  float shorter = min(aspect, 1.0);
  vec2 p = (uv * 2.0 - 1.0) * vec2(aspect, 1.0);
  float soft = max(uMaskShape.y * shorter, 1.5 / uResolution.y);
  float m = 1.0;
  if (uMask == 1) m = 1.0 - smoothstep(-soft, soft, length(p) - uMaskShape.x * shorter);
  else if (uMask == 2) {
    float corner = 0.12 * shorter * min(uMaskShape.x, 1.0);
    vec2 q = abs(p) - uMaskShape.x * vec2(aspect, 1.0) + corner;
    m = 1.0 - smoothstep(-soft, soft, length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - corner);
  } else if (uMask == 3) {
    vec2 q = uMaskShape.x * vec2(aspect, 1.0) - abs(p);
    m = smoothstep(0.0, max(0.02, uMaskShape.y * 2.0) * shorter, min(q.x, q.y));
  } else if (uMask == 4) {
    vec2 box = uMaskShape.x * shorter * vec2(uArtworkAspect, 1.0) / max(uArtworkAspect, 1.0);
    vec4 c = artwork(p / max(box, 0.01) * 0.5 + 0.5);
    m = uHasArtwork > 0.5 ? smoothstep(0.0, 1.0, luma(c.rgb) * 1.25) : 1.0;
  } else if (uMask == 5) m = clamp(sampleLayer(uMaskLayer, screen, uMaskFlipped).a, 0.0, 1.0);
  return uInvert == 1 ? 1.0 - m : m;
}

float softLight(float b, float s) {
  if (s <= 0.5) return b - (1.0 - 2.0 * s) * b * (1.0 - b);
  float d = b <= 0.25 ? ((16.0 * b - 12.0) * b + 4.0) * b : sqrt(b);
  return b + (2.0 * s - 1.0) * (d - b);
}
vec3 hardLight(vec3 b, vec3 s) { return mix(2.0 * b * s, 1.0 - 2.0 * (1.0 - b) * (1.0 - s), step(0.5, s)); }
/** The usual formulas (W3C compositing), on plain colors. */
vec3 blended(vec3 b, vec3 s) {
  if (uBlend == 3) return b * s;
  if (uBlend == 4) return hardLight(s, b);
  if (uBlend == 5) return vec3(softLight(b.r, s.r), softLight(b.g, s.g), softLight(b.b, s.b));
  if (uBlend == 6) return hardLight(b, s);
  if (uBlend == 7) return max(b, s);
  if (uBlend == 8) return min(b, s);
  if (uBlend == 9) return min(vec3(1.0), b / max(1.0 - s, 1e-3));
  if (uBlend == 10) return abs(b - s);
  if (uBlend == 11) return b + s - 2.0 * b * s;
  return s;
}

vec4 draw(vec2 uv) {
  float aspect = uResolution.x / uResolution.y;
  vec2 p = (uv * 2.0 - 1.0 - uPlace.xy) * vec2(aspect, 1.0);
  p = turned(uTurn) * p / (uPlace.z * vec2(uPlace.w, 1.0));
  vec2 at = p / vec2(aspect, 1.0) * 0.5 + 0.5;
  // The layer's own edge, one pixel soft, when it's turned or smaller than the picture.
  vec2 away = (abs(at - 0.5) - 0.5) * uResolution * uPlace.z;
  float inside = clamp(0.5 - max(away.x, away.y), 0.0, 1.0);
  if (uPlace == vec4(0.0, 0.0, 1.0, 1.0) && uTurn == 0.0) inside = 1.0;
  vec4 s = max(sampleLayer(uLayer, at, uFlipped), 0.0) * uOpacity * inside;
  if (uMask > 0) s *= maskAt(at, uv);
  if (uBlend < 3) return uBlend == 2 ? min(s, 1.0) : s;
  vec4 b = texture(uBackdrop, uv);
  vec3 cs = s.a > 0.0 ? min(s.rgb / s.a, 1.0) : vec3(0.0);
  vec3 cb = b.a > 0.0 ? min(b.rgb / b.a, 1.0) : vec3(0.0);
  return vec4(s.rgb * (1.0 - b.a) + b.rgb * (1.0 - s.a) + s.a * b.a * blended(cb, cs), s.a + b.a * (1.0 - s.a));
}
`;

const TRANSITION_HEAD = `
uniform sampler2D uFrom, uTo;
uniform float uProgress;
vec4 from(vec2 uv) { return texture(uFrom, uv); }
vec4 to(vec2 uv) { return texture(uTo, uv); }
`;
const TRANSITION_TAIL = `
vec4 draw(vec2 uv) { return transition(uv, uProgress); }
`;

const BLEND_CODE = new Map<string, number>(BLENDS.map((b, i) => [b.id, i]));
const MASK_CODE = { circle: 1, rounded: 2, gradient: 3, artwork: 4, layer: 5 } as const;

/** A layer's picture for this frame. */
interface Content {
  texture: GlTexture;
  /** Textures from a canvas have their first row at the top. */
  flipped: boolean;
  /** To give back when it's no longer needed. */
  target: RenderTarget | null;
}

export class GlCompositor implements Compositor {
  readonly backend = "webgl2";
  private readonly scope: GlScope;
  private place!: Program;
  private final!: FinalPass;
  private width = 1;
  private height = 1;
  private readonly transitions = new Map<TransitionModule, Promise<Program>>();
  private transition: { module: TransitionModule; program: Program } | null = null;
  private readonly contents = new Map<RunLayer, Content>();
  /** The old picture during a transition that doesn't draw both. */
  private frozen: RenderTarget | null = null;
  private frozenOf: SceneRun | null = null;

  private constructor(
    readonly canvas: HTMLCanvasElement,
    readonly context: GlContext,
  ) {
    this.scope = context.scope("compositor");
  }

  static async create(canvas: HTMLCanvasElement): Promise<GlCompositor | null> {
    const context = GlContext.open(canvas);
    if (!context) return null;
    const compositor = new GlCompositor(canvas, context);
    try {
      const [place, final] = await Promise.all([compositor.scope.program(PLACE, { label: "compositor" }), FinalPass.create(context)]);
      compositor.place = place;
      compositor.final = final;
      return compositor;
    } catch (error) {
      context.dispose();
      throw error;
    }
  }

  get gl(): GlContext {
    return this.context;
  }
  get gpuMs(): number | null {
    return this.context.timer.ms;
  }

  resize(width: number, height: number): void {
    if (this.width === width && this.height === height && this.canvas.width === width) return;
    this.width = width;
    this.height = height;
    this.canvas.width = width;
    this.canvas.height = height;
  }

  /** The picture is another one on purpose: the limiter starts anew. */
  reset(): void {
    this.final.reset();
  }

  async prepare(module: TransitionModule): Promise<void> {
    let ready = this.transitions.get(module);
    if (!ready) {
      ready = this.scope.program(module.fragment + TRANSITION_TAIL, { before: TRANSITION_HEAD, label: "transition" });
      this.transitions.set(module, ready);
    }
    this.transition = { module, program: await ready };
  }

  draw(drawing: Drawing, input: FrameInput): void {
    const { context } = this;
    context.timer.begin();
    context.reset();
    context.shared.update(input.frame, input.dt);
    context.shared.setArtwork(input.media.artwork, input.quality.textureSize);
    const picture = this.compose(drawing, input, this.width, this.height);
    context.reset();
    context.shared.bind(drawing.current.uniforms!.palette);
    this.final.run(picture.texture, this.width, this.height, input.safety, input.dt);
    context.pool.give(picture);
    context.timer.end();
    context.pool.sweep();
  }

  private compose(drawing: Drawing, input: FrameInput, width: number, height: number): RenderTarget {
    const { pool } = this.context;
    const { current, next, transition } = drawing;
    if (!next || !transition || this.transition?.module !== transition.module) {
      if (this.frozen) this.frozen = (pool.give(this.frozen), null);
      return this.scene(current, input, width, height);
    }
    let from: RenderTarget;
    if (transition.live) from = this.scene(current, input, width, height);
    else {
      if (this.frozen && (this.frozenOf !== current || this.frozen.width !== width || this.frozen.height !== height)) this.frozen = (pool.give(this.frozen), null);
      this.frozenOf = current;
      this.frozen ??= this.scene(current, input, width, height);
      from = this.frozen;
    }
    const to = this.scene(next, input, width, height);
    const out = pool.take(width, height);
    this.context.reset();
    next.uniforms!.bind(this.context.shared);
    this.transition.program.use().t("uFrom", from.texture).t("uTo", to.texture).f("uProgress", transition.progress);
    this.scope.draw(this.transition.program, out);
    if (from !== this.frozen) pool.give(from);
    pool.give(to);
    return out;
  }

  /** One preset, finished except for the safety pass. */
  private scene(run: SceneRun, input: FrameInput, width: number, height: number): RenderTarget {
    const { context, scope, contents } = this;
    const { pool, shared } = context;
    run.uniforms!.write(run.ctx, shared, input.safety.intensity);
    // Bound before anything is drawn, whether a layer draws or not: every program has the block, the last pass too,
    // and a driver refuses a draw without its buffer (one that went with a closed scene or a shader's trial included).
    run.uniforms!.bind(shared);
    let picture = pool.take(width, height);
    const ground = run.live.background.color("color");
    if (input.transparent) scope.clear(picture);
    else scope.clear(picture, ground[0] * ground[3], ground[1] * ground[3], ground[2] * ground[3], ground[3]);

    for (let i = 0; i < run.layers.length; i += 1) {
      const layer = run.layers[i];
      if (!visible(run, layer, input)) continue;
      const content = this.content(run, layer, input, width, height);
      if (!content) continue;
      const { mask } = layer.live.doc;
      let maskContent: Content | null = null;
      if (mask?.type === "layer") {
        const source = run.layers.find((l) => l.live.id === mask.layer);
        maskContent = source && !source.failed ? this.content(run, source, input, width, height) : null;
      }
      picture = this.put(run, layer, content, maskContent, picture);
      if (!layer.isMask) this.release(layer);
    }
    for (const layer of contents.keys()) this.release(layer);
    return this.passes(run, run.effects, input, picture);
  }

  private release(layer: RunLayer): void {
    const content = this.contents.get(layer);
    if (content?.target) this.context.pool.give(content.target);
    this.contents.delete(layer);
  }

  /** Lets a layer draw, once per frame. */
  private content(run: SceneRun, layer: RunLayer, input: FrameInput, width: number, height: number): Content | null {
    const known = this.contents.get(layer);
    if (known) return known;
    const { context, scope } = this;
    const { instance } = layer;
    const wanted = instance.target;
    const scale = wanted?.scale ?? 1;
    const w = Math.max(1, Math.round(width * scale));
    const h = Math.max(1, Math.round(height * scale));
    let content: Content | null = null;
    try {
      if (instance.drawGl) {
        const samples = input.quality.antialias ? (wanted?.samples ?? 0) : 0;
        const target = context.pool.take(w, h, "rgba16f", wanted?.depth ?? false, samples);
        content = { texture: target.texture, flipped: false, target };
        context.reset();
        run.uniforms!.bind(context.shared);
        scope.clear(target);
        instance.drawGl(target);
        if (samples > 0) {
          context.reset();
          scope.resolve(target);
        }
      } else if (instance.draw2d) {
        layer.surface ??= newSurface();
        const { surface } = layer;
        if (!surface) return null;
        const resized = sizeSurface(surface, w, h);
        if (resized || !surface.drawn || instance.dirty !== false) {
          surface.ctx.setTransform(1, 0, 0, 1, 0, 0);
          surface.ctx.clearRect(0, 0, w, h);
          surface.ctx.save();
          instance.draw2d(surface.ctx, { width: w, height: h, aspect: w / h, ratio: layer.size.ratio * scale });
          surface.ctx.restore();
          surface.texture = (layer.scope ?? scope).image(surface.canvas, { into: surface.texture });
          surface.drawn = true;
        }
        content = { texture: surface.texture!, flipped: true, target: null };
      }
      if (!content) return null;
      for (const effect of layer.effects) if (run.effectShown(effect, input.quality)) content = this.layerEffect(run, effect, content, w, h);
      this.contents.set(layer, content);
      return content;
    } catch (error) {
      if (content?.target) context.pool.give(content.target);
      run.fail(layer, error);
      return null;
    }
  }

  private layerEffect(run: SceneRun, effect: RunEffect, content: Content, width: number, height: number): Content {
    const { context } = this;
    let source = content;
    if (content.flipped) {
      // Effects count on v running up, like in every other target.
      const upright = context.pool.take(width, height);
      this.copy(run, content, upright);
      source = { texture: upright.texture, flipped: false, target: upright };
    }
    const out = context.pool.take(width, height);
    context.reset();
    run.uniforms!.bind(context.shared);
    try {
      effect.instance.drawGl?.(source.texture, out);
      context.pool.give(source.target);
      return { texture: out.texture, flipped: false, target: out };
    } catch (error) {
      context.pool.give(out);
      run.failEffect(effect, error);
      return source;
    }
  }

  private copy(run: SceneRun, content: Content, target: RenderTarget): void {
    this.context.reset();
    run.uniforms!.bind(this.context.shared);
    const p = this.place.use().t("uLayer", content.texture).t("uBackdrop", null).t("uMaskLayer", null);
    p.f("uPlace", 0, 0, 1, 1).f("uTurn", 0).f("uOpacity", 1).i("uBlend", 0).i("uMask", 0).i("uInvert", 0).i("uFlipped", content.flipped ? 1 : 0);
    this.scope.draw(p, target);
  }

  /** Blends a layer onto the picture; returns the target that holds the picture afterwards. */
  private put(run: SceneRun, layer: RunLayer, content: Content, mask: Content | null, picture: RenderTarget): RenderTarget {
    const { context, scope, place } = this;
    const { gl, pool } = context;
    const { transform, props, doc } = layer.live;
    const blend = BLEND_CODE.get(doc.blend) ?? 0;
    context.reset();
    run.uniforms!.bind(context.shared);
    const p = place.use().t("uLayer", content.texture).t("uMaskLayer", mask?.texture ?? null);
    p.f("uPlace", transform.num("x"), transform.num("y"), transform.num("scale"), transform.num("stretch"));
    p.f("uTurn", (transform.num("rotation") * Math.PI) / 180).f("uOpacity", props.num("opacity")).i("uBlend", blend).i("uFlipped", content.flipped ? 1 : 0);
    const shape = doc.mask && (doc.mask.type !== "layer" || mask) ? doc.mask : null;
    p.i("uMask", shape ? MASK_CODE[shape.type] : 0);
    if (shape) p.f("uMaskShape", shape.size, shape.feather).i("uInvert", shape.invert ? 1 : 0).i("uMaskFlipped", mask?.flipped ? 1 : 0);
    if (blend < 3) {
      p.t("uBackdrop", null);
      gl.enable(gl.BLEND);
      if (blend === 1) gl.blendFuncSeparate(gl.ONE, gl.ONE, gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
      else gl.blendFunc(gl.ONE, blend === 2 ? gl.ONE_MINUS_SRC_COLOR : gl.ONE_MINUS_SRC_ALPHA);
      scope.draw(p, picture);
      gl.disable(gl.BLEND);
      return picture;
    }
    const out = pool.take(picture.width, picture.height);
    p.t("uBackdrop", picture.texture);
    scope.draw(p, out);
    pool.give(picture);
    return out;
  }

  private passes(run: SceneRun, effects: RunEffect[], input: FrameInput, start: RenderTarget): RenderTarget {
    const { context } = this;
    let picture = start;
    for (let i = 0; i < effects.length; i += 1) {
      const effect = effects[i];
      if (!run.effectShown(effect, input.quality)) continue;
      const out = context.pool.take(picture.width, picture.height);
      context.reset();
      run.uniforms!.bind(context.shared);
      try {
        effect.instance.drawGl!(picture.texture, out);
        context.pool.give(picture);
        picture = out;
      } catch (error) {
        context.pool.give(out);
        run.failEffect(effect, error);
      }
    }
    return picture;
  }

  /** The picture in another size, once. */
  read(drawing: Drawing, input: FrameInput, width: number, height: number): Uint8ClampedArray<ArrayBuffer> {
    const { context, scope } = this;
    const { gl } = context;
    context.reset();
    context.shared.update(input.frame, 0);
    const picture = this.compose({ ...drawing, next: null, transition: null }, input, width, height);
    const flat = scope.target({ width, height, format: "rgba8" });
    context.reset();
    context.shared.bind(drawing.current.uniforms!.palette);
    this.final.run(picture.texture, width, height, input.safety, 0, flat);
    context.pool.give(picture);
    const pixels = new Uint8Array(width * height * 4);
    gl.bindFramebuffer(gl.FRAMEBUFFER, flat.framebuffer);
    gl.pixelStorei(gl.PACK_ALIGNMENT, 1);
    gl.readPixels(0, 0, width, height, gl.RGBA, gl.UNSIGNED_BYTE, pixels);
    scope.free(flat);
    return upright(pixels, width, height);
  }

  /** Test and lab: how much of the picture the flash limiter holds, 0–1. */
  held(): number {
    return this.final.measureKeep();
  }

  dispose(): void {
    this.contents.clear();
    this.frozen = this.frozenOf = null;
    this.final.dispose();
    this.scope.dispose();
    this.context.dispose();
  }
}

/** Rows from the top, and colors no longer multiplied by their opacity (what image files hold). */
function upright(pixels: Uint8Array, width: number, height: number): Uint8ClampedArray<ArrayBuffer> {
  const out = new Uint8ClampedArray(width * height * 4);
  const row = width * 4;
  for (let y = 0; y < height; y += 1) {
    const from = (height - 1 - y) * row;
    const to = y * row;
    for (let x = 0; x < row; x += 4) {
      const a = pixels[from + x + 3];
      const k = a > 0 && a < 255 ? 255 / a : 1;
      out[to + x] = pixels[from + x] * k;
      out[to + x + 1] = pixels[from + x + 1] * k;
      out[to + x + 2] = pixels[from + x + 2] * k;
      out[to + x + 3] = a;
    }
  }
  return out;
}
