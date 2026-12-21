/**
 * A tube around the camera's curve (`curveAt` in render/gl3d/camera.ts), built in the vertex shader from a grid of
 * sides × segments that moves along in whole segments. The music of each moment widens or narrows the walls by angle
 * (low sounds at the floor, high ones at the ceiling) and lights a ring; both come closer with the tube. The walls are
 * flowing noise, bands of color or the cover, lit by a lamp at the camera, fading into colored fog.
 */
import { glide } from "../../analysis/features";
import { vertexSource } from "../../render/gl/glsl";
import type { Program } from "../../render/gl/program";
import type { GlScope } from "../../render/gl/scope";
import { ParamUniforms, uniformLines } from "../../render/gl/shader-layer";
import type { GlTexture, RenderTarget } from "../../render/gl/targets";
import { CURVE_GLSL } from "../../render/gl3d/camera";
import { attributes, drawMesh, solid, uploadMesh, type GpuMesh } from "../../render/gl3d/gpu";
import { History, HISTORY_GLSL } from "../../render/gl3d/history";
import { LIGHT_GLSL, Lights } from "../../render/gl3d/light";
import { grid, segmentsFor } from "../../render/gl3d/mesh";
import type { LayerEnv, LayerInstance, LayerModule, UpdateContext } from "../../render/types";
import { Tunnel2d } from "./canvas";
import { RADIUS, RING_EVERY, TUBE_DEPTH } from "./tube";
import type { PARAMS } from "./spec";

type P = typeof PARAMS;

const SHARED = `
uniform mat4 uViewProjection;
uniform vec4 uTube;
uniform vec4 uTube2;
const float RADIUS = ${RADIUS.toFixed(2)};
/** 1 for round; for polygons the distance to the edge at angle a, relative to the corner. */
float shapeOf(float a) {
  if (uTube2.z < 0.5) return 1.0;
  float n = uTube2.z < 1.5 ? 6.0 : 4.0;
  float k = TAU / n;
  return cos(PI / n) / cos(mod(a + k * 0.5, k) - k * 0.5);
}
`;

const VERTEX = `
out vec3 vWorld;
out vec3 vNormal;
out vec2 vWall;
out float vRow;
out vec2 vUv;
void main() {
  float j = aPosition.z + uTube.x;
  float s = j * uTube.y;
  float a = aPosition.x / uTube.z * TAU;
  vec3 c = curveAt(s);
  vec3 t = normalize(curveAt(s + 0.5) - curveAt(s - 0.5));
  vec3 right = normalize(cross(t, vec3(0.0, 1.0, 0.0)));
  vec3 up = cross(right, t);
  float turn = a + uTube2.y * s * 0.05;
  // Low sounds on the floor, high ones overhead, the same on both sides.
  float band = 1.0 - abs(fract(a / TAU + 0.25) * 2.0 - 1.0);
  float r = RADIUS * uTube.w * shapeOf(turn) * (1.0 - uTube2.x * heard(band, j) * 0.32);
  vec3 dir = right * cos(a) + up * sin(a);
  vWorld = c + dir * r;
  vNormal = -dir;
  vWall = vec2(turn / TAU, s);
  vRow = j;
  vUv = aUv;
  gl_Position = uViewProjection * vec4(vWorld, 1.0);
}
`;

