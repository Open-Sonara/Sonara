/**
 * The song's video as a part of the picture. The page's own <video> plays it; this only copies the frame it shows:
 * nothing here ever starts, stops, seeks or mutes it, so there is one sound, the page's.
 */
import type { Program } from "../../render/gl/program";
import type { GlTexture, RenderTarget } from "../../render/gl/targets";
import type { LayerEnv, LayerInstance, LayerModule, Size, UpdateContext } from "../../render/types";
import { toCss } from "../../scene/color";
import { Covers, CoverTurn, softCover } from "../shared/cover";
import { ease, Seen } from "../shared/ink";
import { newRegion, regionOf, unitOf } from "../shared/place";
import { cropFor, wholeIn, type Box } from "./frame";
import type { PARAMS } from "./spec";

type P = typeof PARAMS;

/** The light around it: a tiny copy that follows slowly. */
const AROUND_W = 32;
const AROUND_H = 18;
const AROUND_EVERY_S = 0.1;

const HEAD = `
uniform sampler2D uPicture, uAround;
uniform vec4 uBox, uCrop;
uniform vec2 uAroundSize;
uniform float uRadius, uFeather, uLight, uBright, uContrast, uSaturation, uTint, uThere;
vec3 cubic(sampler2D s, vec2 uv, vec2 size) {
  vec2 at = uv * size - 0.5, i = floor(at), f = at - i;
  vec2 f2 = f * f, f3 = f2 * f;
  vec2 w0 = (1.0 - 3.0 * f + 3.0 * f2 - f3) / 6.0, w1 = (4.0 - 6.0 * f2 + 3.0 * f3) / 6.0, w3 = f3 / 6.0, w2 = 1.0 - w0 - w1 - w3;
  vec2 g0 = w0 + w1, g1 = w2 + w3;
  vec2 a = (i - 0.5 + w1 / g0) / size, b = (i + 1.5 + w3 / g1) / size;
  return (texture(s, a).rgb * g0.x + texture(s, vec2(b.x, a.y)).rgb * g1.x) * g0.y + (texture(s, vec2(a.x, b.y)).rgb * g0.x + texture(s, b).rgb * g1.x) * g1.y;
}
vec3 graded(vec3 c) {
  c = (c - 0.5) * uContrast + 0.5;
  float grey = luma(c);
  c = mix(vec3(grey), c, uSaturation);
  c = mix(c, ramp(clamp(grey, 0.0, 1.0)) * (0.25 + grey), uTint);
  return clamp(c * uBright, 0.0, 1.0);
}
`;
const BODY = `
vec4 draw(vec2 uv) {
  vec2 p = vec2(uv.x, 1.0 - uv.y) * uResolution;
  vec2 q = p - uBox.xy - uBox.zw * 0.5;
  vec2 e = abs(q) - uBox.zw * 0.5 + uRadius;
  float d = length(max(e, 0.0)) + min(max(e.x, e.y), 0.0) - uRadius;
  float inside = uFeather > 0.5 ? 1.0 - smoothstep(-uFeather, 0.0, d) : clamp(0.5 - d, 0.0, 1.0);
  vec4 c = vec4(0.0);
  if (inside < 1.0 && uLight > 0.0) {
    float reach = 0.55 * min(uBox.z, uBox.w);
    float t = clamp(d / reach, 0.0, 1.0);
    vec2 near = clamp(q / uBox.zw, -0.5, 0.5) * mix(0.9, 0.55, t) + 0.5;
    vec3 light = graded(cubic(uAround, near, uAroundSize));
    float g = pow(1.0 - t, 2.4) * uLight + grain() * 0.01 * step(0.001, uLight * (1.0 - t));
    // Less than the video itself, and nothing where it's dark.
    c = vec4(light * g * 0.8, g * 0.35);
  }
  if (inside > 0.0) {
    vec2 at = (q / uBox.zw + 0.5) * uCrop.zw + uCrop.xy;
    c = over(premul(graded(texture(uPicture, at).rgb), inside), c);
  }
  return c * uThere;
}`;

class Video implements LayerInstance {
  dirty = true;
  drawGl?: LayerInstance["drawGl"];
  draw2d?: LayerInstance["draw2d"];
  private element: HTMLVideoElement | null = null;
  /** This one can't be copied. */
  private refused: HTMLVideoElement | null = null;
  private shown = -1;
  private fresh = false;
  private texture: GlTexture | null = null;
  private aroundTexture: GlTexture | null = null;
  /** For weak devices: large frames are made smaller on a canvas first. */
  private readonly smaller: HTMLCanvasElement | null;
  private readonly around: HTMLCanvasElement;
  private readonly aroundCtx: CanvasRenderingContext2D | null;
  private aroundAge = Infinity;
  private aroundEmpty = true;
  private there = 1;
  private first = true;
  private readonly cover = new CoverTurn();
  private readonly covers: Covers | null;
  private readonly region = newRegion();
  private readonly box: Box = { x: 0, y: 0, width: 1, height: 1 };
  private readonly crop: Box = { x: 0, y: 0, width: 1, height: 1 };
  private readonly seen = new Seen(3);

