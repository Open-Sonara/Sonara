/**
 * Solids in space: one shape drawn as many copies at once (instancing), placed by arrange.ts. A ball or ring alone is
 * moved by the music over its surface; many move one by one. Lit by a sun, the sky and three lights in the palette's
 * colors that circle them. A floor, when wanted, carries their soft shadows and a faint mirror image. Everything else
 * of the picture stays clear, so the solids float over the layers below.
 */
import { glide } from "../../analysis/features";
import { vertexSource } from "../../render/gl/glsl";
import type { Program } from "../../render/gl/program";
import type { GlScope } from "../../render/gl/scope";
import { ParamUniforms, uniformLines } from "../../render/gl/shader-layer";
import type { RenderTarget } from "../../render/gl/targets";
import { attributes, drawMesh, Instances, solid, uploadMesh, type GpuMesh } from "../../render/gl3d/gpu";
import { LIGHT_GLSL, Lights } from "../../render/gl3d/light";
import { memo, renew } from "../../render/gl3d/math";
import { box, extrude, grid, polygon, segmentsFor, sphere, torus, type MeshData } from "../../render/gl3d/mesh";
import type { LayerEnv, LayerInstance, LayerModule, UpdateContext } from "../../render/types";
import { MAX_SOLIDS, REACH, Solids } from "./arrange";
import { Objects2d } from "./canvas";
import type { PARAMS } from "./spec";

type P = typeof PARAMS;

export const SHAPES = ["sphere", "box", "torus", "prism", "star"] as const;
export const MATERIALS = ["matte", "glossy", "metal", "glass", "glow"] as const;
const REACTS = ["spectrum", "waveform", "none"] as const;
const SPECTRUM = 16;
const WAVE = 32;

/** The shapes, about 1 across; prisms stand upright, stars face the camera's way. */
export function shapeMesh(shape: string, detail: number): MeshData {
  const round = segmentsFor(detail, 16, 64);
  if (shape === "box") return box(1, 1, 1);
  if (shape === "torus") return torus(0.36, 0.14, round, Math.max(8, Math.round(round / 2)));
  if (shape === "prism" || shape === "star") {
    const mesh = shape === "prism" ? extrude(polygon(6, 0.5), 0.9) : extrude(polygon(5, 0.55, 0.45), 0.26);
    if (shape === "prism") upright(mesh);
    return mesh;
  }
  return sphere(0.5, round, Math.max(8, Math.round(round * 0.6)));
}

/** Turns a mesh a quarter about x (z becomes up): the same handedness, so the triangles still face out. */
function upright(mesh: MeshData): void {
  for (const a of [mesh.positions, mesh.normals])
    for (let i = 0; i < a.length; i += 3) {
      const y = a[i + 1];
      a[i + 1] = a[i + 2];
      a[i + 2] = -y;
    }
}

const SHARED = `
uniform mat4 uViewProjection;
/** x: how far the surface of the one in the middle moves, y: shape, z: the floor's height, w: -1 for the mirror image. */
uniform vec4 uSolid;
/** x: the floor's radius, y: how much it mirrors, z: material, w: how much the music lights the solids. */
uniform vec4 uLook2;
`;

