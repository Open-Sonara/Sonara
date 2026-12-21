/**
 * A city at night along an avenue that goes on forever. Lots follow the camera in steps of one lot; what stands on a lot
 * follows from its place (plan.ts), so nothing is stored and nothing jumps. Towers are one instanced box whose shader
 * places and sizes it; windows, neon edges and street are worked out per pixel, and windows far away become their
 * average instead of shimmering. Each tower's windows follow one band of the music, slowly. Traffic and rain are
 * instanced quads whose places follow from time, so they move evenly and never flicker.
 */
import { glide } from "../../analysis/features";
import { vertexSource } from "../../render/gl/glsl";
import type { Program } from "../../render/gl/program";
import type { GlScope } from "../../render/gl/scope";
import { ParamUniforms, uniformLines } from "../../render/gl/shader-layer";
import type { RenderTarget } from "../../render/gl/targets";
import { attributes, drawMesh, glowing, solid, uploadMesh, type GpuMesh } from "../../render/gl3d/gpu";
import { LIGHT_GLSL, Lights } from "../../render/gl3d/light";
import { box, grid, segmentsFor } from "../../render/gl3d/mesh";
import type { LayerEnv, LayerInstance, LayerModule, Space, UpdateContext } from "../../render/types";
import { City2d } from "./canvas";
import { BEHIND, CROSS, LOT, PLAN_GLSL } from "./plan";
import type { PARAMS } from "./spec";

type P = typeof PARAMS;

const BANDS = 32;

/** Shared by all programs of the layer. */
const UNIFORMS = `
uniform mat4 uViewProjection;
uniform vec4 uCity;
uniform vec4 uLook3;
uniform vec4 uRain;
uniform vec4 uBands[${BANDS / 4}];
float bandLevel(float b) {
  int i = int(clamp(b, 0.0, 0.999) * ${BANDS.toFixed(1)});
  vec4 v = uBands[i / 4];
  int k = i - (i / 4) * 4;
  return k == 0 ? v.x : k == 1 ? v.y : k == 2 ? v.z : v.w;
}
`;

const TOWER_VERTEX = `
out vec3 vWorld;
out vec3 vNormal;
out vec3 vLocal;
flat out vec3 vSize;
flat out vec4 vLook;
out vec2 vUv;
void main() {
  float columns = uCity.y;
  float id = float(gl_InstanceID);
  float col = mod(id, columns * 2.0);
  float lot = floor(id / (columns * 2.0)) + uCity.x;
  float column = col < columns ? -(col + 1.0) : col - columns + 1.0;
  vec4 h, g;
  towerAt(column, lot, columns, uCity.z, uCity.w, h, g);
  vec3 local = aPosition * h.xzy + vec3(0.0, h.z * 0.5, 0.0);
  vWorld = vec3(g.w, 0.0, -(lot + 0.5) * LOT) + local;
  vLocal = local;
  vSize = h.xzy;
  vNormal = aNormal;
  vLook = vec4(h.w, g.x, g.y, g.z);
  vUv = aUv;
  gl_Position = uViewProjection * vec4(vWorld, 1.0);
}
`;

