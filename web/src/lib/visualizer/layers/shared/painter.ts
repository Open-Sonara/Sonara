/**
 * Draws texts, panels, dots and pictures at places in pixels, in both backends: with WebGL as small quads (moving,
 * filling and blurring cost nothing on the processor), on a 2D canvas from ready pictures.
 * Coordinates: pixels of the layer's picture from the top left.
 */
import { toCss } from "../../scene/color";
import { vertexSource } from "../../render/gl/glsl";
import type { Program } from "../../render/gl/program";
import type { GlScope } from "../../render/gl/scope";
import type { GlTexture, RenderTarget } from "../../render/gl/targets";
import type { LayerEnv, LayerInstance, Size } from "../../render/types";
import type { Piece } from "./type";
import type { Words } from "./words";

export type Color = ArrayLike<number>;

export interface TextStyle {
  color: Color;
  /** 0–1. */
  alpha: number;
  /** Around the text's center. */
  scale: number;
  /** 0–1: dark, soft, a little below. */
  shadow: number;
  /** Pixels: out of focus (WebGL only). */
  blur: number;
  /** 0–1: light around the letters in their own color (WebGL only). */
  glow: number;
}

export const plain = (color: Color): TextStyle => ({ color, alpha: 1, scale: 1, shadow: 0, blur: 0, glow: 0 });

export interface Painter {
  /** The whole text; x, y is the text's own top left corner (without the room around it). */
  text(words: Words, x: number, y: number, style: TextStyle): void;
  /** One stretch of it, lit from its beginning up to `fill` (0–1) in another color. `lift`: pixels up. */
  piece(words: Words, piece: Piece, x: number, y: number, style: TextStyle, lit: Color, fill: number, lift: number): void;
  panel(x: number, y: number, width: number, height: number, radius: number, color: Color, alpha: number): void;
  /** A picture that fills the box; what is too much on two sides is cut off. */
  picture(picture: Picture, x: number, y: number, width: number, height: number, radius: number, alpha: number): void;
  /** Through a matrix from picture units (y −1…1 up, x by the picture's shape) to clip space; null = flat. WebGL only. */
  view(matrix: Float32Array | null): void;
  readonly flat: boolean;
}

/** Something to draw, with its texture once it was drawn with WebGL. Let go of it with `forget`. */
export class Picture {
  texture: GlTexture | null = null;
  readonly width: number;
  readonly height: number;
  constructor(readonly source: ImageBitmap | HTMLImageElement | HTMLCanvasElement) {
    this.width = Math.max(1, "naturalWidth" in source ? source.naturalWidth : source.width);
    this.height = Math.max(1, "naturalHeight" in source ? source.naturalHeight : source.height);
  }
  /** Closed or lost while it was still wanted: nothing is drawn. */
  broken = false;
  forget(scope: GlScope | null): void {
    scope?.free(this.texture);
    this.texture = null;
  }
}

const VERTEX = `
out vec2 vUv;
out vec2 vAt;
uniform vec4 uRect;
uniform vec4 uSource;
uniform mat4 uView;
uniform float uSpace;
void main() {
  vec2 corner = vec2(float(gl_VertexID & 1), float(gl_VertexID >> 1));
  vAt = corner;
  vUv = mix(uSource.xy, uSource.zw, corner);
  vec2 at = (uRect.xy + uRect.zw * corner) / uResolution * 2.0 - 1.0;
  at.y = -at.y;
  gl_Position = uSpace > 0.5 ? uView * vec4(at.x * uResolution.x / uResolution.y, at.y, 0.0, 1.0) : vec4(at, 0.0, 1.0);
}`;