const VERTEX = `
uniform float uSpectrum[${SPECTRUM}];
uniform float uWave[${WAVE}];
uniform float uReact;
/** Low, middle and high sounds, smoothed, for the one in the middle. */
uniform vec3 uHeard;
out vec3 vWorld;
out vec3 vNormal;
out vec3 vLocal;
out vec3 vInfo;
out vec2 vUv;

mat3 turnOf(vec3 a) {
  float cy = cos(a.x), sy = sin(a.x), cp = cos(a.y), sp = sin(a.y), cr = cos(a.z), sr = sin(a.z);
  mat3 yaw = mat3(cy, 0.0, -sy, 0.0, 1.0, 0.0, sy, 0.0, cy);
  mat3 pitch = mat3(1.0, 0.0, 0.0, 0.0, cp, sp, 0.0, -sp, cp);
  mat3 roll = mat3(cr, sr, 0.0, -sr, cr, 0.0, 0.0, 0.0, 1.0);
  return yaw * pitch * roll;
}
float spectrumAt(float t) {
  float x = clamp(t, 0.0, 1.0) * ${(SPECTRUM - 1).toFixed(1)};
  int i = int(x);
  return mix(uSpectrum[i], uSpectrum[min(i + 1, ${SPECTRUM - 1})], fract(x));
}
float waveAt(float t) {
  float x = clamp(t, 0.0, 1.0) * ${(WAVE - 1).toFixed(1)};
  int i = int(x);
  return mix(uWave[i], uWave[min(i + 1, ${WAVE - 1})], fract(x));
}
/** Smooth lobes over a ball's surface, k of them across, drifting with t. */
float lobes(vec3 d, float k, float t) {
  return 0.5 + 0.25 * sin(dot(d, vec3(0.8, 0.5, 0.33)) * k + t) * cos(dot(d, vec3(-0.3, 0.72, 0.62)) * k - t * 0.7)
    + 0.25 * sin(dot(d, vec3(0.2, -0.6, 0.77)) * k * 1.3 + t * 0.6);
}
/**
 * How far the surface moves out in direction d. The frequencies: low sounds swell it in large soft lobes, the middle
 * in smaller ones, high sounds ripple it finely. The waveform: spikes round its middle.
 */
float pushed(vec3 d) {
  if (uReact > 1.5) return 0.0;
  float t = uTime;
  if (uReact < 0.5)
    return uHeard.x * lobes(d, 2.6, t * 0.5) * 0.9 + uHeard.y * lobes(d.zxy, 5.0, t * 0.8) * 0.38 + uHeard.z * lobes(d.yzx, 9.0, t * 1.2) * 0.12;
  float lat = acos(clamp(d.y, -1.0, 1.0)) / PI;
  float around = atan(d.z, d.x) / TAU + 0.5;
  return waveAt(abs(around * 2.0 - 1.0)) * sin(lat * PI) * (0.5 + 0.7 * lobes(d, 2.0, t * 0.3));
}
void main() {
  vec3 p = aPosition;
  vec3 n = aNormal;
  float moved = uSolid.x * aInstance2.w;
  if (moved > 0.0 && uSolid.y < 0.5) {
    // A ball: moved along its directions, the normal found from two neighbours.
    vec3 d = normalize(p);
    vec3 t1 = normalize(cross(d, abs(d.y) < 0.99 ? vec3(0.0, 1.0, 0.0) : vec3(1.0, 0.0, 0.0)));
    vec3 t2 = cross(d, t1);
    vec3 b = normalize(d + t1 * 0.03);
    vec3 c = normalize(d + t2 * 0.03);
    vec3 a = d * (1.0 + moved * pushed(d));
    b *= 1.0 + moved * pushed(b);
    c *= 1.0 + moved * pushed(c);
    p = a * 0.5;
    n = normalize(cross(b - a, c - a));
    if (dot(n, d) < 0.0) n = -n;
  } else if (moved > 0.0 && uSolid.y > 1.5 && uSolid.y < 2.5) {
    // A ring: its tube swells along the way around.
    float around = aUv.x;
    float k = uReact < 0.5 ? spectrumAt(abs(around * 2.0 - 1.0) * 0.85) : (uReact < 1.5 ? waveAt(abs(around * 2.0 - 1.0)) : 0.0);
    p += n * k * moved * 0.2;
  }
  float scale = aInstance0.w;
  vec3 s = vec3(scale, scale * aInstance1.w, scale);
  mat3 r = turnOf(aInstance1.xyz);
  vec3 world = r * (p * s) + aInstance0.xyz;
  n = normalize(r * (n / s));
  if (uSolid.w < 0.0) {
    world.y = 2.0 * uSolid.z - world.y;
    n.y = -n.y;
  }
  vWorld = world;
  vNormal = n;
  vLocal = p;
  vInfo = aInstance2.xyz;
  vUv = aUv;
  gl_Position = uViewProjection * vec4(world, 1.0);
}
`;

