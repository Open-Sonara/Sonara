/**
 * Draws MilkDrop presets, with Sonara's own reader, equations and shader translator (formats/milk). A step of the
 * picture: motion vectors onto the last picture · the last picture through the mesh or the preset's warp shader · blurred
 * copies of it · shapes, waves and borders on top · and, for the screen only, the preset's last shader or echo and gamma.
 */
import type { MilkPreset } from "../../formats/milk/preset";
import { readPreset } from "../../formats/milk/read";
import { isFile, LAYOUT, type TextureUse } from "../../formats/milk/shader/known";
import { ShaderTextError } from "../../formats/milk/shader/tokens";
import { translateShader } from "../../formats/milk/shader/translate";
import { type Program, ShaderError } from "../../render/gl/program";
import type { GlScope } from "../../render/gl/scope";
import type { GlTexture, PingPong, RenderTarget } from "../../render/gl/targets";
import type { LayerEnv, LayerInstance, UpdateContext } from "../../render/types";
import { StepClock } from "./clock";
import { STRIDE } from "./geometry";
import { isNoise, noiseSize, noiseTexture } from "./noise";
import { MilkScene, MOTION_COUNT } from "./scene";
import { BLUR, COMPOSITE, FINISH, GEOMETRY, GEOMETRY_VERTEX, MIX, SCREEN_VERTEX, SEED, WARP, WARP_VERTEX } from "./shaders";
import { MilkSound } from "./sound";
import type { PARAMS } from "./spec";

type Env = LayerEnv<typeof PARAMS>;

/** A pass that the preset wrote itself. */
interface OwnPass {
  program: Program;
  textures: { use: TextureUse; unit: number }[];
  /** Textures whose size it asks for, and room for the numbers. */
  sizes: string[];
  sizeData: Float32Array;
  files: string[];
}

interface Parts {
  warp: Program;
  composite: Program;
  geometry: Program;
  mix: Program;
  seed: Program;
  blur: Program | null;
  ownWarp: OwnPass | null;
  ownComposite: OwnPass | null;
}

const PICTURES = ["picture_1", "picture_2", "picture_3", "picture_4"] as const;
const BLUR_NAMES = ["blur1", "blur2", "blur3"];
const BLUR_MIN = ["blur1_min", "blur2_min", "blur3_min"];
const BLUR_MAX = ["blur1_max", "blur2_max", "blur3_max"];
const ROAM = [0.3, 1.3, 5, 20];
const SLOW_ROAM = [0.005, 0.008, 0.013, 0.022];
const HUE_SPEED = [0.0143, 0.0107, 0.0129];
const HUE_START = [3, 1, 6];
const HUE_CORNER = [21, 13, 9];
/** Radians per second of the rotations: static, "dynamic", fast, very fast, ultra fast, chance. */
const TURN_SPEED = [0, 0.15, 0.6, 2.4, 9.6, 0];
const BY_CHANCE = 5;

/** Longest side of the picture that lives on from step to step. Presets are soft; what is shown has the full size. */
const longest = (textureSize: number): number => Math.min(2048, Math.round(textureSize * 1.25));

function meshOf(detail: number): { x: number; y: number } {
  if (detail < 0.4) return { x: 32, y: 24 };
  if (detail < 0.9) return { x: 48, y: 36 };
  return { x: 64, y: 48 };
}

/** Chance for shaders, apart from the equations': whether a shader uses it doesn't change what they do. */
class Chance {
  private state: number;
  constructor(seed: number) {
    this.state = (Math.floor(seed * 4294967296) ^ 0x5bf03635) >>> 0 || 1;
  }
  next(): number {
    let x = this.state;
    x ^= x << 13;
    x ^= x >>> 17;
    x ^= x << 5;
    this.state = x >>> 0;
    return this.state / 4294967296;
  }
}