const TOWER_FRAGMENT = `
in vec3 vWorld;
in vec3 vNormal;
in vec3 vLocal;
flat in vec3 vSize;
flat in vec4 vLook;
vec4 draw(vec2 uv) {
  vec3 n = normalize(vNormal);
  bool roof = n.y > 0.5;
  float across = abs(n.x) > 0.5 ? vLocal.z : vLocal.x;
  float half_ = abs(n.x) > 0.5 ? vSize.z * 0.5 : vSize.x * 0.5;
  vec2 f = vec2(across + half_, vLocal.y);
  vec2 g = f / vec2(0.62, 0.82);
  vec2 cell = floor(g);
  vec2 inside = fract(g);
  vec2 fw = fwidth(g);
  vec2 soft = max(fw, vec2(0.02));
  // Each direction on its own: seen at a slant, windows run together sideways but their floors stay apart.
  vec2 farAway = smoothstep(vec2(0.4), vec2(1.0), fw);
  // Small panes, not too bright: large bright ones sweeping past in a flight add up to flicker.
  vec2 frame = smoothstep(vec2(0.28, 0.3) - soft, vec2(0.28, 0.3) + soft, inside) * (1.0 - smoothstep(vec2(0.72, 0.7) - soft, vec2(0.72, 0.7) + soft, inside));
  frame = mix(frame, vec2(0.44, 0.4), farAway);
  float pane = frame.x * frame.y;
  // Rounded: the interpolated normal differs in its last digits from pixel to pixel, and a hash shows that as grain.
  float face = floor(dot(n, vec3(1.0, 0.0, 3.0)) + 0.5);
  float share = uLook3.x * vLook.y;
  float lit = step(hash(cell + vec2(vLook.x * 97.0 + face, vLook.z * 53.0)), share);
  lit = mix(lit, share, max(farAway.x, farAway.y));
  float level = bandLevel(vLook.x * 0.75);
  float warm = hash(cell.yx + vLook.zx * 31.0);
  vec3 light = linear(mix(u_windows.rgb, u_windows.rgb * vec3(1.0, 0.82, 0.62), warm * 0.7 * (1.0 - farAway.x)));
  float bright = 0.38 + uLook3.y * level * 1.4;
  // Close to the camera the windows are dimmer: big bright ones sweeping past would flicker at the picture's edges.
  float close = mix(0.1, 1.0, smoothstep(6.0, 30.0, length(vWorld - uEye)));
  float windows = lit * pane * bright * step(1.6, vLocal.y) * close;
  // The ground floor: a band of shop light.
  float shop = smoothstep(0.35, 0.45, vLocal.y) * (1.0 - smoothstep(1.05, 1.15, vLocal.y)) * step(0.5, vSize.y) * 0.18 * close;
  float edge = min(half_ - abs(across), vSize.y - vLocal.y);
  float ew = max(fwidth(edge), 0.004);
  float neon = vLook.w * uLook3.z * (1.0 - smoothstep(0.05, 0.05 + ew * 1.5, edge)) * (roof ? 0.0 : 1.0);
  float glow = vLook.w * uLook3.z * exp(-edge * 4.0) * 0.25 * (roof ? 0.0 : 1.0);
  vec3 neonColor = linear(pick(u_colors, vLook.z).rgb) * 2.6;
  vec3 emissive = roof ? vec3(0.0) : light * (windows + shop) + neonColor * (neon + glow) * mix(0.35, 1.0, close);
  vec3 wall = mix(uBackground.rgb, vec3(0.08, 0.09, 0.12), 0.5);
  vec3 c = shade(vWorld, n, wall, roof ? 0.8 : 0.32, 0.25, emissive);
  return vec4(display(fogged(c, vWorld)), 1.0);
}
`;

const GROUND_VERTEX = `
out vec3 vWorld;
out vec2 vUv;
void main() {
  vWorld = vec3(uEyeAt.x + aPosition.x * 500.0, 0.0, uEyeAt.z + aPosition.z * 500.0);
  vUv = aUv;
  gl_Position = uViewProjection * vec4(vWorld, 1.0);
}
`;

const GROUND_FRAGMENT = `
in vec3 vWorld;
vec4 draw(vec2 uv) {
  vec3 view = normalize(vWorld - uEye);
  float x = abs(vWorld.x);
  // Lanes, a dashed middle line, pavements, and the streets that cross.
  float lot = mod(-vWorld.z / LOT, ${CROSS.toFixed(1)});
  float crossing = step(lot, 1.0);
  float fwx = max(fwidth(vWorld.x), 1e-3);
  float dash = step(0.5, fract(vWorld.z * 0.25));
  float middle = (1.0 - smoothstep(0.06, 0.06 + fwx * 1.5, x)) * dash * (1.0 - crossing);
  float lane = (1.0 - smoothstep(0.04, 0.04 + fwx * 1.5, abs(x - 1.9))) * dash * 0.5 * (1.0 - crossing);
  float pavement = step(AVENUE - 1.2, x);
  float far = 1.0 - smoothstep(0.2, 0.6, fwidth(vWorld.z) * 2.0);
  vec3 asphalt = mix(vec3(0.035, 0.037, 0.045), vec3(0.06, 0.062, 0.07), pavement);
  vec3 marks = vec3(0.6, 0.58, 0.5) * (middle + lane) * far;
  vec3 c = shade(vWorld, vec3(0.0, 1.0, 0.0), asphalt + marks, 0.3, 0.0, linear(marks) * 0.4);
  return vec4(display(fogged(c, vWorld)), 1.0);
}
`;