const FRAGMENT = `
in vec3 vWorld;
in vec3 vNormal;
in vec3 vLocal;
in vec3 vInfo;
vec4 draw(vec2 uv) {
  float mirror = uSolid.w < 0.0 ? 1.0 : 0.0;
  float below = uSolid.z - vWorld.y;
  if (mirror > 0.5 && length(vWorld.xz) > uLook2.x) discard;
  vec3 base = pick(u_colors, vInfo.x).rgb;
  float level = vInfo.y;
  vec3 albedo = base;
  if (u_cover > 0.5 && uHasArtwork > 0.5) {
    // Balls show it on their front and back, the rest on their faces.
    vec2 q = uSolid.y < 0.5 ? vec2(vLocal.z >= 0.0 ? vLocal.x : -vLocal.x, vLocal.y) / 0.72 + 0.5 : vUv;
    vec4 art = artwork(q);
    albedo = albedo * (1.0 - art.a) + art.rgb;
  }
  int material = int(uLook2.z + 0.5);
  float rough = 0.3;
  float metal = 0.0;
  vec3 emissive = linear(base) * level * uLook2.w * 0.5;
  if (material == 0) rough = 0.85;
  else if (material == 2) { rough = 0.24; metal = 1.0; }
  else if (material == 4) {
    emissive = linear(base) * (1.3 + level * uLook2.w * 2.2);
    albedo *= 0.2;
  }
  vec3 n = normalize(vNormal);
  vec3 v = normalize(uEye - vWorld);
  if (material == 3) {
    if (dot(n, v) < 0.0) n = -n;
    float rim = pow(1.0 - max(dot(n, v), 0.0), 2.5);
    vec3 c = shade(vWorld, n, albedo * 0.08, 0.04, 0.0, linear(albedo) * (0.12 + rim * 1.1 + level * uLook2.w * 0.6));
    float alpha = clamp(0.22 + rim * 0.78, 0.0, 1.0) * mix(1.0, uLook2.y * exp(-below * 0.8), mirror);
    return vec4(display(fogged(c, vWorld)) * alpha, alpha);
  }
  vec3 c = shade(vWorld, n, albedo, rough, metal, emissive);
  // The mirror image under a floor: faint, and fainter the deeper it goes.
  float alpha = mix(1.0, uLook2.y * exp(-below * 0.8), mirror);
  return vec4(display(fogged(c, vWorld)) * alpha, alpha);
}
`;

const FLOOR_VERTEX = `
out vec3 vWorld;
void main() {
  vWorld = vec3(aPosition.x * uLook2.x * 2.0, uSolid.z, aPosition.z * uLook2.x * 2.0);
  vUv = aUv;
  gl_Position = uViewProjection * vec4(vWorld, 1.0);
}
`;

const FLOOR = `
in vec3 vWorld;
vec4 draw(vec2 uv) {
  float r = length(vWorld.xz) / uLook2.x;
  float fade = 1.0 - smoothstep(0.45, 1.0, r);
  if (fade <= 0.0) discard;
  // Faint circles, as on a turntable.
  float rings = r * 9.0;
  float fw = max(fwidth(rings), 1e-4);
  float line = (1.0 - smoothstep(0.0, fw * 1.5, abs(fract(rings) - 0.5) - 0.48)) * (1.0 - smoothstep(0.3, 1.0, fw));
  vec3 albedo = uBackground.rgb * 0.5 + 0.01 + pick(u_colors, 0.5).rgb * line * 0.1;
  vec3 c = shade(vWorld, vec3(0.0, 1.0, 0.0), albedo, 0.9, 0.0, vec3(0.0));
  float alpha = fade * (1.0 - uLook2.y * 0.6);
  return vec4(display(fogged(c, vWorld)) * alpha, alpha);
}
`;