/** The four ways to read a texture: a preset may want the same one in several. */
class Samplers {
  private readonly all: WebGLSampler[];
  constructor(private readonly scope: GlScope) {
    const { gl } = scope;
    this.all = [0, 1, 2, 3].map((i) => {
      const sampler = gl.createSampler();
      const filter = i & 1 ? gl.LINEAR : gl.NEAREST;
      const wrap = i & 2 ? gl.REPEAT : gl.CLAMP_TO_EDGE;
      gl.samplerParameteri(sampler, gl.TEXTURE_MIN_FILTER, filter);
      gl.samplerParameteri(sampler, gl.TEXTURE_MAG_FILTER, filter);
      for (const axis of [gl.TEXTURE_WRAP_S, gl.TEXTURE_WRAP_T, gl.TEXTURE_WRAP_R]) gl.samplerParameteri(sampler, axis, wrap);
      return scope.keep(sampler, () => gl.deleteSampler(sampler));
    });
  }
  /** Puts a texture on a unit, read this way until `release`. */
  bind(unit: number, texture: GlTexture, volume: boolean, linear: boolean, repeat: boolean): void {
    if (unit < 0) return;
    const { gl } = this.scope;
    gl.activeTexture(gl.TEXTURE0 + unit);
    gl.bindTexture(volume ? gl.TEXTURE_3D : gl.TEXTURE_2D, texture.handle);
    gl.bindSampler(unit, this.all[(linear ? 1 : 0) + (repeat ? 2 : 0)]);
  }
  release(unit: number): void {
    if (unit >= 0) this.scope.gl.bindSampler(unit, null);
  }
}

interface Mesh {
  count: number;
  /** With the motion of each vertex, and with one for all. */
  each: WebGLVertexArrayObject;
  even: WebGLVertexArrayObject;
  motion: WebGLBuffer;
}

function meshFor(scope: GlScope, nx: number, ny: number): Mesh {
  const places = new Float32Array((nx + 1) * (ny + 1) * 2);
  const order = new Uint16Array(nx * ny * 6);
  let at = 0;
  for (let j = 0; j <= ny; j += 1)
    for (let i = 0; i <= nx; i += 1) {
      places[at++] = (2 * i) / nx - 1;
      places[at++] = 1 - (2 * j) / ny;
    }
  at = 0;
  for (let j = 0; j < ny; j += 1)
    for (let i = 0; i < nx; i += 1, at += 6) {
      const a = j * (nx + 1) + i;
      order.set([a, a + 1, a + nx + 1, a + 1, a + nx + 2, a + nx + 1], at);
    }
  const buffer = scope.buffer(places);
  const index = scope.buffer(order, { index: true });
  const stride = MOTION_COUNT * 4;
  const motion = scope.buffer((nx + 1) * (ny + 1) * stride, { dynamic: true });
  const place = { location: 0, buffer, size: 2 };
  return {
    count: order.length,
    motion,
    even: scope.vao([place], index),
    each: scope.vao([place, { location: 1, buffer: motion, size: 4, stride }, { location: 2, buffer: motion, size: 4, stride, offset: 16 }, { location: 3, buffer: motion, size: 2, stride, offset: 32 }], index),
  };
}

const evenSide = (x: number): number => Math.max(16, Math.round(x / 2) * 2);
const on = (scene: MilkScene, name: string): number => (scene.value(name) >= 0.5 ? 1 : 0);
const inUnit = (x: number): number => Math.max(0, Math.min(1, x));
function put(out: Float32Array, row: number, x: number, y: number, z: number, w: number): void {
  out[row * 4] = x;
  out[row * 4 + 1] = y;
  out[row * 4 + 2] = z;
  out[row * 4 + 3] = w;
}

class Milkdrop implements LayerInstance {
  private readonly scope: GlScope;
  private readonly scene: MilkScene;
  private readonly sound = new MilkSound();
  private readonly clock = new StepClock();
  private readonly samplers: Samplers;
  private readonly chance: Chance;
  private readonly main: PingPong;
  private readonly blurs: { across: RenderTarget; down: RenderTarget }[] = [];
  /** The last two finished pictures, when steps come slower than frames. */
  private shown: PingPong | null = null;
  private mixing = false;
  private readonly noises = new Map<string, GlTexture>();
  private readonly pictures: { ref: string; texture: GlTexture | null }[] = PICTURES.map(() => ({ ref: "", texture: null }));
  private readonly mesh: Mesh;
  private readonly points: WebGLBuffer;
  private readonly pointsVao: WebGLVertexArrayObject;
  private readonly inputs = new Float32Array(LAYOUT.length * 4);
  private readonly rotations: Float32Array | null;
  /** For each of the 24 rotations: three angles, three speeds, and where it moves to. */
  private readonly turning: Float32Array;
  private readonly hue = new Float32Array(12);
  private readonly hueShift: number[];
  private readonly randomPreset: number[];
  private readonly least = [0, 0, 0];
  private readonly most = [1, 1, 1];
  private readonly wantsSpectrum: boolean;
  private ctx: UpdateContext | null = null;
  private drawn = false;