const TEXT = `
/** Out of focus: 12 places on a spiral, each already averaged by the smaller copies of the texture. */
vec4 soft(vec2 uv, float radius) {
  vec4 sum = vec4(0.0);
  float lod = max(0.0, log2(radius * 0.55));
  for (float i = 0.0; i < 12.0; i += 1.0) {
    float a = i * 2.39996;
    sum += textureLod(uText, uv + vec2(cos(a), sin(a)) * sqrt((i + 0.5) / 12.0) * radius * uTexel, lod);
  }
  return sum / 12.0;
}
vec4 draw(vec2 uv) {
  vec4 t = uBlur > 0.6 ? soft(uv, uBlur) : texture(uText, uv, -0.6);
  // Letters are white and take the color; signs with colors of their own (emoji) keep them.
  float high = max(t.r, max(t.g, t.b)), low = min(t.r, min(t.g, t.b));
  float own = high > 0.0 ? smoothstep(0.08, 0.3, (high - low) / high) : 0.0;
  float along = clamp((vAt.x - uSpan.x) / (uSpan.y - uSpan.x), 0.0, 1.0);
  if (uTurned > 0.5) along = 1.0 - along;
  float lit = uFill >= 1.0 ? 1.0 : uFill <= 0.0 ? 0.0 : 1.0 - smoothstep(0.0, uEdge, along - uFill * (1.0 + uEdge) + uEdge);
  vec4 ink = mix(uColor, uLit, lit);
  vec4 c = vec4(mix(ink.rgb * t.a, t.rgb, own), t.a) * ink.a;
  if (uGlow > 0.0) c.rgb += ink.rgb * soft(uv, uSizePx * 0.3).a * uGlow * mix(0.25, 1.0, lit) * (1.0 - c.a);
  if (uShadow > 0.0) c.a += (1.0 - c.a) * min(1.0, soft(uv - vec2(0.0, uSizePx * 0.04) * uTexel, uSizePx * 0.22).a * 1.5) * uShadow * max(uColor.a, uLit.a);
  return c * uAlpha;
}`;
const TEXT_HEAD = `
in vec2 vAt;
uniform sampler2D uText;
uniform vec2 uTexel, uSpan;
uniform vec4 uColor, uLit;
uniform float uFill, uEdge, uTurned, uAlpha, uShadow, uBlur, uGlow, uSizePx;
`;

const PANEL = `
vec4 draw(vec2 uv) {
  vec2 q = abs((vAt - 0.5) * uBox) - uBox * 0.5 + 1.0 + uRadius;
  float d = length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - uRadius;
  return uColor * clamp(0.5 - d, 0.0, 1.0);
}`;
const PANEL_HEAD = `
in vec2 vAt;
uniform vec2 uBox;
uniform vec4 uColor;
uniform float uRadius;
`;

const IMAGE = `
vec4 draw(vec2 uv) {
  vec2 q = abs((vAt - 0.5) * uBox) - uBox * 0.5 + uRadius;
  float d = length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - uRadius;
  return texture(uPicture, uv) * clamp(-d, 0.0, 1.0) * uAlpha;
}`;
const IMAGE_HEAD = `
in vec2 vAt;
uniform sampler2D uPicture;
uniform vec2 uBox;
uniform float uRadius, uAlpha;
`;

export class GlPainter implements Painter {
  flat = true;
  private width = 1;
  private height = 1;
  private scratch: HTMLCanvasElement | null = null;
  private readonly matrix = new Float32Array(16);

  private constructor(
    private readonly scope: GlScope,
    private readonly letters: Program,
    private readonly box: Program,
    private readonly image: Program,
    private readonly maxImage: number,
  ) {}

  static async create(scope: GlScope, maxImage: number): Promise<GlPainter> {
    const vertex = vertexSource(VERTEX).source;
    const [letters, box, image] = await Promise.all([
      scope.program(TEXT, { vertex, before: TEXT_HEAD, label: "text" }),
      scope.program(PANEL, { vertex, before: PANEL_HEAD, label: "panel" }),
      scope.program(IMAGE, { vertex, before: IMAGE_HEAD, label: "picture" }),
    ]);
    return new GlPainter(scope, letters, box, image, maxImage);
  }

  /** Before a frame's drawing. The target is bound and empty. */
  begin(target: RenderTarget): void {
    const { gl } = this.scope;
    this.width = target.width;
    this.height = target.height;
    this.flat = true;
    this.scope.bind(target);
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
  }

  view(matrix: Float32Array | null): void {
    this.flat = matrix === null;
    if (matrix) this.matrix.set(matrix);
  }

  /** Makes the texture; costs a few milliseconds, once per text. */
  private textureOf(words: Words): GlTexture {
    if (words.texture) return words.texture;
    const { scope } = this;
    this.scratch ??= document.createElement("canvas");
    this.scratch.width = words.pictureWidth;
    this.scratch.height = words.pictureHeight;
    const ctx = this.scratch.getContext("2d");
    if (ctx) words.draw(ctx, "#fff");
    words.texture = scope.image(this.scratch, { mipmaps: true });
    return words.texture;
  }