const SHADOW_VERTEX = `
out vec2 vUv;
out vec2 vSpot;
out float vDark;
void main() {
  float scale = aInstance0.w;
  float lift = max(0.0, aInstance0.y - uSolid.z - scale * aInstance1.w * 0.5);
  // A little away from the sun, wider and lighter the higher the solid floats.
  vec2 at = aInstance0.xz - uSun.xz / max(uSun.y, 0.3) * lift * 0.5;
  float size = scale * (0.75 + lift * 0.35) * max(1.0, aInstance1.w * 0.35);
  vSpot = aPosition.xz * 2.0;
  vUv = aUv;
  vDark = 0.55 * exp(-lift / max(scale * 2.0, 1e-3));
  vec3 world = vec3(at.x + aPosition.x * size * 2.0, uSolid.z + 0.002, at.y + aPosition.z * size * 2.0);
  gl_Position = uViewProjection * vec4(world, 1.0);
}
`;

const SHADOW = `
in vec2 vSpot;
in float vDark;
vec4 draw(vec2 uv) {
  float d = dot(vSpot, vSpot);
  float k = 1.0 - vDark * exp(-d * 3.2) * (1.0 - smoothstep(0.7, 1.0, d));
  return vec4(vec3(k), 1.0);
}
`;

class Shapes implements LayerInstance {
  target = { depth: true, samples: 4 };
  private readonly uniforms: ParamUniforms;
  private readonly lights = new Lights();
  private readonly instances: Instances;
  private readonly solids: Solids;
  private mesh: GpuMesh | null = null;
  private readonly floorMesh: GpuMesh;
  private readonly spotMesh: GpuMesh;
  private readonly built = memo();
  private phase: number;
  private ctx: UpdateContext | null = null;
  private floorY = 0;
  private floorRadius = 1;
  private material = 0;
  private shape = 0;
  private shaped = 0;
  private mirror = 0;
  private readonly spectrum = new Float32Array(SPECTRUM);
  private readonly wave = new Float32Array(WAVE);
  private readonly heard = new Float32Array(3);
  private readonly rgba = new Float32Array(4);

  constructor(
    private readonly env: LayerEnv<P>,
    private readonly scope: GlScope,
    private readonly program: Program,
    private readonly floor: Program,
    private readonly shadow: Program,
  ) {
    this.uniforms = new ParamUniforms(scope, env.params, env.media, env.quality.textureSize);
    this.instances = new Instances(scope, MAX_SOLIDS, 3);
    this.solids = new Solids(env.seed, this.instances.data);
    this.floorMesh = uploadMesh(scope, grid(1, 1, 1, 1));
    this.spotMesh = uploadMesh(scope, grid(1, 1, 1, 1), this.instances);
    this.phase = env.seed * 40;
  }

  update(ctx: UpdateContext): void {
    this.ctx = ctx;
    const { params } = this.env;
    const detail = ctx.quality.detail3d;
    const shape = params.str("shape");
    if (renew(this.built, SHAPES.indexOf(shape as (typeof SHAPES)[number]), detail)) this.build(shape, detail);
    this.target.samples = ctx.quality.antialias && detail >= 0.7 ? 4 : 0;
    this.phase += ctx.dt;
    const arrangement = params.str("arrangement");
    const react = params.str("react");
    this.solids.update({ kind: arrangement, count: params.num("count"), size: params.num("size"), react, amount: params.num("amount"), spin: params.num("spin"), middle: params.bool("middle") }, ctx.frame, ctx.dt, ctx.time);
    this.instances.upload(this.solids.count);
    this.hear(ctx, react);
    // The floor only moves when the arrangement does, never with the beat.
    const k = glide(ctx.dt, 0.6);
    this.floorY += (this.solids.bottom - (arrangement === "grid" ? 0 : 0.15) - this.floorY) * k;
    this.floorRadius += (Math.max(2.5, this.solids.spread * 1.8) - this.floorRadius) * k;
    if (ctx.space) this.sceneLights(ctx.time, params.num("size"));
    this.uniforms.update(ctx.media);
  }