  constructor(
    private readonly env: Env,
    preset: MilkPreset,
    private readonly parts: Parts,
    /** Files the preset asks for, in the order of the picture parameters. */
    private readonly files: string[],
    blurLevels: number,
    onError: (part: string, message: string) => void,
  ) {
    const scope = (this.scope = env.gl!);
    const size = this.innerSize(env.size.width, env.size.height);
    this.scene = new MilkScene(preset, { seed: env.seed, size, mesh: meshOf(env.quality.detail3d), smooth: env.quality.detail3d >= 0.4, onError });
    this.wantsSpectrum = this.scene.readsSpectrum;
    this.samplers = new Samplers(scope);
    this.main = scope.pingPong({ ...size, format: "rgb10a2" });
    for (let i = 0; i < blurLevels; i += 1) {
      const options = { ...this.blurSize(size, i), format: "rgb10a2" } as const;
      this.blurs.push({ across: scope.target(options), down: scope.target(options) });
    }
    this.mesh = meshFor(scope, this.scene.mesh.x, this.scene.mesh.y);
    this.points = scope.buffer(4, { dynamic: true });
    const point = { buffer: this.points, stride: STRIDE * 4 };
    this.pointsVao = scope.vao([{ ...point, location: 0, size: 4 }, { ...point, location: 1, size: 4, offset: 16 }, { ...point, location: 2, size: 1, offset: 32 }]);

    const chance = (this.chance = new Chance(env.seed));
    this.randomPreset = Array.from({ length: 4 }, () => chance.next());
    this.hueShift = Array.from({ length: 3 }, () => chance.next() * 64);
    this.rotations = [parts.ownWarp, parts.ownComposite].some((p) => p?.program.has("uRot")) ? new Float32Array(24 * 12) : null;
    this.turning = Float32Array.from({ length: 24 * 9 }, (_, i) => (i % 9 < 3 ? chance.next() * Math.PI * 2 : chance.next() * 2 - 1));
  }

  private innerSize(width: number, height: number): { width: number; height: number } {
    const scale = Math.min(1, longest((this.ctx?.quality ?? this.env.quality).textureSize) / Math.max(width, height));
    // Even numbers: the first blurred copy is exactly half as large.
    return { width: evenSide(width * scale), height: evenSide(height * scale) };
  }
  private blurSize(size: { width: number; height: number }, level: number): { width: number; height: number } {
    const by = 2 << level;
    return { width: Math.max(8, Math.round(size.width / by)), height: Math.max(8, Math.round(size.height / by)) };
  }

  update(ctx: UpdateContext): void {
    this.ctx = ctx;
    this.sound.listen(ctx.frame, ctx.dt, this.wantsSpectrum);
    for (let i = 0; i < Math.min(this.files.length, PICTURES.length); i += 1) {
      const ref = this.env.params.str(PICTURES[i]);
      if (ref !== this.pictures[i].ref) this.load(this.pictures[i], ref);
    }
  }

  private load(held: { ref: string; texture: GlTexture | null }, ref: string): void {
    const { scope, env } = this;
    held.ref = ref;
    scope.free(held.texture);
    held.texture = null;
    if (!ref.startsWith("asset:")) return;
    void env.media.image(ref.slice(6)).then(
      (bitmap) => {
        if (bitmap && !scope.disposed && !scope.context.lost && held.ref === ref) held.texture = scope.image(bitmap, { maxSize: env.quality.textureSize });
      },
      () => undefined,
    );
  }

  drawGl(target: RenderTarget): void {
    const { ctx, clock, env, scope, scene } = this;
    if (!ctx) return;
    const { params } = env;
    const size = this.innerSize(target.width, target.height);
    if (size.width !== scene.size.width || size.height !== scene.size.height) this.fit(size);

    let steps = clock.tick(ctx.dt, params.num("speed"));
    if (!this.drawn) {
      // A picture that never took a step is black.
      steps = Math.max(1, steps);
      this.seed();
    }
    const { slow } = clock;
    if (slow) {
      this.shown ??= scope.pingPong({ width: target.width, height: target.height });
      scope.rescale(this.shown, target.width, target.height);
      if (!this.mixing && this.drawn) this.remember();
    }
    const progress = ctx.frame.duration > 0 ? inUnit(ctx.frame.position / ctx.frame.duration) : 0;
    for (let i = 0; i < steps; i += 1) {
      this.sound.step(clock.rate);
      scene.step(this.sound, clock.rate, progress, params.num("reaction"));
      this.fillInputs();
      this.step();
      if (slow) {
        if (!this.drawn) this.remember();
        this.remember();
      }
      this.drawn = true;
    }
    this.mixing = slow;
    if (slow && this.shown) scope.draw(this.parts.mix.use().t("uTexture0", this.shown.write.texture).t("uTexture1", this.shown.read.texture).f("uAmount", clock.between), target);
    else this.composite(target);
    scope.context.reset();
  }

