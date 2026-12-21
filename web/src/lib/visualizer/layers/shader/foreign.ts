/** The same for shaders from elsewhere: the uniforms Shadertoy and ISF give, and pictures the way round they expect. */
import type { AnalysisFrame } from "../../analysis/frame";
import { ParamUniforms } from "../../render/gl/shader-layer";
import type { Program } from "../../render/gl/program";
import type { GlScope } from "../../render/gl/scope";
import type { GlTexture, RenderTarget } from "../../render/gl/targets";
import type { UpdateContext } from "../../render/types";
import type { Channel, PlanPass, ShaderPlan } from "./common";
import { DeclaredUniforms, type Feed, type FeedEnv } from "./feed";
import type { IsfPlan } from "./isf";
import { SOUND_WIDTH, toyNoise, ToyLevels, toyWave } from "./sound";

const TURN = `
uniform sampler2D uSource;
uniform vec2 uCrop;
vec4 draw(vec2 uv) { vec2 p = (uv - 0.5) * uCrop + 0.5; return texture(uSource, vec2(p.x, 1.0 - p.y)); }
`;

/**
 * Our pictures have their first row at the top; these shaders count from the bottom. A copy is drawn once, when the
 * picture changes. `fit`: cut to this shape (width / height), for shaders that lay it over the whole picture.
 */
class Upright {
  private copy: RenderTarget | null = null;
  private from: WebGLTexture | null = null;
  private shape = 0;

  constructor(
    private readonly scope: GlScope,
    private readonly program: Program,
  ) {}

  get texture(): GlTexture | null {
    return this.copy?.texture ?? null;
  }

  refresh(source: GlTexture | null, fit: number): void {
    const handle = source?.handle ?? null;
    // Shapes change with every pixel while a window is resized; a small difference doesn't show.
    if (handle === this.from && (fit === 0 || !source || Math.abs(this.shape / fit - 1) < 0.03)) return;
    this.scope.free(this.copy);
    this.copy = null;
    this.from = handle;
    this.shape = fit;
    if (!source) return;
    const own = source.width / source.height;
    const x = fit > 0 && own > fit ? fit / own : 1;
    const y = fit > 0 && own < fit ? own / fit : 1;
    const { gl } = this.scope;
    this.copy = this.scope.target({ width: Math.max(1, Math.round(source.width * x)), height: Math.max(1, Math.round(source.height * y)), format: "rgba8", mipmaps: true, wrap: "repeat" });
    this.program.use().t("uSource", source).f("uCrop", x, y);
    this.scope.draw(this.program, this.copy);
    gl.activeTexture(gl.TEXTURE15);
    gl.bindTexture(gl.TEXTURE_2D, this.copy.texture.handle);
    gl.generateMipmap(gl.TEXTURE_2D);
  }
}

/** Sound as a 512 × 2 picture of bytes in all colors. */
class SoundPicture {
  readonly texture: GlTexture;
  private readonly bytes = new Uint8Array(SOUND_WIDTH * 2 * 4).fill(255);

  constructor(private readonly scope: GlScope) {
    this.texture = scope.texture({ width: SOUND_WIDTH, height: 2 }, this.bytes);
  }

  set(row: 0 | 1, values: Float32Array): void {
    const { bytes } = this;
    for (let i = 0; i < SOUND_WIDTH; i += 1) {
      const at = (row * SOUND_WIDTH + i) * 4;
      bytes[at] = bytes[at + 1] = bytes[at + 2] = values[i] * 255;
    }
  }
  upload(): void {
    this.scope.upload(this.texture, this.bytes);
  }
}

abstract class ForeignFeed implements Feed {
  picture: (name: string) => GlTexture | null = () => null;
  protected ctx!: UpdateContext;
  protected phase = 0;
  protected frames = -1;
  protected readonly images: ParamUniforms;
  protected readonly declared: DeclaredUniforms;
  protected readonly wave = new Float32Array(SOUND_WIDTH);
  private readonly upright = new Map<string, Upright>();
  private readonly date = new Float32Array(4);

