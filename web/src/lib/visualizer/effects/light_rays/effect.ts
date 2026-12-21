/**
 * Rays away from a point: the bright parts are pulled out from it in three passes of eight steps, which is as smooth as
 * 512 steps in one.
 */
import { EffectUniforms, effectHead, flatEffect } from "../../render/effect-pass";
import type { Program } from "../../render/gl/program";
import type { GlTexture, RenderTarget } from "../../render/gl/targets";
import type { EffectEnv, EffectInstance, EffectModule, UpdateContext } from "../../render/types";
import type { ParamReader } from "../../scene/params";
import type { PARAMS } from "./spec";

type P = typeof PARAMS;

const BRIGHT = `
vec4 part(vec2 uv) {
  vec4 c = source(uv);
  float l = max(c.r, max(c.g, c.b));
  return c * smoothstep(u_threshold, u_threshold + 0.25, l) / (1.0 + l * 0.3);
}
vec4 draw(vec2 uv) {
  vec2 s = 1.0 / vec2(textureSize(uSource, 0));
  return (part(uv + s * vec2(-1, -1)) + part(uv + s * vec2(1, -1)) + part(uv + s * vec2(-1, 1)) + part(uv + s * vec2(1, 1))) * 0.25;
}
`;
const PULL = `
uniform float uReach;
vec4 draw(vec2 uv) {
  vec2 aspect = vec2(uResolution.x / uResolution.y, 1.0);
  vec2 way = uv - (vec2(u_x, u_y) / aspect * 0.5 + 0.5);
  vec4 sum = vec4(0.0);
  float weight = 0.0;
  for (int i = 0; i < 8; i++) {
    // Steps that multiply: one pass inside the other leaves no gaps, which would show as rings.
    float t = float(i) * uReach / 8.0;
    float w = exp(-2.6 * t / max(0.05, u_length));
    vec2 at = uv - way * (1.0 - exp(-t));
    vec2 inside = step(vec2(0.0), at) * step(at, vec2(1.0));
    sum += source(at) * w * inside.x * inside.y;
    weight += w;
  }
  return sum / weight;
}
`;
const JOIN = `
uniform sampler2D uRays;
vec4 draw(vec2 uv) {
  vec4 c = source(uv), r = texture(uRays, uv) * u_amount * 2.6;
  vec3 light = r.rgb * (1.0 - 0.7 * clamp(max(c.r, max(c.g, c.b)), 0.0, 1.0));
  return vec4(c.rgb + light + grain() / 255.0 * r.a, max(c.a, clamp(max(r.r, max(r.g, r.b)), 0.0, 1.0)));
}
`;

const reachOf = (params: ParamReader<P>) => 0.2 + params.num("length") * 1.4;

class Rays implements EffectInstance {
  active = true;
  private readonly uniforms: EffectUniforms;

  constructor(
    private readonly env: EffectEnv<P>,
    private readonly bright: Program,
    private readonly pull: Program,
    private readonly join: Program,
  ) {
    this.uniforms = new EffectUniforms(env.params as unknown as ParamReader, env.gl!, 1);
  }

  update(ctx: UpdateContext): void {
    this.uniforms.update(ctx);
    this.active = this.env.params.num("amount") > 0.001;
  }

  drawGl(input: GlTexture, output: RenderTarget): void {
    const scope = this.env.gl!;
    const { pool } = scope.context;
    const width = Math.max(2, output.width >> 1);
    const height = Math.max(2, output.height >> 1);
    let rays = pool.take(width, height);
    scope.draw(this.uniforms.use(this.bright, input), rays);
    let reach = reachOf(this.env.params);
    for (let i = 0; i < 3; i += 1) {
      const next = pool.take(width, height);
      scope.draw(this.uniforms.use(this.pull, rays.texture).f("uReach", reach), next);
      pool.give(rays);
      rays = next;
      reach /= 8;
    }
    scope.draw(this.uniforms.use(this.join, input).t("uRays", rays.texture), output);
    pool.give(rays);
  }

  dispose(): void {
    // Programs belong to the scope, targets to the pool.
  }
}

export const create: EffectModule["create"] = async (plain) => {
  const env = plain as unknown as EffectEnv<P>;
  if (!env.gl)
    return flatEffect<P>(plain, {
      active: (params) => params.num("amount") > 0.001,
      flat(to, source, { width, height }, { params, scratch }) {
        to.drawImage(source, 0, 0);
        const [w, h] = [Math.max(2, Math.round(width / 3)), Math.max(2, Math.round(height / 3))];
        let rays = scratch.get(0, w, h);
        rays.drawImage(source, 0, 0, w, h);
        // Times itself: what is dark nearly goes away. There is no exact limit here.
        rays.globalCompositeOperation = "multiply";
        for (let i = 0; i < 1 + Math.round(params.num("threshold") * 2); i += 1) rays.drawImage(rays.canvas, 0, 0);
        const x = w / 2 + (params.num("x") * h) / 2;
        const y = h / 2 - (params.num("y") * h) / 2;
        // Each time half of it comes from twice as near: six copies are as smooth as 64.
        for (let i = 0, reach = reachOf(params) / 2; i < 6; i += 1, reach /= 2) {
          const next = scratch.get(1 + (i % 2), w, h);
          next.drawImage(rays.canvas, 0, 0);
          const grow = Math.exp(reach);
          next.setTransform(grow, 0, 0, grow, x - x * grow, y - y * grow);
          next.globalAlpha = 0.45;
          next.drawImage(rays.canvas, 0, 0);
          rays = next;
        }
        to.globalCompositeOperation = "lighter";
        to.globalAlpha = Math.min(1, params.num("amount"));
        to.drawImage(rays.canvas, 0, 0, width, height);
      },
    });
  const before = effectHead(env.params.list);
  const [bright, pull, join] = await Promise.all([BRIGHT, PULL, JOIN].map((body) => env.gl!.program(body, { before, label: "light rays" })));
  return new Rays(env, bright, pull, join);
};