  private fit(size: { width: number; height: number }): void {
    const { scope } = this;
    scope.rescale(this.main, size.width, size.height);
    this.blurs.forEach(({ across, down }, i) => {
      const { width, height } = this.blurSize(size, i);
      scope.resize(across, width, height);
      scope.resize(down, width, height);
    });
    this.scene.resize(size);
  }

  /** MilkDrop starts a preset on the last one's picture; here it's the cover. */
  private seed(): void {
    const { scope, scene, samplers } = this;
    const { shared } = scope.context;
    const program = this.parts.seed.use();
    const unit = program.unit("uTexture0");
    const art = shared.hasArtwork;
    const screen = scene.size.width / scene.size.height;
    const shape = art ? shared.artworkAspect : screen;
    samplers.bind(unit, art ? shared.artwork : this.noise("noise_mq"), false, true, !art);
    program.f("uFit", screen > shape ? 1 : screen / shape, screen > shape ? shape / screen : 1, art ? 0.6 : 0.3);
    scope.draw(program, this.main.read);
    samplers.release(unit);
  }

  /** Keeps what this step looks like, for the frames between it and the next. */
  private remember(): void {
    this.composite(this.shown!.write);
    this.shown!.swap();
  }

  /** From the last picture to the new one. */
  private step(): void {
    const { scope, scene, main } = this;
    const { gl } = scope;
    const { geometry } = scene;
    if (geometry.count > 0) {
      gl.bindBuffer(gl.ARRAY_BUFFER, this.points);
      gl.bufferData(gl.ARRAY_BUFFER, geometry.data, gl.DYNAMIC_DRAW, 0, geometry.count * STRIDE);
    }
    if (scene.onLast > 0) this.lines(main.read, main.write, 0, scene.onLast);
    this.bend();
    this.blur(main.write);
    if (geometry.batches > scene.onLast) this.lines(main.write, main.read, scene.onLast, geometry.batches);
    main.swap();
  }

  /** The last picture through the mesh. */
  private bend(): void {
    const { scope, scene, main, mesh, parts } = this;
    const { gl } = scope;
    const { values } = scene.preset;
    const own = parts.ownWarp;
    const program = (own ? own.program : parts.warp).use();
    scope.bind(main.write);
    if (own) this.feed(own);
    else {
      this.samplers.bind(program.unit("uTexture0"), main.read.texture, false, true, scene.value("wrap") >= 0.5);
      program.f("uDecay", inUnit(scene.value("decay")));
    }
    const time = scene.global("time") * values.warp_speed;
    program.f("uAspect", scene.aspectX, scene.aspectY);
    program.f("uWarp", time, 1 / values.warp_scale);
    program.f("uTurns", 11.68 + 4 * Math.cos(time * 1.413 + 10), 8.77 + 3 * Math.cos(time * 1.113 + 7), 10.54 + 3 * Math.cos(time * 1.233 + 3), 11.49 + 4 * Math.cos(time * 0.933 + 5));
    const m = scene.motion;
    if (scene.even) {
      gl.bindVertexArray(mesh.even);
      gl.vertexAttrib4f(1, m[0], m[1], m[2], m[3]);
      gl.vertexAttrib4f(2, m[4], m[5], m[6], m[7]);
      gl.vertexAttrib2f(3, m[8], m[9]);
    } else {
      gl.bindBuffer(gl.ARRAY_BUFFER, mesh.motion);
      gl.bufferSubData(gl.ARRAY_BUFFER, 0, m);
      gl.bindVertexArray(mesh.each);
    }
    gl.drawElements(gl.TRIANGLES, mesh.count, gl.UNSIGNED_SHORT, 0);
    this.release(own, program);
  }

