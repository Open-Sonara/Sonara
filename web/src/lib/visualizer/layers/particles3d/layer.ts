/**
 * Specks of light in space: one small square per particle, turned to the camera, placed by cloud.ts on the graphics
 * card from nothing but its number and the clock, so the processor does no work per particle. Each listens to one
 * band of the spectrum, which makes it larger and brighter. None is ever smaller than about a pixel: what would be
 * smaller is drawn a pixel wide and fainter instead, so far specks don't flicker.
 */
import { glide } from "../../analysis/features";
import { vertexSource } from "../../render/gl/glsl";
import type { Program } from "../../render/gl/program";
import type { GlScope } from "../../render/gl/scope";
import { ParamUniforms, uniformLines } from "../../render/gl/shader-layer";
import type { RenderTarget } from "../../render/gl/targets";
import { attributes, drawMesh, glowing, uploadMesh, type GpuMesh } from "../../render/gl3d/gpu";
import { grid } from "../../render/gl3d/mesh";
import type { LayerEnv, LayerInstance, LayerModule, UpdateContext } from "../../render/types";
import { Particles2d } from "./canvas";
import { CLOUD_GLSL, SHAPES } from "./cloud";
import type { PARAMS } from "./spec";

type P = typeof PARAMS;

const BANDS = 16;
/** This layer's part of the quality's particle budget, which all layers share. */
export const SHARE = 0.5;

const VERTEX = `
uniform mat4 uViewProjection;
uniform vec3 uEyeAt;
/** 1 / tan(half the field of view): world size to pixels. */
uniform float uFocal;
/** x: shape, y: size, z: spread, w: the layer's clock */
uniform vec4 uCloud;
/** x: react, y: breathing, z: twinkle, w: brightness */
uniform vec4 uCloud2;
uniform float uBands[${BANDS}];
out vec2 vCorner;
out vec3 vColor;
out float vAlpha;
out vec2 vUv;
float bandAt(float t) {
  float x = clamp(t, 0.0, 1.0) * ${(BANDS - 1).toFixed(1)};
  int i = int(x);
  return mix(uBands[i], uBands[min(i + 1, ${BANDS - 1})], fract(x));
}
void main() {
  float id = float(gl_InstanceID);
  float fade;
  vec3 p = cloudAt(id, uCloud.w, uCloud.x, uCloud.z, uCloud2.y, uEyeAt, fade);
  float heard = bandAt(hash(vec2(id, 5.0)) * 0.85) * uCloud2.x;
  vec4 clip = uViewProjection * vec4(p, 1.0);
  // Size in pixels: world size through the lens; at least 1.2, fainter instead of smaller.
  float world = uCloud.y * 0.036 * (0.5 + hash(vec2(id, 7.0))) * (1.0 + heard * 1.4);
  float pixels = world * uResolution.y * 0.5 * uFocal / max(clip.w, 1e-3);
  float shown = max(pixels, 1.2);
  float faint = min(1.0, pixels / 1.2);
  vCorner = aPosition.xz * 2.0;
  clip.xy += vCorner * shown / uResolution * clip.w;
  gl_Position = clip;
  float r = hash(vec2(id, 3.0));
  float twinkle = 1.0 - uCloud2.z * 0.65 * (0.5 + 0.5 * sin(uTime * (1.5 + r * 3.0) + hash(vec2(id, 1.0)) * 50.0));
  // Close to the camera they fade out rather than fill the picture.
  float near = smoothstep(0.3, 1.2, clip.w);
  vColor = pick(u_colors, toneAt(id, uCloud.x)).rgb;
  vAlpha = fade * near * faint * faint * twinkle * uCloud2.w * (0.55 + heard * 1.3);
  vUv = aUv;
}
`;

const FRAGMENT = `
in vec2 vCorner;
in vec3 vColor;
in float vAlpha;
vec4 draw(vec2 uv) {
  float d = dot(vCorner, vCorner);
  if (d > 1.0) discard;
  float core = exp(-d * 9.0);
  float halo = exp(-d * 3.0) * 0.35;
  vec3 c = vColor * (core * 1.3 + halo) + vec3(core * core * 0.12);
  // Added light: no alpha, so the layers below shine through.
  return vec4(c * vAlpha, 0.0);
}
`;

class Cloud implements LayerInstance {
  target = { depth: false, samples: 0 };
  private readonly uniforms: ParamUniforms;
  private readonly quad: GpuMesh;
  private readonly bands = new Float32Array(BANDS);
  private ctx: UpdateContext | null = null;
  private clock: number;
  private breathe = 0;

  constructor(
    private readonly env: LayerEnv<P>,
    private readonly scope: GlScope,
    private readonly program: Program,
  ) {
    this.uniforms = new ParamUniforms(scope, env.params, env.media, env.quality.textureSize);
    this.quad = uploadMesh(scope, grid(1, 1, 1, 1));
    this.clock = env.seed * 100;
  }

  update(ctx: UpdateContext): void {
    this.ctx = ctx;
    const { params } = this.env;
    this.clock += ctx.dt * params.num("speed") * Math.min(1, ctx.motion);
    const f = ctx.frame;
    const live = f.basis !== "none" && f.hasSpectrum;
    for (let i = 0; i < BANDS; i += 1) {
      const value = live ? (f.bands[Math.min(f.bands.length - 1, Math.floor((i / BANDS) * f.bands.length))] ?? 0) : 0;
      this.bands[i] += (value - this.bands[i]) * glide(ctx.dt, value > this.bands[i] ? 0.06 : 0.3);
    }
    const bass = f.basis !== "none" ? f.bass : 0;
    this.breathe += (bass - this.breathe) * glide(ctx.dt, 0.25);
    this.uniforms.update(ctx.media);
  }

  /** How many are drawn: the wanted number within this layer's part of the quality's budget. */
  count(): number {
    return Math.max(0, Math.min(this.env.params.num("count"), Math.floor(this.ctx!.quality.particles * SHARE)));
  }

  drawGl(target: RenderTarget): void {
    const { ctx, scope } = this;
    const space = ctx?.space;
    if (!ctx || !space) return;
    const count = this.count();
    if (count <= 0) return;
    const { params } = this.env;
    const { gl } = scope;
    const program = this.program.use().f("uResolution", target.width, target.height);
    scope.bind(target);
    this.uniforms.apply(program, ctx, this.clock);
    program.m("uViewProjection", space.viewProjection);
    program.f("uEyeAt", space.eye[0], space.eye[1], space.eye[2]).f("uFocal", 1 / Math.tan((space.fov * Math.PI) / 360));
    program.f("uCloud", Math.max(0, SHAPES.indexOf(params.str("shape") as (typeof SHAPES)[number])), params.num("size"), params.num("spread"), this.clock);
    program.f("uCloud2", params.num("react"), this.breathe * params.num("react"), params.num("twinkle") * Math.min(1, ctx.motion), params.num("brightness"));
    program.v("uBands", this.bands, 1);
    glowing(gl);
    gl.disable(gl.DEPTH_TEST);
    drawMesh(gl, this.quad, count);
  }

  dispose(): void {
    // The scope frees everything.
  }
}

export const create: LayerModule["create"] = async (plain) => {
  const env = plain as unknown as LayerEnv<P>;
  if (env.backend !== "webgl2" || !env.gl) return new Particles2d(env);
  const scope = env.gl;
  const params = uniformLines(env.params.list);
  const vertex = vertexSource(`${attributes()}${VERTEX}`, `${params}${CLOUD_GLSL}`).source;
  const program = await scope.program(FRAGMENT, { vertex, before: params, label: "particles3d" });
  return new Cloud(env, scope, program);
};