  private build(shape: string, detail: number): void {
    this.mesh?.free();
    this.mesh = uploadMesh(this.scope, shapeMesh(shape, detail), this.instances);
  }

  /** The spectrum and waveform for a single solid's surface, smoothed so that it swells rather than flickers. */
  private hear(ctx: UpdateContext, react: string): void {
    const f = ctx.frame;
    const live = f.basis !== "none";
    const bands = f.bands;
    for (let i = 0; i < SPECTRUM; i += 1) {
      const value = live && f.hasSpectrum && react === "spectrum" ? (bands[Math.min(bands.length - 1, Math.floor((i / SPECTRUM) * bands.length))] ?? 0) : 0;
      this.spectrum[i] += (value - this.spectrum[i]) * glide(ctx.dt, value > this.spectrum[i] ? 0.07 : 0.3);
    }
    for (let k = 0; k < 3; k += 1) {
      let sum = 0;
      for (let i = 0; i < 5; i += 1) sum += this.spectrum[k * 5 + i];
      this.heard[k] = Math.min(1, (sum / 5) * (1 + k * 0.6));
    }
    const wave = f.waveform;
    for (let i = 0; i < WAVE; i += 1) {
      const value = live && f.hasWaveform && wave.length && react === "waveform" ? Math.abs(wave[Math.min(wave.length - 1, Math.floor((i / WAVE) * wave.length))]) * 1.4 : 0;
      this.wave[i] += (Math.min(1, value) - this.wave[i]) * glide(ctx.dt, 0.12);
    }
  }

  private sceneLights(time: number, size: number): void {
    const { params, palette } = this.env;
    const { lights, rgba } = this;
    const bg = palette.background;
    const colors = params.gradient("colors");
    colors.at(0.5, rgba);
    for (let i = 0; i < 3; i += 1) {
      lights.zenith[i] = bg[i] * 0.6 + rgba[i] * 0.35;
      lights.horizon[i] = bg[i] * 0.4 + rgba[i] * 0.55;
      lights.nadir[i] = bg[i] * 0.5;
      lights.sky[i] = bg[i] * 0.5 + rgba[i] * 0.25 + 0.08;
      lights.ground[i] = bg[i] * 0.3 + 0.02;
    }
    lights.aim(-140, 52);
    lights.sunColor[0] = 1;
    lights.sunColor[1] = 0.95;
    lights.sunColor[2] = 0.88;
    lights.sunStrength = 1.7;
    lights.glow = 0.35;
    lights.fogDensity = 0.004;
    lights.fogStart = 8;
    lights.fogMost = 0.3;
    // Three lights in the palette's colors that circle the solids.
    const reach = REACH * size * 1.7;
    for (let i = 0; i < 3; i += 1) {
      const a = time * 0.21 + (i * Math.PI * 2) / 3;
      colors.at(i / 2, rgba);
      lights.point(i, Math.cos(a) * reach, reach * (i === 1 ? -0.25 : 0.55), Math.sin(a) * reach, reach * 4, rgba, 16 * size * size + 4);
    }
  }