  /** Smaller and softer copies of the new picture, as many as the shaders read. */
  private blur(from: RenderTarget): void {
    const { scope, scene, samplers, least, most } = this;
    const program = this.parts.blur;
    if (!program) return;
    program.use();
    const unit = program.unit("uTexture0");
    let source = from;
    let low = 0;
    let high = 1;
    for (let i = 0; i < this.blurs.length; i += 1) {
      const { across, down } = this.blurs[i];
      // A copy can't hold more than the one it's made from.
      const min = Math.max(low, Math.min(high - 0.01, scene.value(BLUR_MIN[i])));
      const max = Math.min(high, Math.max(min + 0.01, scene.value(BLUR_MAX[i])));
      least[i] = min;
      most[i] = max;
      samplers.bind(unit, source.texture, false, true, false);
      program.f("uStep", 1 / source.width, 0).f("uRange", (high - low) / (max - min), (low - min) / (max - min)).f("uEdge", 0);
      scope.draw(program, across);
      samplers.bind(unit, across.texture, false, true, false);
      program.f("uStep", 0, 1 / source.height).f("uRange", 1, 0).f("uEdge", i === 0 ? inUnit(scene.value("blur1_edge_darken")) : 0);
      scope.draw(program, down);
      source = down;
      low = min;
      high = max;
    }
    samplers.release(unit);
  }

  /** Lines and shapes, batch by batch; textured ones show `picture`. */
  private lines(target: RenderTarget, picture: RenderTarget, from: number, to: number): void {
    const { scope, scene, samplers } = this;
    const { gl } = scope;
    const program = this.parts.geometry.use();
    const unit = program.unit("uTexture0");
    scope.bind(target);
    samplers.bind(unit, picture.texture, false, true, true);
    gl.bindVertexArray(this.pointsVao);
    gl.enable(gl.BLEND);
    for (let i = from; i < to; i += 1) {
      const { additive, first, count } = scene.geometry.batch(i);
      if (count === 0) continue;
      gl.blendFuncSeparate(gl.SRC_ALPHA, additive ? gl.ONE : gl.ONE_MINUS_SRC_ALPHA, gl.ZERO, gl.ONE);
      gl.drawArrays(gl.TRIANGLES, first, count);
    }
    gl.disable(gl.BLEND);
    samplers.release(unit);
  }

  /** What the person sees. It never comes back into the picture. */
  private composite(into: RenderTarget): void {
    const { scope, scene, main, env, parts } = this;
    const own = parts.ownComposite;
    const program = (own ? own.program : parts.composite).use();
    if (own) this.feed(own);
    else {
      this.samplers.bind(program.unit("uTexture0"), main.read.texture, false, true, scene.value("wrap") >= 0.5);
      const orient = ((Math.floor(scene.value("echo_orient")) % 4) + 4) % 4;
      const zoom = scene.value("echo_zoom");
      program.f("uEcho", inUnit(scene.value("echo_alpha")), Math.abs(zoom) < 0.001 ? 0.001 : zoom, orient % 2 ? -1 : 1, orient >= 2 ? -1 : 1);
      program.f("uLight", Math.max(0, Math.min(8, scene.value("gamma"))), scene.preset.values.fshader);
      program.f("uSwitches", on(scene, "brighten"), on(scene, "darken"), on(scene, "solarize"), on(scene, "invert"));
      program.v("uHue", this.hue, 3);
    }
    program.f("uShow", env.params.num("brightness"), env.params.num("tint"));
    scope.draw(program, into);
    this.release(own, program);
  }

  /** Numbers and pictures for a pass of the preset's own. */
  private feed(pass: OwnPass): void {
    const { program, textures, sizes, sizeData } = pass;
    program.v("uMilk", this.inputs, 4).v("uHue", this.hue, 3);
    if (this.rotations) program.v("uRot", this.rotations, 3);
    for (let i = 0; i < textures.length; i += 1) {
      const { use, unit } = textures[i];
      this.samplers.bind(unit, this.texture(use.texture), use.dim === 3, use.linear, use.repeat);
    }
    if (!sizes.length) return;
    for (let i = 0; i < sizes.length; i += 1) {
      const name = sizes[i];
      const texture = isNoise(name) ? null : this.texture(name);
      const width = texture ? texture.width : noiseSize(name);
      const height = texture ? texture.height : width;
      put(sizeData, i, width, height, 1 / width, 1 / height);
    }
    program.v("uSizes", sizeData, 4);
  }
  /** Sampler objects would also count for the next layer. */
  private release(pass: OwnPass | null, program: Program): void {
    if (!pass) this.samplers.release(program.unit("uTexture0"));
    else for (let i = 0; i < pass.textures.length; i += 1) this.samplers.release(pass.textures[i].unit);
  }

