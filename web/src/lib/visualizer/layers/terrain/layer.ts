/**
 * Land that comes toward the viewer. A grid follows the camera in steps of one cell, so every point of the land keeps
 * its height while it passes: mountains from noise outside a valley, and in the valley the frequencies of each moment
 * as a ridge (low in the middle, high at the sides), written into a ring of rows when that row appears at the far end.
 * Sky, sun and fog come from the palette; lines are worked out per pixel, so the land hides what lies behind it.
 */
import { glide } from "../../analysis/features";
import type { Program } from "../../render/gl/program";
import { ParamUniforms, uniformLines } from "../../render/gl/shader-layer";
import type { GlScope } from "../../render/gl/scope";
import type { GlTexture, RenderTarget } from "../../render/gl/targets";
import { vertexSource } from "../../render/gl/glsl";
import { attributes, drawMesh, solid, uploadMesh, type GpuMesh } from "../../render/gl3d/gpu";
import { LIGHT_GLSL, Lights } from "../../render/gl3d/light";
import { grid, segmentsFor } from "../../render/gl3d/mesh";
import type { LayerEnv, LayerInstance, LayerModule, UpdateContext } from "../../render/types";
import { Land2d } from "./canvas";
import { DEPTH, History, LAND_GLSL, WIDTH } from "./land";
import type { PARAMS } from "./spec";

type P = typeof PARAMS;

const VERTEX = `
uniform mat4 uViewProjection;
uniform float uPointSize;
out vec3 vWorld;
out vec3 vNormal;
out vec2 vGrid;
out float vHeight;
out vec2 vUv;
void main() {
  // The grid moves with the camera in whole cells: x by columns, w (along the land) by rows.
  vec2 cell = vec2(aPosition.x, aPosition.z + uGrid.z);
  vec2 p = vec2(uGrid.x + cell.x * uGrid.y, cell.y * uGrid.w);
  float h = landHeight(p);
  float e = 0.35;
  vec3 n = normalize(vec3(landHeight(p - vec2(e, 0.0)) - landHeight(p + vec2(e, 0.0)), 2.0 * e, landHeight(p + vec2(0.0, e)) - landHeight(p - vec2(0.0, e))));
  float level = uLand.w;
  vHeight = h;
  vNormal = n;
  vWorld = vec3(p.x, max(h, level), uLand.x - p.y);
  vGrid = vec2(cell.x + floor(uGrid.x / uGrid.y + 0.5), cell.y);
  vUv = aUv;
  gl_Position = uViewProjection * vec4(vWorld, 1.0);
  gl_PointSize = uPointSize;
}
`;

const FRAGMENT = `
vec4 draw(vec2 uv) {
  vec3 view = vWorld - uEye;
  float tall = clamp(vHeight / max(0.5, 7.0 * uLand.y + 1.5), 0.0, 1.0);
  vec4 ink = pick(u_colors, tall);
  vec3 c;
#if STYLE == 1
  vec3 rock = mix(ink.rgb, ink.rgb * 0.55, smoothstep(0.55, 0.85, 1.0 - vNormal.y));
  c = shade(vWorld, normalize(vNormal), rock, 0.88, 0.0, vec3(0.0));
#else
  // Lines and points stand on dark land, faintly lit so its shape still shows.
  vec3 ground = mix(uBackground.rgb, ink.rgb, 0.06);
  c = shade(vWorld, normalize(vNormal), ground, 0.9, 0.0, vec3(0.0)) * 0.6;
#endif
#if STYLE == 0
  vec2 fw = max(fwidth(vGrid), vec2(1e-4));
  vec2 d = abs(fract(vGrid - 0.5) - 0.5) / fw;
  float width = 0.6 + uGlowAmount * 1.4;
  float across = 1.0 - smoothstep(0.0, width, d.y);
  float along = (1.0 - smoothstep(0.0, width, d.x)) * 0.55;
  // Far away the lines lie closer than a pixel: they fade instead of flickering.
  float fade = 1.0 - smoothstep(0.35, 0.8, max(fw.x, fw.y));
  float halo = exp(-min(d.x, d.y) / (2.0 + 5.0 * uGlowAmount)) * uGlowAmount * 0.35;
  float line = (max(across, along) + halo) * fade;
  c += linear(ink.rgb) * line * (1.2 + 1.6 * uGlowLevel);
#endif
  if (vHeight < uLand.w) {
    vec3 dir = normalize(view);
    vec2 q = vWorld.xz * 0.35 + vec2(uTime * 0.15, -uTime * 0.08);
    vec3 n = normalize(vec3(noise(q) - 0.5, 4.0, noise(q + 7.0) - 0.5));
    vec3 mirror = environment(reflect(dir, n));
    float fres = 0.04 + 0.96 * pow(1.0 - max(-dir.y, 0.0), 5.0);
    c = mix(linear(uBackground.rgb) * 0.3, mirror, fres * 0.85 + 0.1);
  }
  return vec4(display(fogged(c, vWorld)), 1.0);
}
`;