  constructor(
    private readonly env: LayerEnv<P>,
    private readonly program: Program | null,
  ) {
    this.around = Object.assign(document.createElement("canvas"), { width: AROUND_W, height: AROUND_H });
    this.aroundCtx = this.around.getContext("2d");
    this.smaller = env.gl && env.quality.textureSize <= 512 ? document.createElement("canvas") : null;
    this.covers = env.gl ? new Covers(env.gl.context, env.quality.textureSize) : null;
    if (program) this.drawGl = (target) => this.withGl(target);
    else this.draw2d = (ctx, size) => this.flat(ctx, size);
  }

  private get playing(): HTMLVideoElement | null {
    const { element } = this;
    return element && element.readyState >= 2 && element.videoWidth > 0 ? element : null;
  }

  update(ctx: UpdateContext): void {
    const { params } = this.env;
    const video = ctx.media.video === this.refused ? null : ctx.media.video;
    if (video !== this.element) {
      this.element = video;
      this.shown = -1;
      this.aroundEmpty = true;
      this.aroundAge = Infinity;
      this.there = this.first ? 1 : 0;
    }
    const turned = this.cover.update(ctx, 0.9, params.str("without") === "cover");
    if (this.there < 1) this.there = Math.min(1, this.there + ctx.wall / 0.6);
    this.first = false;

    const { playing } = this;
    this.aroundAge += ctx.wall;
    this.fresh = playing !== null && playing.currentTime !== this.shown;
    if (playing && this.fresh) {
      this.shown = playing.currentTime;
      if (this.aroundAge >= AROUND_EVERY_S) this.follow(playing);
    }
    regionOf(params.str("place"), ctx.size, ctx.media.insets, unitOf(ctx.size) * 0.05, this.region);
    this.dirty = this.seen.see(this.there).see(params.revision).see(ctx.palette.version).changed() || turned || this.fresh || ctx.dt > 0;
  }

  /** The tiny copy takes a part of the new frame each time: cuts in the video don't flash in the whole room. */
  private follow(video: HTMLVideoElement): void {
    const { aroundCtx } = this;
    if (!aroundCtx) return;
    this.aroundAge = 0;
    aroundCtx.imageSmoothingQuality = "high";
    aroundCtx.globalAlpha = this.aroundEmpty ? 1 : 0.22;
    try {
      aroundCtx.drawImage(video, 0, 0, AROUND_W, AROUND_H);
      this.aroundEmpty = false;
    } catch {
      this.refuse(video);
    }
  }

  private refuse(video: HTMLVideoElement): void {
    this.refused = video;
    this.element = null;
    this.env.report("This video comes from another address and can’t be drawn here. It’s shown beside the picture.");
  }

  private place(size: Pick<Size, "width" | "height">, shape: number): void {
    const { params } = this.env;
    const { box } = this;
    if (params.str("fit") === "fill") {
      box.x = box.y = 0;
      box.width = size.width;
      box.height = size.height;
    } else wholeIn(this.region, shape, params.num("size"), box);
    cropFor(shape, box.width / box.height, params.num("zoom"), this.crop);
  }

  private withGl(target: RenderTarget): void {
    const { env, program, covers, playing } = this;
    const { gl } = env;
    if (!gl || !program || !covers) return;
    const { params } = env;
    let picture: GlTexture | null = null;
    let around: GlTexture | null = null;
    let shape = 1;
    if (playing) {
      if (this.fresh || !this.texture) this.upload(playing);
      if (!this.element) return;
      picture = this.texture;
      if (this.aroundAge === 0 || !this.aroundTexture) this.aroundTexture = gl.image(this.around, { into: this.aroundTexture });
      around = this.aroundTexture;
      shape = playing.videoWidth / playing.videoHeight;
      covers.keep(null);
    } else if (params.str("without") === "cover" && !this.element && this.cover.now) {
      const { now } = this.cover;
      const soft = softCover(now, 0.6);
      covers.keep(now, soft?.canvas ?? null);
      picture = covers.texture(now);
      around = soft && covers.texture(soft.canvas);
    }
    if (!picture) return;
    this.place(target, shape);
    const { box, crop } = this;
    const fill = params.str("fit") === "fill";
    const least = Math.min(box.width, box.height);
    const p = program.use().t("uPicture", picture).t("uAround", around ?? picture);
    p.f("uBox", box.x, box.y, box.width, box.height).f("uCrop", crop.x, crop.y, crop.width, crop.height).f("uAroundSize", around?.width ?? 1, around?.height ?? 1);
    p.f("uRadius", fill ? 0 : (params.num("rounding") * least) / 2).f("uFeather", params.num("feather") * least * 0.35).f("uLight", fill ? 0 : params.num("around"));
    p.f("uBright", params.num("brightness")).f("uContrast", params.num("contrast")).f("uSaturation", params.num("saturation")).f("uTint", params.num("tint"));
    p.f("uThere", ease(this.there) * (playing || !this.cover.before ? 1 : ease(this.cover.way)));
    gl.draw(program, target);
  }