  private texture(name: string): GlTexture {
    if (name === "main") return this.main.read.texture;
    const level = BLUR_NAMES.indexOf(name);
    if (level >= 0 && this.blurs.length) return this.blurs[Math.min(level, this.blurs.length - 1)].down.texture;
    return isNoise(name) ? this.noise(name) : this.picture(name);
  }
  private noise(name: string): GlTexture {
    let texture = this.noises.get(name);
    if (!texture) this.noises.set(name, (texture = noiseTexture(this.scope, name)));
    return texture;
  }
  /** What stands in for a file: the person's picture, the cover, or smooth noise without one. */
  private picture(name: string): GlTexture {
    const { shared } = this.scope.context;
    let at = 0;
    for (let i = 0; i < this.files.length; i += 1) if (this.files[i] === name || this.files[i].startsWith(`${name}_`)) at = i;
    const held = this.pictures[at % PICTURES.length];
    if (held.texture) return held.texture;
    return held.ref === "artwork" && shared.hasArtwork ? shared.artwork : this.noise("noise_hq");
  }

  /** `uMilk` and the other arrays, once per step. */
  private fillInputs(): void {
    const { inputs: a, scene, least, most, chance, randomPreset: r } = this;
    const { width, height } = scene.size;
    const time = scene.global("time");
    const bass = scene.global("bass");
    const mid = scene.global("mid");
    const treb = scene.global("treb");
    const bassSoft = scene.global("bass_att");
    const midSoft = scene.global("mid_att");
    const trebSoft = scene.global("treb_att");
    // In the order of LAYOUT (formats/milk/shader/known.ts).
    put(a, 0, time, scene.global("fps"), scene.global("frame"), scene.global("progress"));
    put(a, 1, bass, mid, treb, (bass + mid + treb) / 3);
    put(a, 2, bassSoft, midSoft, trebSoft, (bassSoft + midSoft + trebSoft) / 3);
    put(a, 3, scene.aspectX, scene.aspectY, 1 / scene.aspectX, 1 / scene.aspectY);
    put(a, 4, width, height, 1 / width, 1 / height);
    put(a, 5, chance.next(), chance.next(), chance.next(), chance.next());
    put(a, 6, r[0], r[1], r[2], r[3]);
    for (let i = 0; i < 4; i += 1) {
      a[28 + i] = 0.5 + 0.5 * Math.cos(time * ROAM[i]);
      a[32 + i] = 0.5 + 0.5 * Math.cos(time * SLOW_ROAM[i]);
      a[36 + i] = 0.5 + 0.5 * Math.sin(time * ROAM[i]);
      a[40 + i] = 0.5 + 0.5 * Math.sin(time * SLOW_ROAM[i]);
    }
    put(a, 11, least[0], most[0], least[1], most[1]);
    put(a, 12, least[2], most[2], scene.value("decay"), scene.value("gamma"));
    put(a, 13, scene.value("echo_zoom"), scene.value("echo_alpha"), scene.value("echo_orient"), scene.preset.values.fshader);
    put(a, 14, Math.log2(width), Math.log2(height), Math.log2(Math.sqrt(width * height)), 0);
    for (let i = 0; i < 32; i += 1) a[60 + i] = scene.q(i);

    const { hue, hueShift } = this;
    for (let corner = 0; corner < 12; corner += 3) {
      let strongest = 0.01;
      for (let k = 0; k < 3; k += 1) {
        const c = 0.6 + 0.3 * Math.sin(time * 30 * HUE_SPEED[k] + HUE_START[k] + (corner / 3) * HUE_CORNER[k] + hueShift[k]);
        hue[corner + k] = c;
        if (c > strongest) strongest = c;
      }
      for (let k = 0; k < 3; k += 1) hue[corner + k] = 0.5 + (0.5 * hue[corner + k]) / strongest;
    }
    if (this.rotations) this.turn(this.rotations, time);
  }