const FRAGMENT = `
in vec3 vWorld;
in vec3 vNormal;
in vec2 vWall;
in float vRow;
uniform float uRingLevel;
/** Value noise that repeats every period cells along x: no seam around the tube. */
float ring(vec2 p, float period) {
  vec2 i = floor(p), f = fract(p);
  vec2 u = f * f * (3.0 - 2.0 * f);
  float x0 = mod(i.x, period), x1 = mod(i.x + 1.0, period);
  return mix(mix(hash(vec2(x0, i.y)), hash(vec2(x1, i.y)), u.x), mix(hash(vec2(x0, i.y + 1.0)), hash(vec2(x1, i.y + 1.0)), u.x), u.y);
}
vec4 draw(vec2 uv) {
  float u = fract(vWall.x);
  float s = vWall.y;
  vec3 albedo = mix(uBackground.rgb, vec3(0.1), 0.4);
  vec3 emissive = vec3(0.0);
  float flow = uPhase * 0.6;
#if TEXTURE == 2
  if (uHasArtwork > 0.5) {
    vec2 q = vec2(fract(u * 3.0), fract(s * 0.07));
    albedo = artwork(q).rgb;
    emissive = linear(albedo) * 0.35;
  } else {
#endif
#if TEXTURE == 1
  vec3 band = pick(u_colors, abs(fract(s * 0.02 - flow * 0.05) * 2.0 - 1.0)).rgb;
  float seams = max(1.0 - smoothstep(0.0, 0.03 + fwidth(u * 12.0), abs(fract(u * 12.0) - 0.5) - 0.47), 0.0);
  albedo = band * 0.35;
  emissive = linear(band) * (0.25 + 0.4 * seams);
#else
  vec2 p = vec2(u * 12.0, s * 0.3 - flow);
  float n = ring(p, 12.0) * 0.5 + ring(p * 2.0 + 5.3, 24.0) * 0.3 + ring(p * 4.0 + 3.1, 48.0) * 0.2;
  // Thin glowing lines where the noise crosses its middle, as sharp as the pixels allow.
  float fwn = max(fwidth(n), 1e-4);
  float vein = 1.0 - smoothstep(fwn * 0.5, fwn * 2.5, abs(n - 0.5));
  float haze = exp(-abs(n - 0.5) * 14.0) * 0.18;
  vec3 tint = pick(u_colors, fract(n * 1.3 + s * 0.01)).rgb;
  // Faint panels give the walls a scale.
  vec2 cell = vec2(u * 16.0, s / uTube.y);
  vec2 fc = max(fwidth(cell), vec2(1e-4));
  vec2 edge = abs(fract(cell) - 0.5);
  float panel = (1.0 - smoothstep(0.5 - fc.x * 1.5, 0.5, edge.x)) + (1.0 - smoothstep(0.5 - fc.y * 1.5, 0.5, edge.y));
  albedo = mix(uBackground.rgb, tint, 0.08) + 0.04 * min(panel, 1.0);
  emissive = linear(tint) * (vein * 1.8 + haze);
#endif
#if TEXTURE == 2
  }
#endif
  // Rings of light, each as bright as the music was when it appeared.
  float spacing = ${RING_EVERY.toFixed(1)} * uTube.y;
  float d = abs(fract(s / spacing + 0.5) - 0.5) * spacing;
  float index = floor(s / spacing + 0.5);
  float level = heard(0.12, index * ${RING_EVERY.toFixed(1)});
  float lit = uTube2.w * (0.25 + 1.6 * level);
  float fw = max(fwidth(s), 1e-3);
  float line = 1.0 - smoothstep(0.05, 0.05 + fw * 1.5, d);
  vec3 ringColor = linear(pick(u_colors, hash(vec2(index, 7.0))).rgb);
  emissive += ringColor * (line * 2.6 + exp(-d * 3.0) * 0.12) * lit;
  vec3 c = shade(vWorld, normalize(vNormal), albedo, 0.55, 0.1, emissive);
  return vec4(display(fogged(c, vWorld)), 1.0);
}
`;

const TEXTURES = ["noise", "bands", "cover"] as const;
const SHAPES = ["round", "hexagon", "square"] as const;

class Tube implements LayerInstance {
  target = { depth: true, samples: 4 };
  private readonly uniforms: ParamUniforms;
  private readonly lights = new Lights();
  private readonly history = new History();
  private readonly historyTexture: GlTexture;
  private mesh: GpuMesh | null = null;
  private detail = -1;
  private sides = 0;
  private segments = 0;
  private phase: number;
  private ringLevel = 0;
  private ctx: UpdateContext | null = null;
  private readonly rgba = new Float32Array(4);

  constructor(
    private readonly env: LayerEnv<P>,
    private readonly scope: GlScope,
    private readonly programs: Program[],
  ) {
    this.uniforms = new ParamUniforms(scope, env.params, env.media, env.quality.textureSize);
    this.historyTexture = scope.texture({ width: this.history.bands, height: this.history.rows, format: "r8", wrap: "repeat" }, this.history.data);
    this.phase = env.seed * 50;
  }