  drawGl(target: RenderTarget): void {
    const { ctx, scope, mesh } = this;
    if (!ctx || !ctx.space || !mesh || this.solids.count === 0) return;
    const { gl } = scope;
    const { params } = this.env;
    const material = Math.max(0, MATERIALS.indexOf(params.str("material") as (typeof MATERIALS)[number]));
    const shape = Math.max(0, SHAPES.indexOf(params.str("shape") as (typeof SHAPES)[number]));
    const floor = params.bool("floor");
    this.material = material;
    this.shape = shape;
    this.shaped = shape === 0 || shape === 2 ? 0.35 * params.num("amount") : 0;
    // The mirror image draws every solid twice: not on the lowest settings.
    const mirrors = floor && ctx.quality.detail3d >= 0.4;
    this.mirror = mirrors ? (material === 4 ? 0.5 : material === 0 ? 0.15 : 0.4) : 0;
    scope.bind(target);
    if (floor) {
      if (this.mirror > 0) this.drawSolids(target, mesh, true);
      this.setUp(this.floor, target, false);
      gl.enable(gl.DEPTH_TEST);
      gl.depthMask(true);
      gl.disable(gl.CULL_FACE);
      gl.enable(gl.BLEND);
      gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
      drawMesh(gl, this.floorMesh);
      this.setUp(this.shadow, target, false);
      gl.depthMask(false);
      gl.blendFunc(gl.DST_COLOR, gl.ZERO);
      drawMesh(gl, this.spotMesh, this.solids.count);
    }
    this.drawSolids(target, mesh, false);
    gl.cullFace(gl.BACK);
  }

  private setUp(program: Program, target: RenderTarget, mirrored: boolean): void {
    const ctx = this.ctx!;
    const space = ctx.space!;
    program.use().f("uResolution", target.width, target.height);
    this.uniforms.apply(program, ctx, this.phase);
    this.lights.apply(program, space, target.width / target.height);
    program.m("uViewProjection", space.viewProjection);
    program.f("uSolid", this.shaped, this.shape, this.floorY, mirrored ? -1 : 1);
    program.f("uLook2", this.floorRadius, this.mirror, this.material, this.env.params.num("amount"));
  }

  private drawSolids(target: RenderTarget, mesh: GpuMesh, mirrored: boolean): void {
    const { gl } = this.scope;
    const p = this.program;
    this.setUp(p, target, mirrored);
    p.v("uSpectrum", this.spectrum, 1).v("uWave", this.wave, 1).f("uReact", Math.max(0, REACTS.indexOf(this.env.params.str("react") as (typeof REACTS)[number])));
    p.f("uHeard", this.heard[0], this.heard[1], this.heard[2]);
    if (this.material === 3) {
      // Glass: seen through, both sides, without hiding what is behind it.
      gl.enable(gl.DEPTH_TEST);
      gl.depthMask(false);
      gl.disable(gl.CULL_FACE);
      gl.enable(gl.BLEND);
      gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
    } else {
      solid(gl, true);
      // A mirror image turns the triangles around.
      gl.cullFace(mirrored ? gl.FRONT : gl.BACK);
      if (mirrored) {
        gl.enable(gl.BLEND);
        gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
      }
    }
    drawMesh(gl, mesh, this.solids.count);
  }

  dispose(): void {
    // The scope frees everything.
  }
}

export const create: LayerModule["create"] = async (plain) => {
  const env = plain as unknown as LayerEnv<P>;
  if (env.backend !== "webgl2" || !env.gl) return new Objects2d(env);
  const scope = env.gl;
  const params = uniformLines(env.params.list);
  const before = `${params}${SHARED}${LIGHT_GLSL}`;
  const vertex = vertexSource(`${attributes(3)}${VERTEX}`, `${SHARED}`).source;
  const floorVertex = vertexSource(`${attributes()}out vec2 vUv;\n${FLOOR_VERTEX}`, SHARED).source;
  const shadowVertex = vertexSource(`${attributes(3)}${SHADOW_VERTEX}`, `${SHARED}${LIGHT_GLSL}`).source;
  const [program, floor, shadow] = await Promise.all([
    scope.program(FRAGMENT, { vertex, before, label: "objects" }),
    scope.program(FLOOR, { vertex: floorVertex, before, label: "objects floor" }),
    scope.program(SHADOW, { vertex: shadowVertex, before, label: "objects shadow" }),
  ]);
  return new Shapes(env, scope, program, floor, shadow);
};