  private angle(i: number, k: number, time: number): number {
    const kind = i >> 2;
    if (kind === BY_CHANCE) return this.chance.next() * Math.PI * 2;
    const speed = this.turning[i * 9 + 3 + k];
    return this.turning[i * 9 + k] + time * TURN_SPEED[kind] * (speed + (speed < 0 ? -0.5 : 0.5));
  }

  /** The matrices `rot_s1` … `rot_rand4`: a rotation and a small movement each, as four rows of three. */
  private turn(out: Float32Array, time: number): void {
    for (let i = 0; i < 24; i += 1) {
      const a = this.angle(i, 0, time);
      const b = this.angle(i, 1, time);
      const c = this.angle(i, 2, time);
      const sa = Math.sin(a);
      const ca = Math.cos(a);
      const sb = Math.sin(b);
      const cb = Math.cos(b);
      const sc = Math.sin(c);
      const cc = Math.cos(c);
      const at = i * 12;
      out[at] = cb * cc;
      out[at + 1] = cb * sc;
      out[at + 2] = -sb;
      out[at + 3] = sa * sb * cc - ca * sc;
      out[at + 4] = sa * sb * sc + ca * cc;
      out[at + 5] = sa * cb;
      out[at + 6] = ca * sb * cc + sa * sc;
      out[at + 7] = ca * sb * sc - sa * cc;
      out[at + 8] = ca * cb;
      for (let k = 0; k < 3; k += 1) out[at + 9 + k] = i >> 2 === BY_CHANCE ? this.chance.next() : this.turning[i * 9 + 6 + k];
    }
  }

  dispose(): void {
    // The scope frees everything.
  }
}

export async function create(plain: LayerEnv): Promise<LayerInstance> {
  const env = plain as unknown as Env;
  const scope = env.gl;
  if (!scope) throw new Error("This layer needs WebGL 2.");
  const { preset, error } = readPreset(env.params.str("preset"));
  if (!preset) throw new Error(error);
  const leftOut = (what: string, why: string) => env.report(`${what} was left out: ${why}`);

  /** The preset's own shader, or null when it has none or it can't be drawn. */
  const ownPass = async (kind: "warp" | "comp"): Promise<OwnPass | null> => {
    const text = preset[kind];
    if (!text.trim()) return null;
    const warp = kind === "warp";
    const label = warp ? "The preset’s warp shader" : "The preset’s composite shader";
    try {
      const { glsl, textures, sizes, files } = translateShader(text, { dialect: preset.language, kind });
      const program = await scope.program(glsl, { raw: true, before: warp ? "vec3 finish(vec3 c) { return c; }" : FINISH, vertex: warp ? WARP_VERTEX : SCREEN_VERTEX, label: kind });
      return { program, textures: textures.map((use) => ({ use, unit: program.unit(use.uniform) })).filter((t) => t.unit >= 0), sizes, sizeData: new Float32Array(sizes.length * 4), files };
    } catch (problem) {
      if (problem instanceof ShaderTextError) leftOut(label, `${problem.message} (line ${problem.line}).`);
      else if (problem instanceof ShaderError) leftOut(label, "the graphics driver doesn’t accept it.");
      else throw problem;
      return null;
    }
  };
  const [ownWarp, ownComposite, warp, composite, blur, geometry, mix, seed] = await Promise.all([
    ownPass("warp"),
    ownPass("comp"),
    scope.program(WARP, { raw: true, vertex: WARP_VERTEX, label: "warp" }),
    scope.program(COMPOSITE, { raw: true, before: FINISH, vertex: SCREEN_VERTEX, label: "composite" }),
    /blur\d/i.test(preset.warp + preset.comp) ? scope.program(BLUR, { raw: true, label: "blur" }) : null,
    scope.program(GEOMETRY, { raw: true, vertex: GEOMETRY_VERTEX, label: "geometry" }),
    scope.program(MIX, { raw: true, label: "mix" }),
    scope.program(SEED, { raw: true, label: "seed" }),
  ]);
  const own = [ownWarp, ownComposite].filter((pass) => pass !== null);
  const files = [...new Set(own.flatMap((pass) => pass.files))].filter(isFile).sort();
  const levels = Math.max(0, ...own.flatMap((pass) => pass.textures.map((t) => BLUR_NAMES.indexOf(t.use.texture) + 1)));
  return new Milkdrop(env, preset, { warp, composite, geometry, mix, seed, blur, ownWarp, ownComposite }, files, levels, (part, message) => leftOut(`The preset’s code “${part}”`, `${message}.`));
}