  private quad(p: Program, x: number, y: number, width: number, height: number): void {
    const { gl } = this.scope;
    p.f("uResolution", this.width, this.height).f("uRect", x, y, width, height).f("uSpace", this.flat ? 0 : 1);
    if (!this.flat) p.m("uView", this.matrix);
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
  }

  private dress(words: Words, style: TextStyle, lit: Color, fill: number): Program {
    const texture = this.textureOf(words);
    const { color } = style;
    return this.letters
      .use()
      .t("uText", texture)
      .f("uTexel", 1 / texture.width, 1 / texture.height)
      .f("uColor", color[0], color[1], color[2], color[3] ?? 1)
      .f("uLit", lit[0], lit[1], lit[2], lit[3] ?? 1)
      .f("uFill", fill)
      .f("uAlpha", style.alpha)
      .f("uShadow", style.shadow)
      .f("uBlur", style.blur)
      .f("uGlow", style.glow)
      .f("uSizePx", words.look.size);
  }

  text(words: Words, x: number, y: number, style: TextStyle): void {
    if (words.empty || style.alpha <= 0.003) return;
    const p = this.dress(words, style, style.color, 0).f("uSource", 0, 0, 1, 1).f("uSpan", 0, 1).f("uEdge", 0.1).f("uTurned", 0);
    const { pad } = words;
    const { scale } = style;
    const w = words.pictureWidth;
    const h = words.pictureHeight;
    const cx = x + words.width / 2;
    const cy = y + words.height / 2;
    this.quad(p, cx + (x - pad - cx) * scale, cy + (y - pad - cy) * scale, w * scale, h * scale);
  }

  piece(words: Words, piece: Piece, x: number, y: number, style: TextStyle, lit: Color, fill: number, lift: number): void {
    if (style.alpha <= 0.003) return;
    const p = this.dress(words, style, lit, fill);
    const cut = cutOf(words, piece, SOURCE);
    const w = words.pictureWidth;
    const h = words.pictureHeight;
    p.f("uSource", cut.x / w, cut.y / h, (cut.x + cut.width) / w, (cut.y + cut.height) / h)
      .f("uSpan", (cut.letters - cut.x) / cut.width, (cut.letters - cut.x + Math.max(1, piece.width)) / cut.width)
      .f("uEdge", Math.min(1, (words.look.size * 0.5) / Math.max(1, piece.width)))
      .f("uTurned", piece.rtl ? 1 : 0);
    const { pad } = words;
    const { scale } = style;
    const cx = x + words.width / 2;
    const cy = y + words.height / 2;
    this.quad(p, cx + (x - pad + cut.x - cx) * scale, cy + (y - pad + cut.y - cy) * scale - lift, cut.width * scale, cut.height * scale);
  }

  panel(x: number, y: number, width: number, height: number, radius: number, color: Color, alpha: number): void {
    const a = (color[3] ?? 1) * alpha;
    if (a <= 0.003 || width <= 0 || height <= 0) return;
    // A pixel more on every side for a soft edge.
    const p = this.box.use().f("uBox", width + 2, height + 2).f("uRadius", Math.min(radius, width / 2, height / 2)).f("uColor", color[0] * a, color[1] * a, color[2] * a, a);
    this.quad(p, x - 1, y - 1, width + 2, height + 2);
  }

  picture(picture: Picture, x: number, y: number, width: number, height: number, radius: number, alpha: number): void {
    if (alpha <= 0.003 || picture.broken || width < 1 || height < 1) return;
    if (!picture.texture) {
      try {
        picture.texture = this.scope.image(picture.source, { maxSize: this.maxImage, mipmaps: true });
      } catch {
        picture.broken = true;
        return;
      }
    }
    const k = Math.max(width / picture.width, height / picture.height);
    const u = width / k / picture.width / 2;
    const v = height / k / picture.height / 2;
    const p = this.image.use().t("uPicture", picture.texture).f("uSource", 0.5 - u, 0.5 - v, 0.5 + u, 0.5 + v).f("uBox", width, height).f("uRadius", Math.min(radius, width / 2, height / 2)).f("uAlpha", alpha);
    this.quad(p, x, y, width, height);
  }
}

