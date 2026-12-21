import type { LayerEnv, LayerModule, StageMedia, UpdateContext } from "../../render/types";
import { ease, Ink, Seen } from "../shared/ink";
import { paintedLayer, plain, type Painted, type Painter } from "../shared/painter";
import { lean, newRegion, regionOf, unitOf } from "../shared/place";
import { familyOf, Words, type TextLook } from "../shared/words";
import type { PARAMS } from "./spec";

type P = typeof PARAMS;

/** "9:41" and "AM" (empty with 24 hours), in the person's language. */
export function timeParts(now: Date, format: string, seconds: boolean, locale?: string): { time: string; half: string } {
  const options: Intl.DateTimeFormatOptions = { hour: "numeric", minute: "2-digit", ...(seconds ? { second: "2-digit" } : {}), ...(format === "auto" ? {} : format === "h24" ? { hourCycle: "h23" } : { hour12: true }) };
  const parts = new Intl.DateTimeFormat(locale, options).formatToParts(now);
  const half = parts.find((p) => p.type === "dayPeriod")?.value ?? "";
  const time = parts
    .filter((p) => p.type !== "dayPeriod")
    .map((p) => p.value)
    .join("")
    .trim();
  return { time, half };
}

/** 1 by day, less at night, with half an hour to get there. */
export function nightLight(hour: number, darker: number): number {
  const night = hour >= 12 ? ease((hour - 21.5) / 0.5) : 1 - ease((hour - 6) / 0.5);
  return 1 - darker * night;
}

class Clock implements Painted {
  dirty = true;
  /** One picture per sign, so a second costs nothing and digits don't push each other around. */
  private signs = new Map<string, Words>();
  private half: Words | null = null;
  private date: Words | null = null;
  private time = "";
  private tick = -1;
  private look: TextLook | null = null;
  private advance = 0;
  private media: StageMedia | null = null;
  private revision = -1;
  private width = 0;
  private height = 0;
  private light = 1;
  private readonly region = newRegion();
  private readonly color = new Ink();
  private readonly seen = new Seen(4);
  private readonly style = plain([1, 1, 1, 1]);

  constructor(private readonly env: LayerEnv<P>) {}

  /** The minute, or the second, since 1970. */
  private now(): number {
    return Math.floor(Date.now() / (this.env.params.bool("seconds") ? 1000 : 60_000));
  }
  outdated(): boolean {
    return this.now() !== this.tick;
  }

  update(ctx: UpdateContext): void {
    const { params } = this.env;
    const { size, media } = ctx;
    let set = false;
    const edited = params.revision !== this.revision || size.width !== this.width || size.height !== this.height || media.fonts !== this.media?.fonts;
    if (edited) this.restyle(ctx);
    if (edited || media !== this.media) {
      regionOf(params.str("place"), size, media.insets, unitOf(size) * 0.065, this.region);
      this.media = media;
      this.revision = params.revision;
      this.width = size.width;
      this.height = size.height;
      set = true;
    }
    if (edited || this.outdated()) {
      this.tell(ctx);
      set = true;
    }
    this.style.color = this.color.of(params, "color", ctx.palette);
    this.dirty = this.seen.see(this.color.version).see(params.num("shadow")).see(this.light).changed() || set;
  }

  private clear(scope: LayerEnv["gl"]): void {
    for (const words of this.signs.values()) words.dispose(scope);
    this.signs.clear();
    this.half?.dispose(scope);
    this.date?.dispose(scope);
    this.half = this.date = null;
  }

  private restyle(ctx: UpdateContext): void {
    const { params, gl } = this.env;
    this.clear(gl);
    const px = Math.max(params.num("size") * unitOf(ctx.size), 14 * ctx.size.ratio);
    this.look = { family: familyOf(params.str("font"), ctx.media.fonts), weight: params.num("weight"), size: px, leading: 1, spacing: 0 };
    this.advance = 0;
    for (const digit of "0123456789") this.advance = Math.max(this.advance, new Words(digit, this.look, 1e5, 1).width);
  }

  private sign(char: string): Words {
    let words = this.signs.get(char);
    if (!words) this.signs.set(char, (words = new Words(char, this.look!, 1e5, 1)));
    return words;
  }

  private tell(ctx: UpdateContext): void {
    const { params, gl } = this.env;
    const now = new Date();
    const { time, half } = timeParts(now, params.str("format"), params.bool("seconds"));
    this.tick = this.now();
    this.time = time;
    this.light = nightLight(now.getHours() + now.getMinutes() / 60, params.num("night"));
    const small: TextLook = { ...this.look!, family: familyOf("body", ctx.media.fonts), weight: 500, size: Math.max(this.look!.size * 0.17, 11 * ctx.size.ratio), leading: 1.3 };
    if (this.half?.text !== half) {
      this.half?.dispose(gl);
      this.half = half ? new Words(half, small, 1e5, 1) : null;
    }
    const date = params.bool("date") ? new Intl.DateTimeFormat(undefined, { weekday: "long", day: "numeric", month: "long" }).format(now) : "";
    if (this.date?.text !== date) {
      this.date?.dispose(gl);
      this.date = date ? new Words(date, small, 1e5, 1) : null;
    }
  }

  private widthOf(char: string): number {
    return /\p{Nd}/u.test(char) ? Math.max(this.advance, this.sign(char).width) : this.sign(char).width;
  }

  paint(painter: Painter): void {
    const { region, style, half, date, look } = this;
    if (!look) return;
    style.shadow = this.env.params.num("shadow");
    const gap = look.size * 0.07;
    let width = half ? half.width + gap * 1.5 : 0;
    for (const char of this.time) width += this.widthOf(char);
    // Longer than there is room (seconds on a phone): smaller, not cut off.
    const k = Math.min(1, region.width / width);
    const height = look.size * 0.8 * k + (date ? date.height + gap : 0);
    const y = Math.round(lean(region.y, region.height, height, region.alignY));
    let x = lean(region.x, region.width, width * k, region.alignX);
    const middle = y + look.size * 0.4 * k;
    style.alpha = this.light;
    style.scale = k;
    for (const char of this.time) {
      const words = this.sign(char);
      const room = this.widthOf(char) * k;
      painter.text(words, Math.round(x + room / 2) - words.width / 2, Math.round(middle) - words.height / 2, style);
      x += room;
    }
    style.scale = 1;
    style.alpha = this.light * 0.7;
    if (half) painter.text(half, Math.round(x + gap * 1.5 * k), Math.round(middle + look.size * 0.36 * k - half.height * 0.78), style);
    if (date) painter.text(date, Math.round(lean(region.x, region.width, date.width, region.alignX)), Math.round(y + height - date.height), style);
  }

  dispose(): void {
    this.clear(null);
  }
}

export const create: LayerModule["create"] = (env) => paintedLayer(env, new Clock(env as unknown as LayerEnv<P>));
