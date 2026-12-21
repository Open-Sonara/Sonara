import type { Program } from "../../render/gl/program";
import type { GlScope } from "../../render/gl/scope";
import type { GlTexture, RenderTarget } from "../../render/gl/targets";
import type { LayerEnv, LayerInstance, LayerModule, Size, UpdateContext } from "../../render/types";
import { COLUMNS, History, hzText, marks, type HistorySettings } from "./history";
import { Painter2d, tunnelEnd, type Shade } from "./painter-2d";
import type { PARAMS } from "./spec";

type P = typeof PARAMS;
const LAYOUTS = ["left", "down", "ring", "tunnel"] as const;

const FRAGMENT = `
uniform sampler2D uHistory, uColors, uText;
uniform vec4 uRing;    // newest column with its part, columns shown, columns there are, layout
uniform vec4 uGrade;   // contrast, brightness, see-through, hole
uniform float uWritten; // text there is
uniform float uFar;     // where the oldest moment of the tunnel is

vec4 draw(vec2 uv) {
  // In halves of the shorter side: round layouts fit portrait pictures too.
  vec2 p = centered(uv) / min(1.0, uResolution.x / uResolution.y);
  float ago, high, seen = 1.0;
  if (uRing.w < 0.5) { ago = 1.0 - uv.x; high = uv.y; }
  else if (uRing.w < 1.5) { ago = 1.0 - uv.y; high = uv.x; }
  else {
    float r = length(p);
    float px = 2.0 / min(uResolution.x, uResolution.y);
    float hole = uGrade.w * 0.96;
    float turn = atan(p.x, p.y) / TAU;
    if (uRing.w < 2.5) {
      // The newest moment is at the top; what was goes on to the left.
      ago = fract(-turn);
      high = (r - hole) / (0.96 - hole);
      seen = smoothstep(0.0, px / (0.96 - hole), high) * (1.0 - smoothstep(1.0 - px * 1.5, 1.0, high));
    } else {
      // Low notes at the bottom, both sides alike. Every circle grows evenly, like something that comes closer.
      hole = uGrade.w;
      ago = clamp(log(max(r, 1e-4) / hole) / log(uFar / hole), 0.0, 1.0);
      high = 1.0 - abs(turn) * 2.0;
      seen = smoothstep(hole, hole + px * 2.0, r);
    }
  }
  high = clamp(high, 0.0, 1.0);
  float columns = uRing.y;
  float at = uRing.x - 1.0 - ago * (columns - 1.0);
  float value = texture(uHistory, vec2(high, (at + 0.5) / uRing.z)).r;
  // A record's groove ends where it began: a soft gap.
  if (uRing.w > 1.5 && uRing.w < 2.5) seen *= smoothstep(1.0, 0.94, ago);
  else if (uRing.w > 2.5) seen *= 1.0 - smoothstep(0.6, 1.0, ago);
  float light = pow(value, uGrade.x);
  vec4 c = texture(uColors, vec2(clamp(light * min(1.0, uGrade.y), 0.0, 1.0) * 0.996 + 0.002, 0.5));
  c.rgb = min(c.rgb * max(1.0, uGrade.y), 1.0);
  float a = c.a * seen * (uGrade.z > 0.5 ? smoothstep(0.0, 0.28, light) : 1.0);
  vec4 text = uWritten > 0.5 ? texture(uText, vec2(uv.x, 1.0 - uv.y)) : vec4(0.0);
  return over(text, vec4(c.rgb * a, a));
}`;

class Spectrogram implements LayerInstance {
  dirty = true;
  private readonly history = new History();
  private readonly settings: HistorySettings = { seconds: 10, rows: 256, range: { from: 40, to: 14_000 }, scale: "log", tilt: 3, sensitivity: 0, floor: 0.3 };

  // On the graphics card
  private texture: GlTexture | null = null;
  private colors: GlTexture | null = null;
  private colorsVersion = -1;
  private written: GlTexture | null = null;

  private painter: Painter2d | null = null;
  private readonly shade: Shade = { table: new Uint8Array(1024), css: (t) => this.env.params.gradient("colors").css(t), contrast: 1, brightness: 1, clear: true };

  private text: HTMLCanvasElement | null = null;
  private textKey = "";

  private readonly write = (column: number, data: Uint8Array) => {
    if (this.scope && this.texture) this.scope.patch(this.texture, 0, column, data.length, 1, data);
    else this.painter?.column(column, data, this.shade);
  };

  constructor(
    private readonly env: LayerEnv<P>,
    private readonly scope: GlScope | null,
    private readonly program: Program | null,
  ) {}