  constructor(
    env: FeedEnv,
    protected readonly scope: GlScope,
    protected readonly plan: ShaderPlan,
    turn: Program,
  ) {
    this.images = new ParamUniforms(scope, env.params, env.media, env.quality.textureSize);
    for (const p of plan.params) if (p.type === "image") this.upright.set(p.slots[0], new Upright(scope, turn));
    this.declared = new DeclaredUniforms(
      env,
      plan.params,
      (slot) => this.images.table(slot),
      (slot) => this.upright.get(slot)?.texture ?? null,
      scope.context.shared.empty,
    );
  }

  update(ctx: UpdateContext, phase: number): void {
    this.ctx = ctx;
    this.phase = phase;
    this.frames += 1;
    this.images.update(ctx.media);
    this.listen(ctx.frame, ctx.dt);
  }
  protected abstract listen(frame: AnalysisFrame, dt: number): void;

  prepare(target: RenderTarget): void {
    for (const [slot, copy] of this.upright) copy.refresh(this.images.picture(slot), this.fits ? target.width / target.height : 0);
  }
  /** Whether images lie over the whole picture and are cut to its shape. */
  protected readonly fits: boolean = false;

  abstract apply(program: Program, pass: PlanPass, target: RenderTarget): void;

  /** Year, month, day, seconds of the day: clocks are a popular kind of shader. `first`: what January is. */
  protected clock(first: 0 | 1): Float32Array {
    const now = new Date();
    const { date } = this;
    date[0] = now.getFullYear();
    date[1] = now.getMonth() + first;
    date[2] = now.getDate();
    date[3] = now.getHours() * 3600 + now.getMinutes() * 60 + now.getSeconds() + now.getMilliseconds() / 1000;
    return date;
  }
}

const CHANNELS = ["iChannel0", "iChannel1", "iChannel2", "iChannel3"];

export class ToyFeed extends ForeignFeed {
  private readonly sound: SoundPicture | null;
  private readonly noise: GlTexture | null;
  private readonly cover: Upright | null;
  private readonly image: Upright | null;
  private readonly levels = new ToyLevels();
  private readonly sizes = new Float32Array(12);
  private readonly times = new Float32Array(4);
  private readonly mouse = new Float32Array(4);
  private pressed = false;
  private rate = 60;

  constructor(env: FeedEnv, scope: GlScope, plan: ShaderPlan, turn: Program) {
    super(env, scope, plan, turn);
    const has = (c: Channel) => plan.channels.includes(c);
    this.sound = has("audio") ? new SoundPicture(scope) : null;
    this.noise = has("noise") ? scope.texture({ width: 256, height: 256, wrap: "repeat", mipmaps: true }, toyNoise()) : null;
    this.cover = has("cover") ? new Upright(scope, turn) : null;
    this.image = has("image") ? new Upright(scope, turn) : null;
  }

  protected listen(frame: AnalysisFrame, dt: number): void {
    if (dt > 0) this.rate += (1 / dt - this.rate) * 0.05;
    if (!this.sound) return;
    this.levels.update(frame, frame.spectrum, dt);
    toyWave(frame, frame.waveform, this.wave);
    this.sound.set(0, this.levels.values);
    this.sound.set(1, this.wave);
    this.sound.upload();
  }

  override prepare(target: RenderTarget): void {
    super.prepare(target);
    const { shared } = this.scope.context;
    this.cover?.refresh(shared.hasArtwork ? shared.artwork : null, 0);
    this.image?.refresh(this.images.picture("image"), 0);
    this.point(target);
  }