interface Cut {
  x: number;
  y: number;
  width: number;
  height: number;
  /** Where its letters begin. */
  letters: number;
}
const SOURCE: Cut = { x: 0, y: 0, width: 0, height: 0, letters: 0 };

/**
 * The part of a text's picture that belongs to a stretch. The stretches of a row lie side by side; the first and last
 * ones and the first and last rows take the room around the text with them.
 */
export function cutOf(words: Words, piece: Piece, out: Cut): Cut {
  const { setting, pad, rowHeight, pictureWidth, pictureHeight } = words;
  const row = setting.rows[piece.row];
  const start = pad + words.rowX(piece.row);
  const left = piece.x <= 0.5 ? 0 : start + piece.x;
  const right = piece.x + piece.width >= row.width - 0.5 ? pictureWidth : start + piece.x + piece.width + gapAfter(words, piece);
  const top = piece.row === 0 ? 0 : pad + piece.row * rowHeight;
  const bottom = piece.row === setting.rows.length - 1 ? pictureHeight : pad + (piece.row + 1) * rowHeight;
  out.x = left;
  out.y = top;
  out.width = Math.max(0, right - left);
  out.height = bottom - top;
  out.letters = start + piece.x;
  return out;
}

/** The space to the right of a stretch, when it ends with a word: overhanging letters (f, italics) reach into it. */
function gapAfter(words: Words, piece: Piece): number {
  const { tokens, rows } = words.setting;
  const end = piece.x + piece.width;
  const { first, last } = rows[piece.row];
  let next = Infinity;
  for (let i = first; i <= last; i += 1) if (tokens[i].x >= end - 0.5 && tokens[i].x < next) next = tokens[i].x;
  return next === Infinity ? 0 : Math.max(0, next - end);
}

const byte = (x: number) => Math.round(Math.max(0, Math.min(1, x)) * 255);
const pack = (c: Color) => byte(c[0]) * 16777216 + byte(c[1]) * 65536 + byte(c[2]) * 256 + byte(c[3] ?? 1);

/** The same on a 2D canvas: from colored copies of the text. */
export class FlatPainter implements Painter {
  readonly flat = true;
  private ctx!: CanvasRenderingContext2D;

  begin(ctx: CanvasRenderingContext2D): void {
    this.ctx = ctx;
  }
  view(): void {
    // Nothing leaves the plane here.
  }

  /** The text in a color; the last three are kept (gliding colors would leave one per frame). */
  private copyOf(words: Words, color: Color, shadow: number): HTMLCanvasElement {
    const { copies } = words;
    const deep = Math.round(shadow * 8) / 8;
    const packed = pack(color);
    for (let i = 0; i < copies.length; i += 1) if (copies[i].color === packed && copies[i].shadow === deep) return copies[i].canvas;
    const copy = copies.length < 3 ? { color: packed, shadow: deep, canvas: document.createElement("canvas") } : copies.shift()!;
    copy.color = packed;
    copy.shadow = deep;
    const { canvas } = copy;
    canvas.width = words.pictureWidth;
    canvas.height = words.pictureHeight;
    const ctx = canvas.getContext("2d");
    if (ctx) {
      if (deep > 0) {
        ctx.shadowColor = `rgba(0,0,0,${0.85 * deep})`;
        ctx.shadowBlur = words.look.size * 0.28;
        ctx.shadowOffsetY = words.look.size * 0.04;
      } else ctx.shadowColor = "transparent";
      words.draw(ctx, toCss(color));
    }
    copies.push(copy);
    return canvas;
  }

  text(words: Words, x: number, y: number, style: TextStyle): void {
    if (words.empty || style.alpha <= 0.003) return;
    const { ctx } = this;
    const { pad } = words;
    const { scale } = style;
    const cx = x + words.width / 2;
    const cy = y + words.height / 2;
    const picture = this.copyOf(words, style.color, style.shadow);
    ctx.globalAlpha = Math.min(1, style.alpha);
    ctx.drawImage(picture, cx + (x - pad - cx) * scale, cy + (y - pad - cy) * scale, picture.width * scale, picture.height * scale);
    ctx.globalAlpha = 1;
  }