const SKY = `
vec4 draw(vec2 uv) {
  vec3 dir = rayAt(uv);
  vec3 c = environment(dir);
  vec2 s = dir.xz / max(dir.y, 0.05) * 50.0;
  float star = step(0.996, hash(floor(s))) * smoothstep(0.15, 0.5, dir.y) * smoothstep(0.35, 0.05, length(fract(s) - 0.5));
  c += linear(uInk.rgb) * star * 0.35;
  return vec4(display(c), 1.0);
}
`;

/** Pairs of lights on the avenue: toward the camera on the left, away on the right. */
const CAR_VERTEX = `
uniform vec3 uCamRightV, uCamUpV;
uniform vec2 uStream;
out vec3 vWorld;
out vec4 vCar;
out vec2 vUv;
void main() {
  float id = float(gl_InstanceID);
  float lane = mod(id, 4.0);
  float toward = lane < 2.0 ? 1.0 : 0.0;
  float x = toward > 0.5 ? -(1.0 + lane * 1.3) : 1.0 + (lane - 2.0) * 1.3;
  float speed = mix(6.0, 13.0, hash(vec2(id, 3.1)));
  float span = 180.0;
  float at = hash(vec2(id, 7.7)) * span + (toward > 0.5 ? 1.0 : -1.0) * speed * uStream.x;
  float edge = uStream.y + 20.0;
  float z = edge - mod(edge - at, span);
  vec3 center = vec3(x, 0.55, z);
  vec2 q = aPosition.xz * 2.0;
  vWorld = center;
  vCar = vec4(q, toward, hash(vec2(id, 1.3)));
  vUv = aUv;
  gl_Position = uViewProjection * vec4(center + uCamRightV * q.x * 0.55 + uCamUpV * q.y * 0.18, 1.0);
}
`;

const CAR_FRAGMENT = `
in vec3 vWorld;
in vec4 vCar;
vec4 draw(vec2 uv) {
  vec2 q = vCar.xy;
  float d = min(length((q - vec2(-0.55, 0.0)) * vec2(1.0, 0.6)), length((q - vec2(0.55, 0.0)) * vec2(1.0, 0.6)));
  float edge = 1.0 - smoothstep(0.6, 1.0, max(abs(q.x), abs(q.y)));
  // Fading as they come close, for the same reason as the windows.
  float core = exp(-d * d * 34.0) * edge * smoothstep(3.0, 12.0, length(vWorld - uEye));
  vec3 head = vec3(1.0, 0.92, 0.78);
  vec3 tail = linear(pick(u_colors, 0.0).rgb);
  vec3 c = (vCar.z > 0.5 ? head * 1.6 : tail * 1.4) * core * uLook3.w;
  float dist = length(vWorld - uEye);
  float fog = min(uFog.w, 1.0 - exp(-max(0.0, dist - uFog.z) * uFog.x));
  c *= 1.0 - fog;
  return vec4(display(c), 0.0);
}
`;

/** Streaks of rain in a box around the camera, at least a pixel wide wherever they are. */
const RAIN_VERTEX = `
uniform vec2 uStream;
out vec3 vWorld;
out vec2 vUv;
out float vFade;
void main() {
  float id = float(gl_InstanceID);
  vec3 h = vec3(hash(vec2(id, 0.37)), hash(vec2(id, 1.91)), hash(vec2(id, 4.13)));
  float box = 34.0;
  vec3 eye = uEye;
  float fall = 22.0;
  vec3 p = vec3(h.x * box * 2.0 - box, 0.0, h.y * box * 2.0 - box);
  p.xz = eye.xz + mod(p.xz - eye.xz + box, box * 2.0) - box;
  p.y = 24.0 - mod(h.z * 24.0 + uStream.x * fall, 24.0);
  vec3 top = p + vec3(0.12, 0.7, 0.0);
  vec4 a = uViewProjection * vec4(p, 1.0);
  vec4 b = uViewProjection * vec4(top, 1.0);
  vec2 sa = a.xy / max(a.w, 1e-3) * uResolution * 0.5;
  vec2 sb = b.xy / max(b.w, 1e-3) * uResolution * 0.5;
  vec2 along = sb - sa;
  vec2 side = normalize(vec2(-along.y, along.x) + 1e-5);
  float wide = 0.7 * uPixelRatio;
  vec4 at = aPosition.z > 0.0 ? b : a;
  at.xy += side * (aPosition.x * 2.0) * wide / (uResolution * 0.5) * at.w;
  vWorld = p;
  vUv = aUv;
  vFade = (a.w > 0.2 && b.w > 0.2 ? 1.0 : 0.0) * smoothstep(box, box * 0.5, length(p.xz - eye.xz));
  gl_Position = at;
}
`;

