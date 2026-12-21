/**
 * Glow: the bright parts are taken out, made smaller step by step and added up again on the way back, so the light has
 * a sharp core and a wide, even falloff without a visible edge.
 */
import { type FlatDraw, flatEffect, softCopy } from "../../render/effect-pass";
import type { EffectEnv, EffectInstance, EffectModule } from "../../render/types";
import type { Program } from "../../render/gl/program";
import type { GlTexture, RenderTarget } from "../../render/gl/targets";
import type { PARAMS } from "./spec";

type P = typeof PARAMS;

/** Never more than twice as bright as white: single hot pixels would flicker in the small pictures. */
const BRIGHT = `
uniform sampler2D uSource;
uniform float uThreshold;
vec4 part(vec2 uv) {
  vec4 c = texture(uSource, uv);
  float l = max(c.r, max(c.g, c.b));
  // Squared: a lamp shines, a light wall hardly does, and there is no edge where it starts.
  float over = max(l - uThreshold, 0.0) / (1.0 - uThreshold * 0.9);
  return c / max(l, 1e-4) * over * over * 2.0 / (1.0 + over * over);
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
  return texture(uSource, uv) + w / 16.0 * uSpread;
}
`;
const JOIN = `
uniform sampler2D uSource, uGlow;
uniform float uAmount;
vec4 draw(vec2 uv) {
  vec4 c = texture(uSource, uv);
  vec4 g = texture(uGlow, uv) * uAmount;
  // Light keeps its color: around a pale blue lamp the haze is blue, not gray.
  g.rgb = max(mix(vec3(luma(g.rgb)), g.rgb, 1.25), 0.0);
  // Not simply added: what is bright itself keeps its color instead of turning white.
  vec3 light = g.rgb * (1.0 - 0.75 * clamp(max(c.r, max(c.g, c.b)), 0.0, 1.0));
  return vec4(c.rgb + light + grain() / 255.0 * g.a, max(c.a, clamp(max(g.r, max(g.g, g.b)), 0.0, 1.0)));
}
`;

const LEVELS = 6;

class Glow implements EffectInstance {
  active = true;
  private readonly levels: RenderTarget[] = [];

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
    const { levels } = this;
    levels.length = 0;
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
    // What a wider level adds to the next finer one, and the sum of them all, so reach doesn't change the strength much.
    const spread = 0.55 + 0.6 * params.num("radius");
    let sum = 1;
    for (let i = 1; i < levels.length; i += 1) sum += spread ** i;
    for (let i = levels.length - 2; i >= 0; i -= 1) {
      const target = pool.take(levels[i].width, levels[i].height);
      this.up.use().t("uSource", levels[i].texture).t("uWide", levels[i + 1].texture).f("uSpread", spread);
      scope.draw(this.up, target);
      pool.give(levels[i]);
      levels[i] = target;
    }
    this.join.use().t("uSource", input).t("uGlow", levels[0].texture).f("uAmount", (params.num("amount") * 3) / sum ** 0.8);
    scope.draw(this.join, output);
    for (let i = 0; i < levels.length; i += 1) pool.give(levels[i]);
  }

  dispose(): void {
    // Programs belong to the scope, targets to the pool.
  }
}

/** Without WebGL: smaller copies, drawn large again and added. No threshold: contrast comes from multiplying the copy with itself. */
const flat: FlatDraw<P> = (to, source, { width, height }, { params, scratch }) => {
  to.drawImage(source, 0, 0);
  const near = softCopy(scratch, 0, source, 4);
  const own = scratch.keep(1, near.width, near.height);
  own.globalCompositeOperation = "multiply";
  own.drawImage(near, 0, 0);
  const wide = softCopy(scratch, 2, near, 4);
  to.globalCompositeOperation = "lighter";
  to.imageSmoothingQuality = "medium";
  to.globalAlpha = Math.min(1, params.num("amount") * 0.4);
  to.drawImage(near, 0, 0, width, height);
  to.drawImage(wide, 0, 0, width, height);
  if (params.num("radius") > 0.5) to.drawImage(softCopy(scratch, 4, wide, 2), 0, 0, width, height);
};

export const create: EffectModule["create"] = async (plain) => {
  const env = plain as unknown as EffectEnv<P>;
  if (!env.gl) return flatEffect<P>(plain, { active: (params) => params.num("amount") > 0.001, flat });
  const { gl } = env;
  const programs = await Promise.all([BRIGHT, DOWN, UP, JOIN].map((body) => gl.program(body)));
  return new Glow(env, programs[0], programs[1], programs[2], programs[3]);
};
