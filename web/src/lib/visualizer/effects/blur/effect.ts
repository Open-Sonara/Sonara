/**
 * Blur of any width that can change over the picture: the picture is made smaller step by step, and each pixel reads
 * the two sizes that fit its radius, with soft curves between their pixels.
 */
import { EffectUniforms, effectHead, flatEffect, softCopy } from "../../render/effect-pass";
import type { Program } from "../../render/gl/program";
import type { GlTexture, RenderTarget } from "../../render/gl/targets";
import type { EffectEnv, EffectInstance, EffectModule, UpdateContext } from "../../render/types";
import type { ParamReader } from "../../scene/params";
import type { PARAMS } from "./spec";

type P = typeof PARAMS;
const LEVELS = 6;

const DOWN = `
vec4 draw(vec2 uv) {
  vec2 s = 1.0 / vec2(textureSize(uSource, 0));
  vec4 c = source(uv) * 4.0;
  c += source(uv + s) + source(uv - s) + source(uv + vec2(s.x, -s.y)) + source(uv + vec2(-s.x, s.y));
  return c / 8.0;
}
`;
const JOIN = `
uniform sampler2D uL1, uL2, uL3, uL4, uL5, uL6;
uniform float uRadius;
/** Between the pixels along a B-spline: bilinear steps would show as squares. */
vec4 curved(sampler2D s, vec2 uv) {
  vec2 size = vec2(textureSize(s, 0));
  vec2 p = uv * size - 0.5, i = floor(p), f = p - i;
  vec2 w0 = (1.0 - f) * (1.0 - f) * (1.0 - f) / 6.0, w1 = 2.0 / 3.0 - 0.5 * f * f * (2.0 - f), w3 = f * f * f / 6.0, w2 = 1.0 - w0 - w1 - w3;
  vec2 g0 = w0 + w1, g1 = w2 + w3;
  vec2 a = (i + w1 / g0 - 0.5) / size, b = (i + w3 / g1 + 1.5) / size;
  return (texture(s, a) * g0.x + texture(s, vec2(b.x, a.y)) * g1.x) * g0.y + (texture(s, vec2(a.x, b.y)) * g0.x + texture(s, b) * g1.x) * g1.y;
}
vec4 level(int i, vec2 uv) {
  if (i <= 0) return source(uv);
  if (i == 1) return curved(uL1, uv);
  if (i == 2) return curved(uL2, uv);
  if (i == 3) return curved(uL3, uv);
  if (i == 4) return curved(uL4, uv);
  if (i == 5) return curved(uL5, uv);
  return curved(uL6, uv);
}
vec4 draw(vec2 uv) {
  vec2 p = uv * 2.0 - 1.0;
  float d = u_where == 1 ? length(p) / 1.2 : abs(p.y);
  float k = u_where == 0 ? 1.0 : smoothstep(u_focus * 0.8, u_focus * 0.8 + 0.5, d);
  float at = clamp(log2(max(uRadius * k, 0.001) / 0.75), 0.0, ${LEVELS}.0);
  int i = int(at);
  return mix(level(i, uv), level(min(i + 1, ${LEVELS}), uv), at - float(i));
}
`;
const NAMES = Array.from({ length: LEVELS }, (_, i) => `uL${i + 1}`);

/** Of the picture's height: fine steps where it's small. */
const radiusOf = (params: ParamReader<P>, height: number) => params.num("amount") ** 2 * 0.09 * height;

class Blur implements EffectInstance {
  active = true;
  private readonly uniforms: EffectUniforms;
  private readonly levels: RenderTarget[] = [];

  constructor(
    private readonly env: EffectEnv<P>,
    private readonly down: Program,
    private readonly join: Program,
  ) {
    this.uniforms = new EffectUniforms(env.params as unknown as ParamReader, env.gl!, 1);
  }

  update(ctx: UpdateContext): void {
    this.uniforms.update(ctx);
    this.active = this.env.params.num("amount") > 0.005;
  }

  drawGl(input: GlTexture, output: RenderTarget): void {
    const scope = this.env.gl!;
    const { pool, shared } = scope.context;
    const { levels, uniforms } = this;
    const radius = radiusOf(this.env.params, output.height);
    const need = Math.min(LEVELS, Math.max(1, Math.ceil(Math.log2(Math.max(1, radius / 0.75)))));
    let { width, height } = output;
    let source = input;
    levels.length = 0;
    for (let i = 0; i < need; i += 1) {
      width = Math.max(2, width >> 1);
      height = Math.max(2, height >> 1);
      const target = pool.take(width, height);
      scope.draw(uniforms.use(this.down, source), target);
      levels.push(target);
      source = target.texture;
    }
    uniforms.use(this.join, input).f("uRadius", radius);
    for (let i = 0; i < LEVELS; i += 1) this.join.t(NAMES[i], levels[Math.min(i, need - 1)]?.texture ?? shared.empty);
    scope.draw(this.join, output);
    for (let i = 0; i < levels.length; i += 1) pool.give(levels[i]);
  }

  dispose(): void {
    // Programs belong to the scope, targets to the pool.
  }
}

export const create: EffectModule["create"] = async (plain) => {
  const env = plain as unknown as EffectEnv<P>;
  if (!env.gl)
    return flatEffect<P>(plain, {
      active: (params) => params.num("amount") > 0.005,
      flat(to, source, { width, height }, { params, scratch }) {
        const radius = radiusOf(params, height);
        const where = params.str("where");
        to.imageSmoothingQuality = "high";
        const soft = softCopy(scratch, 0, source, radius);
        if (where === "all") {
          to.drawImage(soft, 0, 0, width, height);
          return;
        }
        to.drawImage(source, 0, 0);
        // The soft copy again, cut out in the middle.
        const cut = scratch.get(7, soft.width, soft.height);
        cut.drawImage(soft, 0, 0);
        const focus = params.num("focus") * 0.8;
        const [w, h] = [soft.width, soft.height];
        const fade = where === "ends" ? cut.createLinearGradient(0, h / 2, 0, h / 2 + (h / 2) * (focus + 0.5)) : cut.createRadialGradient(0, 0, 0, 0, 0, 1.2 * (focus + 0.5));
        fade.addColorStop(0, "rgba(0,0,0,0)");
        fade.addColorStop(focus / (focus + 0.5), "rgba(0,0,0,0)");
        fade.addColorStop(1, "rgba(0,0,0,1)");
        cut.globalCompositeOperation = "destination-in";
        cut.fillStyle = fade;
        if (where === "ends") {
          const other = scratch.get(8, w, h);
          other.fillStyle = fade;
          other.fillRect(0, h / 2, w, h);
          other.translate(0, h);
          other.scale(1, -1);
          other.fillRect(0, h / 2, w, h);
          cut.drawImage(other.canvas, 0, 0);
        } else {
          cut.translate(w / 2, h / 2);
          cut.scale(w / 2, h / 2);
          cut.fillRect(-2, -2, 4, 4);
        }
        to.drawImage(cut.canvas, 0, 0, width, height);
      },
    });
  const before = effectHead(env.params.list);
  const [down, join] = await Promise.all([DOWN, JOIN].map((body) => env.gl!.program(body, { before, label: "blur" })));
  return new Blur(env, down, join);
};