const RAIN_FRAGMENT = `
in vec3 vWorld;
in float vFade;
vec4 draw(vec2 uv) {
  float across = 1.0 - abs(uv.x * 2.0 - 1.0);
  vec3 c = linear(mix(uInk.rgb, pick(u_colors, 0.5).rgb, 0.3)) * 0.22 * across * vFade * uRain.x;
  float dist = length(vWorld - uEye);
  c *= 1.0 - min(uFog.w, 1.0 - exp(-max(0.0, dist - uFog.z) * uFog.x));
  return vec4(display(c), 0.0);
}
`;

interface Programs {
  sky: Program;
  ground: Program;
  towers: Program;
  cars: Program;
  rain: Program;
}

class City implements LayerInstance {
  target = { depth: true, samples: 4 };
  private readonly uniforms: ParamUniforms;
  private readonly lights = new Lights();
  private readonly bands = new Float32Array(BANDS);
  private readonly quad: GpuMesh;
  private readonly ground: GpuMesh;
  private readonly tower: GpuMesh;
  private columns = 0;
  private lots = 0;
  private rainCount = 0;
  private carCount = 0;
  private stream = 0;
  private mid = 0;
  private ctx: UpdateContext | null = null;
  private readonly rgba = new Float32Array(4);

  constructor(
    private readonly env: LayerEnv<P>,
    private readonly scope: GlScope,
    private readonly programs: Programs,
  ) {
    this.uniforms = new ParamUniforms(scope, env.params, env.media, env.quality.textureSize);
    this.tower = uploadMesh(scope, box(1, 1, 1));
    this.ground = uploadMesh(scope, grid(1, 1, 1, 1));
    this.quad = uploadMesh(scope, grid(1, 1, 1, 1));
    this.stream = env.seed * 100;
  }

  update(ctx: UpdateContext): void {
    this.ctx = ctx;
    const detail = ctx.quality.detail3d;
    this.columns = segmentsFor(detail, 3, 7);
    this.lots = segmentsFor(detail, 16, 30);
    this.rainCount = Math.round(segmentsFor(detail, 600, 2600) * this.env.params.num("rain"));
    this.carCount = Math.round(segmentsFor(detail, 60, 180) * this.env.params.num("traffic"));
    this.target.samples = ctx.quality.antialias && detail >= 0.7 ? 4 : 0;
    this.stream += ctx.dt;
    const f = ctx.frame;
    // Slow enough that whole streets of windows never blink.
    const live = f.hasSpectrum && f.basis !== "none";
    for (let i = 0; i < BANDS; i += 1) {
      const value = live ? f.bands[i] ?? 0 : 0;
      this.bands[i] += (value - this.bands[i]) * glide(ctx.dt, value > this.bands[i] ? 0.18 : 0.7);
    }
    this.mid += (f.mid - this.mid) * glide(ctx.dt, 0.5);
    this.uniforms.update(ctx.media);
    this.sceneLights();
  }

  private sceneLights(): void {
    const { params } = this.env;
    const { lights, rgba } = this;
    const sky = params.gradient("sky");
    sky.at(0, rgba);
    lights.horizon.set(rgba.subarray(0, 3));
    for (let i = 0; i < 3; i += 1) lights.horizon[i] *= 0.55;
    sky.at(1, rgba);
    lights.zenith.set(rgba.subarray(0, 3));
    for (let i = 0; i < 3; i += 1) {
      lights.nadir[i] = lights.zenith[i] * 0.5;
      lights.sky[i] = lights.horizon[i] * 0.35 + lights.zenith[i] * 0.3;
      lights.ground[i] = lights.horizon[i] * 0.1;
    }
    params.gradient("colors").at(0.5, rgba);
    lights.sunColor.set(rgba.subarray(0, 3));
    lights.aim(30, 20);
    lights.sunStrength = 0.25;
    lights.glow = 0;
    lights.fogDensity = 0.004 + 0.03 * params.num("fog");
    lights.fogStart = 8;
    lights.fogMost = 0.97;
    lights.fogHeight = 0.04;
  }