  private upload(video: HTMLVideoElement): void {
    const { gl } = this.env;
    if (!gl) return;
    let source: HTMLVideoElement | HTMLCanvasElement = video;
    try {
      const { smaller } = this;
      if (smaller && video.videoWidth > 640) {
        const height = Math.round((640 * video.videoHeight) / video.videoWidth);
        if (smaller.width !== 640 || smaller.height !== height) {
          smaller.width = 640;
          smaller.height = height;
        }
        smaller.getContext("2d")?.drawImage(video, 0, 0, 640, height);
        source = smaller;
      }
      this.texture = gl.image(source, { into: this.texture });
      this.fresh = false;
    } catch {
      this.refuse(video);
    }
  }

  private flat(ctx: CanvasRenderingContext2D, size: Size): void {
    const { params, palette } = this.env;
    const { playing, box, crop } = this;
    const cover = !playing && !this.element && params.str("without") === "cover" ? this.cover.now : null;
    const source = playing ?? cover;
    if (!source) return;
    const width = playing ? playing.videoWidth : ("naturalWidth" in source ? source.naturalWidth : source.width) || 1;
    const height = playing ? playing.videoHeight : ("naturalHeight" in source ? source.naturalHeight : source.height) || 1;
    this.place(size, playing ? width / height : 1);
    // Covers are shown as squares.
    if (cover) cropFor(width / height, box.width / box.height, params.num("zoom"), crop);
    const fill = params.str("fit") === "fill";
    const least = Math.min(box.width, box.height);
    ctx.globalAlpha = ease(this.there);
    ctx.save();
    ctx.beginPath();
    ctx.roundRect(box.x, box.y, box.width, box.height, fill ? 0 : (params.num("rounding") * least) / 2);
    ctx.clip();
    ctx.filter = `contrast(${params.num("contrast")}) saturate(${params.num("saturation")}) brightness(${params.num("brightness")})`;
    try {
      ctx.drawImage(source, crop.x * width, crop.y * height, crop.width * width, crop.height * height, box.x, box.y, box.width, box.height);
    } catch {
      if (playing) this.refuse(playing);
    }
    ctx.filter = "none";
    const tint = params.num("tint");
    if (tint > 0) {
      ctx.globalCompositeOperation = "color";
      palette.ring(0, TINT);
      ctx.fillStyle = toCss(TINT, tint);
      ctx.fillRect(box.x, box.y, box.width, box.height);
    }
    ctx.restore();
    const feather = params.num("feather") * least * 0.35;
    if (feather > 1) this.soften(ctx, feather);
    // The light comes last and lies under it: this canvas holds nothing but this layer.
    const soft = playing ? this.around : cover && softCover(cover, 0.6)?.canvas;
    const light = fill ? 0 : params.num("around");
    if (soft && light > 0) {
      ctx.save();
      ctx.globalCompositeOperation = "destination-over";
      ctx.filter = `blur(${Math.round(least * 0.12)}px)`;
      ctx.globalAlpha *= light * 0.7;
      ctx.drawImage(soft, box.x - least * 0.1, box.y - least * 0.1, box.width + least * 0.2, box.height + least * 0.2);
      ctx.restore();
    }
    ctx.globalAlpha = 1;
  }

  /** Takes the edges away again, more and more towards the outside. */
  private soften(ctx: CanvasRenderingContext2D, feather: number): void {
    const { x, y, width, height } = this.box;
    ctx.save();
    ctx.globalCompositeOperation = "destination-out";
    ctx.globalAlpha = 1;
    const side = (x0: number, y0: number, x1: number, y1: number, left: number, top: number, w: number, h: number) => {
      const fade = ctx.createLinearGradient(x0, y0, x1, y1);
      fade.addColorStop(0, "rgba(0,0,0,1)");
      fade.addColorStop(0.5, "rgba(0,0,0,0.5)");
      fade.addColorStop(1, "rgba(0,0,0,0)");
      ctx.fillStyle = fade;
      ctx.fillRect(left, top, w, h);
    };
    side(x, 0, x + feather, 0, x - 1, y - 1, feather + 1, height + 2);
    side(x + width, 0, x + width - feather, 0, x + width - feather, y - 1, feather + 1, height + 2);
    side(0, y, 0, y + feather, x - 1, y - 1, width + 2, feather + 1);
    side(0, y + height, 0, y + height - feather, x - 1, y + height - feather, width + 2, feather + 1);
    ctx.restore();
  }

  dispose(): void {
    this.covers?.dispose();
    this.around.width = this.around.height = 0;
    if (this.smaller) this.smaller.width = this.smaller.height = 0;
    this.element = null;
  }
}

const TINT = new Float32Array(4);

export const create: LayerModule["create"] = async (anyEnv) => {
  const env = anyEnv as unknown as LayerEnv<P>;
  return new Video(env, env.gl ? await env.gl.program(BODY, { before: HEAD, label: "video" }) : null);
};