/** The points of the "points" style, on dark land drawn first. */
const DOTS = `
vec4 draw(vec2 uv) {
  float tall = clamp(vHeight / max(0.5, 7.0 * uLand.y + 1.5), 0.0, 1.0);
  vec3 ink = linear(pick(u_colors, tall).rgb) * (1.4 + 1.4 * uGlowLevel);
  vec3 c = fogged(ink, vWorld) - fogged(vec3(0.0), vWorld);
  float r = length(gl_PointCoord - 0.5) * 2.0;
  float a = (1.0 - smoothstep(0.5, 1.0, r)) + exp(-r * 3.0) * uGlowAmount * 0.5;
  return vec4(display(max(c, 0.0)) * a, a);
}
`;

const SKY = `
vec4 draw(vec2 uv) {
  vec3 dir = rayAt(uv);
  vec3 c = environment(dir);
  // The sun: a disc in the gradient's colors, in lines with gaps in its lower half.
  float size = 0.05 + 0.16 * u_sun;
  vec3 toward = normalize(uSun.xyz);
  vec3 side = normalize(cross(toward, vec3(0.0, 1.0, 0.0)));
  vec3 up = cross(side, toward);
  vec2 q = vec2(dot(dir, side), dot(dir, up)) / size;
  float lit = dot(dir, toward) > 0.0 ? 1.0 : 0.0;
  float r = length(q);
  float disc = (1.0 - smoothstep(1.0 - 3.0 * fwidth(r), 1.0, r)) * lit;
#if STYLE == 0
  float band = fract(q.y * 4.0 + uTime * 0.12);
  float cut = q.y < 0.2 ? smoothstep(0.0, 0.08, band - mix(0.05, 0.45, clamp(-q.y, 0.0, 1.0))) : 1.0;
  disc *= cut;
#endif
  vec3 sun = linear(mix(pick(u_colors, 0.45).rgb, pick(u_colors, 1.0).rgb, clamp(q.y * 0.5 + 0.5, 0.0, 1.0)));
  c = mix(c, sun * (1.3 + 0.5 * uSunLevel), disc * step(0.001, u_sun));
  // Faint stars high up, still.
  vec2 s = dir.xz / max(dir.y, 0.05) * 60.0;
  float star = step(0.995, hash(floor(s))) * smoothstep(0.1, 0.5, dir.y) * smoothstep(0.35, 0.05, length(fract(s) - 0.5));
  c += linear(uInk.rgb) * star * 0.5;
  return vec4(display(c), 1.0);
}
`;

const UNIFORMS = (style: number) => `#define STYLE ${style}
uniform vec4 uGrid;
uniform vec4 uLand;
uniform float uGlowLevel, uGlowAmount, uSunLevel;
${LIGHT_GLSL}`;
const INPUTS = `in vec3 vWorld;
in vec3 vNormal;
in vec2 vGrid;
in float vHeight;
`;