  update(ctx: UpdateContext): void {
    this.ctx = ctx;
    const detail = ctx.quality.detail3d;
    if (detail !== this.detail) this.build(detail);
    this.target.samples = ctx.quality.antialias && detail >= 0.7 ? 4 : 0;
    this.phase += ctx.dt;
    this.ringLevel += (ctx.frame.bass - this.ringLevel) * glide(ctx.dt, 0.3);
    const space = ctx.space;
    if (space) {
      this.history.advance(this.first(space.eye[2]) + this.segments, ctx.frame, ctx.dt);
      if (this.history.changed) this.scope.upload(this.historyTexture, this.history.data);
      this.sceneLights(space.eye);
    }
    this.uniforms.update(ctx.media);
  }

  private first(eyeZ: number): number {
    return Math.floor(-eyeZ / this.history.step) - 3;
  }

  private build(detail: number): void {
    this.detail = detail;
    this.mesh?.free();
    this.sides = segmentsFor(detail, 24, 72);
    this.segments = segmentsFor(detail, 70, 120);
    this.history.step = TUBE_DEPTH / this.segments;
    const mesh = grid(this.sides, this.segments, this.sides, this.segments);
    for (let i = 0; i < mesh.positions.length; i += 3) {
      mesh.positions[i] += this.sides / 2;
      mesh.positions[i + 2] += this.segments / 2;
    }
    this.mesh = uploadMesh(this.scope, mesh);
  }

  private sceneLights(eye: Float32Array): void {
    const { params } = this.env;
    const { lights, rgba } = this;
    params.gradient("colors").at(0.5, rgba);
    for (let i = 0; i < 3; i += 1) {
      const glow = rgba[i] * 0.22;
      lights.horizon[i] = lights.zenith[i] = lights.nadir[i] = glow;
      lights.sky[i] = rgba[i] * 0.12;
      lights.ground[i] = rgba[i] * 0.06;
    }
    lights.sunStrength = 0;
    lights.glow = 0;
    lights.fogDensity = 0.05;
    lights.fogStart = 4;
    lights.fogMost = 1;
    params.gradient("colors").at(0.15, rgba);
    lights.point(0, eye[0], eye[1] + 0.3, eye[2] - 1.5, 26, rgba, 2.5);
  }

  drawGl(target: RenderTarget): void {
    const { ctx, scope, mesh } = this;
    const space = ctx?.space;
    if (!ctx || !space || !mesh) return;
    const { params } = this.env;
    const texture = Math.max(0, TEXTURES.indexOf(params.str("texture") as (typeof TEXTURES)[number]));
    const program = this.programs[texture].use().f("uResolution", target.width, target.height);
    scope.bind(target);
    this.uniforms.apply(program, ctx, this.phase);
    this.lights.apply(program, space, target.width / target.height);
    program.m("uViewProjection", space.viewProjection);
    program.f("uTube", this.first(space.eye[2]), this.history.step, this.sides, params.num("width"));
    program.f("uTube2", params.num("music"), params.num("twist"), Math.max(0, SHAPES.indexOf(params.str("shape") as (typeof SHAPES)[number])), params.num("rings"));
    program.f("uRingLevel", this.ringLevel);
    program.t("uHistory", this.historyTexture);
    solid(this.scope.gl, false);
    drawMesh(this.scope.gl, mesh);
  }

  dispose(): void {
    // The scope frees everything.
  }
}

export const create: LayerModule["create"] = async (plain) => {
  const env = plain as unknown as LayerEnv<P>;
  if (env.backend !== "webgl2" || !env.gl) return new Tunnel2d(env);
  const scope = env.gl;
  const params = uniformLines(env.params.list);
  const vertex = vertexSource(`${attributes()}${VERTEX}`, `${HISTORY_GLSL}${CURVE_GLSL}${SHARED}`).source;
  const programs = await Promise.all(
    TEXTURES.map((_, i) => scope.program(FRAGMENT, { vertex, before: `#define TEXTURE ${i}\n${params}${HISTORY_GLSL}${SHARED}${LIGHT_GLSL}`, label: "tunnel" })),
  );
  return new Tube(env, scope, programs);
};
