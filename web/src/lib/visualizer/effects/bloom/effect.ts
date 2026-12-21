/**
 * Glow: the bright parts are taken out, made smaller step by step and added up again on the way back, so the light has
 * a sharp core and a wide, even falloff without a visible edge.
 */
import type { EffectEnv, EffectInstance, EffectModule, Size } from "../../render/types";
import type { Program } from "../../render/gl/program";
import type { GlTexture, RenderTarget } from "../../render/gl/targets";
import type { PARAMS } from "./spec";

type P = typeof PARAMS;

/** Weighted by 1/(1+brightness): single hot pixels would flicker in the small pictures. */
const BRIGHT = `
uniform sampler2D uSource;
uniform float uThreshold;
vec4 part(vec2 uv) {
  vec4 c = texture(uSource, uv);
  float l = max(c.r, max(c.g, c.b));
  float knee = 0.12;
  float over = clamp(l - uThreshold + knee, 0.0, 2.0 * knee);
  float k = max(over * over / (4.0 * knee), l - uThreshold) / max(l, 1e-4);
  return c * k / (1.0 + l);
}
vec4 draw(vec2 uv) {
  vec2 s = 1.0 / vec2(textureSize(uSource, 0));
  return (part(uv + s * vec2(-1, -1)) + part(uv + s * vec2(1, -1)) + part(uv + s * vec2(-1, 1)) + part(uv + s * vec2(1, 1))) * 0.25;
}
`;
const DOWN = `
uniform sampler2D uSource;
vec4 draw(vec2 uv) {
  vec2 s = 1.0 / vec2(textureSize(uSource, 0));
  vec4 c = texture(uSource, uv) * 4.0;
  c += texture(uSource, uv + s) + texture(uSource, uv - s) + texture(uSource, uv + vec2(s.x, -s.y)) + texture(uSource, uv + vec2(-s.x, s.y));
  return c / 8.0;
}
`;
const UP = `
uniform sampler2D uSource, uWide;
uniform float uSpread;
vec4 draw(vec2 uv) {
  vec2 s = 1.0 / vec2(textureSize(uWide, 0));
  vec4 w = texture(uWide, uv) * 4.0;
  w += (texture(uWide, uv + vec2(s.x, 0)) + texture(uWide, uv - vec2(s.x, 0)) + texture(uWide, uv + vec2(0, s.y)) + texture(uWide, uv - vec2(0, s.y))) * 2.0;
  w += texture(uWide, uv + s) + texture(uWide, uv - s) + texture(uWide, uv + vec2(s.x, -s.y)) + texture(uWide, uv + vec2(-s.x, s.y));
  return mix(texture(uSource, uv), w / 16.0, uSpread);
}
`;
const JOIN = `
uniform sampler2D uSource, uGlow;
uniform float uAmount;
vec4 draw(vec2 uv) {
  vec4 c = texture(uSource, uv);
  vec4 g = texture(uGlow, uv) * uAmount;
  // Screen, not plus: bright areas keep their shape instead of turning white.
  vec3 light = g.rgb * (1.0 - clamp(c.rgb, 0.0, 1.0) * 0.75);
  return vec4(c.rgb + light + grain() / 255.0 * g.a, max(c.a, clamp(max(g.r, max(g.g, g.b)), 0.0, 1.0)));
}
`;

const LEVELS = 6;

class Glow implements EffectInstance {
  active = true;

  constructor(
    private readonly env: EffectEnv<P>,
    private readonly bright: Program,
    private readonly down: Program,
    private readonly up: Program,
    private readonly join: Program,
  ) {}

  update(): void {
    this.active = this.env.params.num("amount") > 0.001;
  }

  drawGl(input: GlTexture, output: RenderTarget): void {
    const { params, gl } = this.env;
    const scope = gl!;
    const { pool } = scope.context;
    const levels: RenderTarget[] = [];
    let { width, height } = output;
    let source = input;
    for (let i = 0; i < LEVELS; i += 1) {
      width = Math.max(2, width >> 1);
      height = Math.max(2, height >> 1);
      const target = pool.take(width, height);
      const program = i === 0 ? this.bright : this.down;
      program.use().t("uSource", source);
      if (i === 0) program.f("uThreshold", params.num("threshold"));
      scope.draw(program, target);
      levels.push(target);
      source = target.texture;
      if (Math.min(width, height) <= 6) break;
    }
    const spread = 0.35 + 0.55 * params.num("radius");
    for (let i = levels.length - 2; i >= 0; i -= 1) {
      const target = pool.take(levels[i].width, levels[i].height);
      this.up.use().t("uSource", levels[i].texture).t("uWide", levels[i + 1].texture).f("uSpread", spread);
      scope.draw(this.up, target);
      pool.give(levels[i]);
      levels[i] = target;
    }
    this.join.use().t("uSource", input).t("uGlow", levels[0].texture).f("uAmount", params.num("amount") * 2.2);
    scope.draw(this.join, output);
    for (const target of levels) pool.give(target);
  }

  dispose(): void {
    // Programs belong to the scope, targets to the pool.
  }
}

/** Without WebGL: smaller copies, drawn large again and added. No threshold: contrast comes from multiplying the copy with itself. */
class Glow2d implements EffectInstance {
  active = true;
  private readonly small: HTMLCanvasElement[] = [];

  constructor(private readonly env: EffectEnv<P>) {}

  update(): void {
    this.active = this.env.params.num("amount") > 0.001;
  }

  draw2d(ctx: CanvasRenderingContext2D, source: HTMLCanvasElement, { width, height }: Size): void {
    ctx.drawImage(source, 0, 0);
    const amount = this.env.params.num("amount");
    const reach = this.env.params.num("radius") > 0.5 ? 3 : 2;
    let from: HTMLCanvasElement = source;
    for (let i = 0; i < reach; i += 1) {
      const canvas = (this.small[i] ??= document.createElement("canvas"));
      const w = Math.max(2, Math.round(width / 4 ** (i + 1)));
      const h = Math.max(2, Math.round(height / 4 ** (i + 1)));
      if (canvas.width !== w || canvas.height !== h) {
        canvas.width = w;
        canvas.height = h;
      }
      const c = canvas.getContext("2d");
      if (!c) return;
      c.clearRect(0, 0, w, h);
      c.imageSmoothingQuality = "medium";
      c.drawImage(from, 0, 0, w, h);
      if (i === 0) {
        c.globalCompositeOperation = "multiply";
        c.drawImage(canvas, 0, 0);
        c.globalCompositeOperation = "source-over";
      }
      from = canvas;
    }
    ctx.globalCompositeOperation = "lighter";
    ctx.imageSmoothingQuality = "medium";
    ctx.globalAlpha = Math.min(1, amount * 0.55);
    for (let i = 0; i < reach; i += 1) ctx.drawImage(this.small[i], 0, 0, width, height);
    ctx.globalAlpha = 1;
    ctx.globalCompositeOperation = "source-over";
  }

  dispose(): void {
    for (const canvas of this.small) canvas.width = canvas.height = 0;
    this.small.length = 0;
  }
}

export const create: EffectModule["create"] = async (plain) => {
  const env = plain as unknown as EffectEnv<P>;
  if (!env.gl) return new Glow2d(env);
  const { gl } = env;
  const programs = await Promise.all([BRIGHT, DOWN, UP, JOIN].map((body) => gl.program(body)));
  return new Glow(env, programs[0], programs[1], programs[2], programs[3]);
};