const STYLES = ["lines", "land", "points"] as const;

class Terrain implements LayerInstance {
  target = { depth: true, samples: 4 };
  private readonly uniforms: ParamUniforms;
  private readonly lights = new Lights();
  private readonly history: History;
  private readonly historyTexture: GlTexture;
  private mesh: GpuMesh | null = null;
  private detail = -1;
  private cols = 0;
  private rows = 0;
  private shift = 0;
  private glowLevel = 0;
  private sunLevel = 0;
  private ctx: UpdateContext | null = null;
  private readonly rgba = new Float32Array(4);

  constructor(
    private readonly env: LayerEnv<P>,
    private readonly scope: GlScope,
    /** Lines, land, the dark land under points. */
    private readonly programs: Program[],
    private readonly sky: Program[],
    private readonly dots: Program,
  ) {
    this.uniforms = new ParamUniforms(scope, env.params, env.media, env.quality.textureSize);
    this.history = new History();
    this.historyTexture = scope.texture({ width: this.history.bands, height: this.history.rows, format: "r8", wrap: "repeat" }, this.history.data);
    this.shift = env.seed * 400;
  }

  update(ctx: UpdateContext): void {
    this.ctx = ctx;
    const { params } = this.env;
    const space = ctx.space;
    // The land coming closer is movement like the camera's: almost none with reduced motion.
    this.shift += ctx.dt * params.num("speed") * 4 * Math.min(1, ctx.motion);
    const f = ctx.frame;
    this.glowLevel += (f.treble * 0.6 + f.energy * 0.4 - this.glowLevel) * glide(ctx.dt, this.glowLevel < f.treble ? 0.12 : 0.5);
    this.sunLevel += (f.bass - this.sunLevel) * glide(ctx.dt, 0.35);
    const detail = ctx.quality.detail3d;
    if (detail !== this.detail) this.build(detail);
    this.target.samples = ctx.quality.antialias && detail >= 0.7 ? 4 : 0;
    if (space) {
      const w = space.travel + this.shift;
      this.history.advance(Math.floor(w / this.history.step) - 3 + this.rows, f, ctx.dt);
      if (this.history.changed) this.scope.upload(this.historyTexture, this.history.data);
    }
    this.uniforms.update(ctx.media);
    this.sceneLights();
  }

  private build(detail: number): void {
    this.detail = detail;
    this.mesh?.free();
    this.cols = segmentsFor(detail, 70, 150);
    this.rows = segmentsFor(detail, 56, 110);
    this.history.step = DEPTH / this.rows;
    // Integer cells: x −cols/2…cols/2, row 0…rows.
    const mesh = grid(this.cols, this.rows, this.cols, this.rows);
    for (let i = 2; i < mesh.positions.length; i += 3) mesh.positions[i] += this.rows / 2;
    this.mesh = uploadMesh(this.scope, mesh);
  }

  private sceneLights(): void {
    const { params } = this.env;
    const { lights, rgba } = this;
    const sky = params.gradient("sky");
    sky.at(0, rgba);
    lights.horizon.set(rgba.subarray(0, 3));
    sky.at(1, rgba);
    lights.zenith.set(rgba.subarray(0, 3));
    for (let i = 0; i < 3; i += 1) lights.nadir[i] = lights.horizon[i] * 0.25;
    params.gradient("colors").at(0.9, rgba);
    lights.sunColor.set(rgba.subarray(0, 3));
    lights.aim(0, 5);
    lights.sunStrength = 1.6;
    for (let i = 0; i < 3; i += 1) {
      lights.sky[i] = lights.zenith[i] * 0.6 + lights.horizon[i] * 0.4;
      lights.ground[i] = lights.horizon[i] * 0.2;
    }
    lights.glow = 0.15 + 0.45 * params.num("sun");
    lights.fogDensity = 0.022;
    lights.fogStart = 10;
    lights.fogMost = 0.92;
  }