  update(ctx: UpdateContext): void {
    const { params } = this.env;
    const s = this.settings;
    s.seconds = params.num("seconds");
    s.rows = params.num("rows");
    s.range = params.band("range");
    s.scale = params.str("scale") as HistorySettings["scale"];
    s.tilt = params.num("tilt");
    s.sensitivity = params.num("sensitivity");
    s.floor = params.num("floor");
    if (this.history.prepare(ctx.frame, s)) this.renew(s.rows);
    if (this.painter) {
      const { shade } = this;
      shade.table = params.gradient("colors").data;
      shade.contrast = params.num("contrast");
      shade.brightness = params.num("brightness");
      shade.clear = params.bool("clear");
      this.painter.tick(ctx.dt);
    }
    this.history.step(ctx.frame, ctx.dt, s, this.write);
    this.dirty = true;
  }

  private renew(rows: number): void {
    const { scope } = this;
    if (scope) {
      scope.free(this.texture);
      this.texture = scope.texture({ width: rows, height: COLUMNS, format: "r8", wrap: "repeat" }, new Uint8Array(rows * COLUMNS));
      this.colors ??= scope.texture({ width: 256, height: 1 }, new Uint8Array(1024));
      return;
    }
    this.painter?.dispose();
    this.painter = new Painter2d(rows);
  }

  /** The names of frequencies, drawn when something about them changes. */
  private label(size: Size): HTMLCanvasElement | null {
    const { params, media } = this.env;
    const layout = params.str("layout");
    if (!params.bool("labels") || (layout !== "left" && layout !== "down")) return null;
    const key = `${size.width}x${size.height}/${layout}/${this.settings.range.from}/${this.settings.range.to}/${this.settings.scale}`;
    if (this.text && key === this.textKey) return this.text;
    this.textKey = key;
    this.text ??= document.createElement("canvas");
    this.text.width = size.width;
    this.text.height = size.height;
    const ctx = this.text.getContext("2d");
    if (!ctx) return null;
    const px = Math.max(10, Math.min(size.width, size.height) * 0.022);
    ctx.font = `500 ${px}px ${media.fonts.body}`;
    ctx.fillStyle = "rgba(255,255,255,0.78)";
    ctx.strokeStyle = "rgba(0,0,0,0.55)";
    ctx.lineWidth = px * 0.22;
    ctx.lineJoin = "round";
    ctx.textBaseline = "middle";
    for (const { hz, at } of marks(this.history.centers)) {
      const text = hzText(hz);
      const wide = ctx.measureText(text).width;
      const x = layout === "left" ? size.width - wide - px * 0.8 : Math.max(px * 0.4, Math.min(size.width - wide - px * 0.4, at * size.width - wide / 2));
      const y = layout === "left" ? Math.max(px, Math.min(size.height - px, (1 - at) * size.height)) : px * 1.2;
      ctx.strokeText(text, x, y);
      ctx.fillText(text, x, y);
    }
    return this.text;
  }

  drawGl(target: RenderTarget): void {
    const { params } = this.env;
    const { scope, program, texture, colors, history } = this;
    if (!scope || !program || !texture || !colors) return;
    const table = params.gradient("colors");
    if (table.version !== this.colorsVersion) {
      this.colorsVersion = table.version;
      scope.upload(colors, table.data);
    }
    const before = this.textKey;
    const text = this.label({ width: target.width, height: target.height, aspect: target.width / target.height, ratio: 1 });
    if (text && (!this.written || before !== this.textKey)) this.written = scope.image(text, { into: this.written });
    program
      .use()
      .f("uRing", history.column + history.part, history.shown, COLUMNS, LAYOUTS.indexOf(params.str("layout") as (typeof LAYOUTS)[number]))
      .f("uGrade", params.num("contrast"), params.num("brightness"), params.bool("clear") ? 1 : 0, params.num("radius"))
      .f("uFar", tunnelEnd(target.width / target.height))
      .f("uWritten", text ? 1 : 0)
      .t("uHistory", texture)
      .t("uColors", colors)
      .t("uText", this.written ?? scope.context.shared.empty);
    scope.draw(program, target);
  }

  draw2d(ctx: CanvasRenderingContext2D, size: Size): void {
    const { params } = this.env;
    const { painter, history } = this;
    if (!painter) return;
    const layout = params.str("layout");
    if (layout === "left") painter.left(ctx, size, history);
    else if (layout === "down") painter.down(ctx, size, history);
    else if (layout === "ring") painter.ring(ctx, size, history, params.num("seconds"), params.num("radius"));
    else painter.tunnel(ctx, size, params.num("seconds"), params.num("radius"), this.shade);
    const text = this.label(size);
    if (text) ctx.drawImage(text, 0, 0);
  }

  dispose(): void {
    this.painter?.dispose();
    if (this.text) this.text.width = this.text.height = 0;
    this.painter = this.text = null;
  }
}

export const create: LayerModule["create"] = async (env) => new Spectrogram(env as unknown as LayerEnv<P>, env.gl, env.gl ? await env.gl.program(FRAGMENT, { label: "spectrogram" }) : null);
