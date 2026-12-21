/** The last picture comes back a little fainter, moved, and goes under the new one: echoes that drift away. */
import { EffectUniforms, effectHead, flatEffect } from "../../render/effect-pass";
import type { Program } from "../../render/gl/program";
import type { GlTexture, PingPong, RenderTarget } from "../../render/gl/targets";
import type { EffectEnv, EffectInstance, EffectModule, UpdateContext } from "../../render/types";
import type { ParamReader } from "../../scene/params";
import type { PARAMS } from "./spec";

type P = typeof PARAMS;

const ECHO = `
uniform sampler2D uLast;
uniform vec4 uMove; // turn, 1/growth, rise, turn of the colors: since the last frame
uniform float uKeep;
vec4 last(vec2 uv) {
  vec2 q = turned(-uMove.x) * centered(uv) * uMove.y;
  q.y -= uMove.z;
  vec2 at = q * vec2(uResolution.y / uResolution.x, 1.0) * 0.5 + 0.5;
  vec2 inside = step(vec2(0.0), at) * step(at, vec2(1.0));
  vec4 c = texture(uLast, at) * inside.x * inside.y;
  // Around the gray axis: cheap, and the brightness stays about the same.
  vec3 k = vec3(0.57735);
  float co = cos(uMove.w), si = sin(uMove.w);
  c.rgb = max(c.rgb * co + cross(k, c.rgb) * si + k * dot(k, c.rgb) * (1.0 - co), 0.0);
  return c;
}
vec4 draw(vec2 uv) {
  vec4 s = source(uv), c = last(uv);
  return u_mode == 0 ? max(s, c * uKeep) : mix(s, c, uKeep);
}
`;

/** How much is left after `dt`: a twentieth after `length` seconds. */
export const keepOf = (length: number, dt: number) => Math.exp((-3 * dt) / Math.max(0.01, length));

class Echo implements EffectInstance {
  private readonly uniforms: EffectUniforms;
  private pair: PingPong | null = null;
  private fresh = false;

  constructor(
    private readonly env: EffectEnv<P>,
    private readonly program: Program,
  ) {
    this.uniforms = new EffectUniforms(env.params as unknown as ParamReader, env.gl!, 1);
  }

  update(ctx: UpdateContext): void {
    this.uniforms.update(ctx);
    this.fresh = true;
  }

  drawGl(input: GlTexture, output: RenderTarget): void {
    const scope = this.env.gl!;
    const { params } = this.env;
    const { ctx } = this.uniforms;
    const first = !this.pair;
    this.pair ??= scope.pingPong({ width: output.width, height: output.height, format: "rgba16f" });
    const program = this.uniforms.use(this.program, input);
    // A capture draws the same moment again in another size: what was built up stays as it is.
    const dt = this.fresh ? ctx.dt : 0;
    const move = dt * ctx.motion;
    program.t("uLast", this.pair.read.texture);
    program.f("uMove", (params.num("turn") * Math.PI * move) / 180, Math.exp(-params.num("zoom") * move), params.num("rise") * move, params.num("colors") * dt * Math.PI);
    program.f("uKeep", first ? 0 : keepOf(params.num("length"), dt));
    if (!this.fresh) {
      scope.draw(program, output);
      return;
    }
    this.fresh = false;
    scope.rescale(this.pair, output.width, output.height);
    program.use().t("uLast", this.pair.read.texture);
    scope.draw(program, this.pair.write);
    this.pair.swap();
    const { gl } = scope;
    gl.bindFramebuffer(gl.READ_FRAMEBUFFER, this.pair.read.framebuffer);
    gl.bindFramebuffer(gl.DRAW_FRAMEBUFFER, output.drawbuffer);
    gl.blitFramebuffer(0, 0, output.width, output.height, 0, 0, output.width, output.height, gl.COLOR_BUFFER_BIT, gl.NEAREST);
  }

  dispose(): void {
    // The scope frees everything.
  }
}

/** Canvas 2D keeps whole numbers: below this step a fainter copy rounds back to what it was, and ghosts would stay. */
const STEP = 0.9;

export const create: EffectModule["create"] = async (plain) => {
  const env = plain as unknown as EffectEnv<P>;
  if (!env.gl) {
    let left = 1;
    let drawn = -1;
    return flatEffect<P>(plain, {
      flat(to, source, { width, height }, { params, ctx, scratch }) {
        const last = scratch.keep(0, width, height);
        const next = scratch.get(1, width, height);
        const dt = ctx.time === drawn ? 0 : ctx.dt;
        drawn = ctx.time;
        const move = dt * ctx.motion;
        left *= keepOf(params.num("length"), dt);
        const fade = left <= STEP ? left : 1;
        if (fade < 1) left = 1;
        const grow = Math.exp(params.num("zoom") * move);
        next.globalAlpha = fade;
        next.translate(width / 2, height / 2 - (params.num("rise") * move * height) / 2);
        next.rotate((-params.num("turn") * Math.PI * move) / 180);
        next.scale(grow, grow);
        next.drawImage(last.canvas, -width / 2, -height / 2);
        next.setTransform(1, 0, 0, 1, 0, 0);
        const veil = params.str("mode") === "veil";
        next.globalCompositeOperation = veil ? "source-over" : "lighten";
        next.globalAlpha = veil ? Math.max(0.04, 1 - keepOf(params.num("length"), dt)) : 1;
        next.drawImage(source, 0, 0);
        last.setTransform(1, 0, 0, 1, 0, 0);
        last.clearRect(0, 0, width, height);
        last.drawImage(next.canvas, 0, 0);
        to.drawImage(next.canvas, 0, 0);
      },
    });
  }
  return new Echo(env, await env.gl.program(ECHO, { before: effectHead(env.params.list), label: "feedback" }));
};