  piece(words: Words, piece: Piece, x: number, y: number, style: TextStyle, lit: Color, fill: number, lift: number): void {
    if (style.alpha <= 0.003) return;
    const cut = cutOf(words, piece, SOURCE);
    const alpha = Math.min(1, style.alpha);
    if (fill < 1) this.part(words, style.color, cut, 0, cut.width, x, y, style, alpha, lift);
    if (fill > 0) {
      // From the edge of the cut to where the letters are lit.
      const before = cut.letters - cut.x;
      const w = fill >= 1 ? cut.width : (piece.rtl ? cut.width - before - piece.width : before) + piece.width * fill;
      this.part(words, lit, cut, piece.rtl ? cut.width - w : 0, w, x, y, style, alpha, lift);
    }
  }

  private part(words: Words, color: Color, cut: Cut, from: number, width: number, x: number, y: number, style: TextStyle, alpha: number, lift: number): void {
    const { ctx } = this;
    if (width < 0.5 || cut.height < 0.5) return;
    const { pad } = words;
    const { scale } = style;
    const cx = x + words.width / 2;
    const cy = y + words.height / 2;
    const picture = this.copyOf(words, color, style.shadow);
    const sx = Math.min(picture.width - 0.5, cut.x + from);
    ctx.globalAlpha = alpha;
    ctx.drawImage(picture, sx, cut.y, Math.min(width, picture.width - sx), cut.height, cx + (x - pad + cut.x + from - cx) * scale, cy + (y - pad + cut.y - cy) * scale - lift, width * scale, cut.height * scale);
    ctx.globalAlpha = 1;
  }

  panel(x: number, y: number, width: number, height: number, radius: number, color: Color, alpha: number): void {
    if (alpha <= 0.003 || width <= 0 || height <= 0) return;
    const { ctx } = this;
    ctx.globalAlpha = Math.min(1, alpha);
    ctx.fillStyle = toCss(color);
    ctx.beginPath();
    ctx.roundRect(x, y, width, height, Math.min(radius, width / 2, height / 2));
    ctx.fill();
    ctx.globalAlpha = 1;
  }

  picture(picture: Picture, x: number, y: number, width: number, height: number, radius: number, alpha: number): void {
    if (alpha <= 0.003 || picture.broken || width < 1 || height < 1) return;
    const { ctx } = this;
    const k = Math.max(width / picture.width, height / picture.height);
    ctx.save();
    ctx.beginPath();
    ctx.roundRect(x, y, width, height, Math.min(radius, width / 2, height / 2));
    ctx.clip();
    ctx.globalAlpha = Math.min(1, alpha);
    ctx.imageSmoothingQuality = "high";
    try {
      ctx.drawImage(picture.source, x + (width - picture.width * k) / 2, y + (height - picture.height * k) / 2, picture.width * k, picture.height * k);
    } catch {
      picture.broken = true;
    }
    ctx.restore();
  }
}

/** What a layer made of texts and panels has to do itself. */
export interface Painted extends Pick<LayerInstance, "update" | "resize" | "outdated" | "dispose"> {
  /** False when nothing changed since the last `paint` (Canvas 2D then keeps its picture). */
  dirty: boolean;
  paint(painter: Painter, size: Size): void;
}

/** A layer from something that paints: with WebGL into its target, else on its canvas. */
export async function paintedLayer(env: Pick<LayerEnv, "gl" | "quality">, painted: Painted): Promise<LayerInstance> {
  const layer: LayerInstance = {
    dirty: true,
    update(ctx) {
      painted.update(ctx);
      layer.dirty = painted.dirty;
    },
    resize: (size) => painted.resize?.(size),
    outdated: () => painted.outdated?.() ?? false,
    dispose: () => painted.dispose(),
  };
  if (env.gl) {
    const { gl } = env;
    const painter = await GlPainter.create(gl, env.quality.textureSize);
    const size: Size = { width: 1, height: 1, aspect: 1, ratio: 1 };
    let ratio = 1;
    const { update } = layer;
    layer.update = (ctx) => {
      ratio = ctx.size.ratio;
      update(ctx);
    };
    layer.drawGl = (target) => {
      painter.begin(target);
      size.width = target.width;
      size.height = target.height;
      size.aspect = target.width / target.height;
      size.ratio = ratio;
      painted.paint(painter, size);
      gl.gl.disable(gl.gl.BLEND);
    };
  } else {
    const painter = new FlatPainter();
    layer.draw2d = (ctx, size) => {
      painter.begin(ctx);
      painted.paint(painter, size);
    };
  }
  return layer;
}