  drawGl(target: RenderTarget): void {
    const { ctx, scope, mesh } = this;
    const space = ctx?.space;
    if (!ctx || !space || !mesh) return;
    const { gl } = scope;
    const { params } = this.env;
    const style = Math.max(0, STYLES.indexOf(params.str("style") as (typeof STYLES)[number]));
    const aspect = target.width / target.height;
    const step = this.history.step;
    const w = space.travel + this.shift;
    const dx = WIDTH / this.cols;
    const first = Math.floor(w / step) - 3;
    const level = params.num("water") > 0 ? params.num("water") * 2.6 - 0.4 : -99;

    const sky = this.sky[style === 0 ? 0 : 1];
    sky.use();
    this.setup(sky, space, aspect, first, dx, step, level);
    scope.draw(sky, target);

    const program = this.programs[style];
    scope.bind(target);
    program.use().f("uResolution", target.width, target.height);
    this.setup(program, space, aspect, first, dx, step, level);
    solid(gl, false);
    if (style === 2) {
      // Dark land first, a little behind, so points behind mountains are hidden.
      gl.enable(gl.POLYGON_OFFSET_FILL);
      gl.polygonOffset(1, 1);
    }
    drawMesh(gl, mesh);
    gl.disable(gl.POLYGON_OFFSET_FILL);
    if (style === 2) {
      const dots = this.dots.use().f("uResolution", target.width, target.height);
      this.setup(dots, space, aspect, first, dx, step, level);
      dots.f("uPointSize", Math.max(1.5, (2 + params.num("glow") * 3) * ctx.size.ratio));
      gl.depthMask(false);
      gl.enable(gl.BLEND);
      gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
      drawMesh(gl, mesh, 0, gl.POINTS);
    }
  }

  private setup(program: Program, space: NonNullable<UpdateContext["space"]>, aspect: number, first: number, dx: number, step: number, level: number): void {
    const { params } = this.env;
    this.uniforms.apply(program, this.ctx!, this.shift);
    this.lights.apply(program, space, aspect);
    program.m("uViewProjection", space.viewProjection);
    program.f("uGrid", Math.round(space.eye[0] / dx) * dx, dx, first, step);
    program.f("uLand", this.shift, params.num("mountains"), params.num("music"), level);
    program.f("uGlowLevel", this.glowLevel).f("uGlowAmount", params.num("glow")).f("uSunLevel", this.sunLevel);
    program.t("uHistory", this.historyTexture);
    program.f("uPointSize", 1);
  }

  dispose(): void {
    // The scope frees everything.
  }
}

export const create: LayerModule["create"] = async (plain) => {
  const env = plain as unknown as LayerEnv<P>;
  if (env.backend !== "webgl2" || !env.gl) return new Land2d(env);
  const scope = env.gl;
  const params = uniformLines(env.params.list);
  const vertex = vertexSource(`${attributes()}${VERTEX}`, LAND_GLSL).source;
  const program = (body: string, style: number, label: string) => scope.program(body, { vertex, before: `${params}${UNIFORMS(style)}${INPUTS}`, label });
  const [lines, land, under, points, skyLines, skyLand] = await Promise.all([
    program(FRAGMENT, 0, "terrain"),
    program(FRAGMENT, 1, "terrain"),
    program(FRAGMENT, 2, "terrain"),
    program(DOTS, 2, "terrain points"),
    scope.program(SKY, { before: `${params}${UNIFORMS(0)}`, label: "terrain sky" }),
    scope.program(SKY, { before: `${params}${UNIFORMS(1)}`, label: "terrain sky" }),
  ]);
  return new Terrain(env, scope, [lines, land, under], [skyLines, skyLand], points);
};