  drawGl(target: RenderTarget): void {
    const { ctx, scope, programs } = this;
    const space = ctx?.space;
    if (!ctx || !space) return;
    const { gl } = scope;
    const aspect = target.width / target.height;
    const along = space.travel;
    const first = Math.floor(-space.eye[2] / LOT) - BEHIND;

    this.setup(programs.sky, space, aspect, first);
    scope.draw(programs.sky, target);

    scope.bind(target);
    solid(gl, false);
    const ground = this.setup(programs.ground.use().f("uResolution", target.width, target.height), space, aspect, first);
    ground.f("uEyeAt", space.eye[0], 0, space.eye[2]);
    drawMesh(gl, this.ground);

    solid(gl, true);
    this.setup(programs.towers.use().f("uResolution", target.width, target.height), space, aspect, first);
    drawMesh(gl, this.tower, this.columns * 2 * (this.lots + BEHIND));

    glowing(gl);
    if (this.carCount > 0) {
      const cars = this.setup(programs.cars.use().f("uResolution", target.width, target.height), space, aspect, first);
      const v = space.view;
      cars.f("uCamRightV", v[0], v[4], v[8]).f("uCamUpV", v[1], v[5], v[9]).f("uStream", this.stream, -along);
      drawMesh(gl, this.quad, this.carCount);
    }
    if (this.rainCount > 0) {
      const rain = this.setup(programs.rain.use().f("uResolution", target.width, target.height), space, aspect, first);
      rain.f("uStream", this.stream, -along).f("uRain", this.env.params.num("rain"), 0, 0, 0);
      drawMesh(gl, this.quad, this.rainCount);
    }
  }

  private setup(program: Program, space: Space, aspect: number, first: number): Program {
    const { params } = this.env;
    program.use();
    this.uniforms.apply(program, this.ctx!, this.stream);
    this.lights.apply(program, space, aspect);
    program.m("uViewProjection", space.viewProjection);
    program.f("uCity", first, this.columns, this.env.seed, params.num("height"));
    program.f("uLook3", params.num("lit"), params.num("music"), params.num("neon") * (0.85 + 0.3 * this.mid), 0.4 + params.num("traffic"));
    program.v("uBands", this.bands, 4);
    return program;
  }

  dispose(): void {
    // The scope frees everything.
  }
}

export const create: LayerModule["create"] = async (plain) => {
  const env = plain as unknown as LayerEnv<P>;
  if (env.backend !== "webgl2" || !env.gl) return new City2d(env);
  const scope = env.gl;
  const params = uniformLines(env.params.list);
  const before = `${params}${UNIFORMS}${LIGHT_GLSL}${PLAN_GLSL}`;
  const vertex = (body: string, extra = "") => vertexSource(`${attributes()}${body}`, `${UNIFORMS}${PLAN_GLSL}${extra}`).source;
  const eyeUniforms = "uniform vec3 uEye;\nuniform vec3 uEyeAt;\n";
  const [sky, ground, towers, cars, rain] = await Promise.all([
    scope.program(SKY, { before, label: "city sky" }),
    scope.program(GROUND_FRAGMENT, { before, vertex: vertex(GROUND_VERTEX, eyeUniforms), label: "city street" }),
    scope.program(TOWER_FRAGMENT, { before, vertex: vertex(TOWER_VERTEX), label: "city towers" }),
    scope.program(CAR_FRAGMENT, { before, vertex: vertex(CAR_VERTEX), label: "city traffic" }),
    scope.program(RAIN_FRAGMENT, { before, vertex: vertex(RAIN_VERTEX, "uniform vec3 uEye;\n"), label: "city rain" }),
  ]);
  return new City(env, scope, { sky, ground, towers, cars, rain });
};