  /** xy follows while pressed; zw is where it was pressed: z negative once let go, w positive in the first frame only. */
  private point(target: RenderTarget): void {
    const { pointer } = this.ctx;
    const { mouse } = this;
    const pressed = pointer.active && pointer.pressed;
    if (pressed) {
      mouse[0] = (pointer.x * 0.5 + 0.5) * target.width;
      mouse[1] = (pointer.y * 0.5 + 0.5) * target.height;
      if (!this.pressed) {
        mouse[2] = mouse[0];
        mouse[3] = mouse[1];
      } else mouse[3] = -Math.abs(mouse[3]);
    } else {
      mouse[2] = -Math.abs(mouse[2]);
      mouse[3] = -Math.abs(mouse[3]);
    }
    this.pressed = pressed;
  }

  private channel(what: Channel): GlTexture | null {
    switch (what) {
      case "audio":
        return this.sound!.texture;
      case "cover":
        return this.cover!.texture;
      case "noise":
        return this.noise;
      case "image":
        return this.image!.texture;
      case "last":
        return this.picture("main");
      case "none":
        return null;
      default:
        return this.picture(what.slice(5));
    }
  }

  apply(program: Program, _pass: PlanPass, target: RenderTarget): void {
    const { empty } = this.scope.context.shared;
    this.declared.apply(program, false);
    for (let i = 0; i < 4; i += 1) {
      const texture = this.channel(this.plan.channels[i]);
      program.t(CHANNELS[i], texture ?? empty);
      this.sizes[i * 3] = texture?.width ?? 0;
      this.sizes[i * 3 + 1] = texture?.height ?? 0;
      this.sizes[i * 3 + 2] = 1;
      this.times[i] = this.phase;
    }
    program.f("iResolution", target.width, target.height, 1).f("iTime", this.phase).f("iTimeDelta", this.ctx.dt).f("iFrameRate", this.rate);
    program.f("iSampleRate", 44_100).i("iFrame", this.frames).v("iMouse", this.mouse, 4).v("iChannelResolution", this.sizes, 3).v("iChannelTime", this.times, 1);
    if (program.has("iDate")) program.v("iDate", this.clock(0), 4);
  }
}

export class IsfFeed extends ForeignFeed {
  private readonly pictures: { name: string; what: string; picture: SoundPicture }[];
  private readonly left = new ToyLevels();
  private readonly right = new ToyLevels();
  constructor(env: FeedEnv, scope: GlScope, plan: IsfPlan, turn: Program) {
    super(env, scope, plan, turn);
    this.pictures = Object.entries(plan.sound).map(([name, what]) => ({ name, what, picture: new SoundPicture(scope) }));
  }

  /** Its pictures are as big as the output by definition. */
  protected override readonly fits = true;

  protected listen(frame: AnalysisFrame, dt: number): void {
    if (!this.pictures.length) return;
    this.left.update(frame, frame.spectrumL, dt);
    if (frame.hasStereo) this.right.update(frame, frame.spectrumR, dt);
    for (let i = 0; i < this.pictures.length; i += 1) {
      const { what, picture } = this.pictures[i];
      if (what === "audioFFT") {
        picture.set(0, this.left.values);
        picture.set(1, frame.hasStereo ? this.right.values : this.left.values);
      } else {
        toyWave(frame, frame.waveformL, this.wave);
        picture.set(0, this.wave);
        toyWave(frame, frame.waveformR, this.wave);
        picture.set(1, this.wave);
      }
      picture.upload();
    }
  }

  apply(program: Program, _pass: PlanPass, target: RenderTarget): void {
    this.declared.apply(program, this.ctx.beat);
    for (let i = 0; i < this.pictures.length; i += 1) program.t(this.pictures[i].name, this.pictures[i].picture.texture);
    program.f("RENDERSIZE", target.width, target.height).f("TIME", this.phase).f("TIMEDELTA", this.ctx.dt).i("FRAMEINDEX", this.frames);
    if (program.has("DATE")) program.v("DATE", this.clock(1), 4);
  }
}

export async function foreignFeed(env: FeedEnv, scope: GlScope, plan: ShaderPlan): Promise<Feed> {
  const turn = await scope.program(TURN);
  return plan.dialect === "isf" ? new IsfFeed(env, scope, plan as IsfPlan, turn) : new ToyFeed(env, scope, plan, turn);
}
