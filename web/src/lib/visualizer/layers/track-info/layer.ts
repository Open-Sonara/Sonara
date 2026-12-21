import type { LayerEnv, LayerModule, StageMedia, UpdateContext } from "../../render/types";
import { ease, Ink, Seen, settle } from "../shared/ink";
import { paintedLayer, Picture, plain, type Painted, type Painter } from "../shared/painter";
import { lean, newRegion, regionOf, unitOf } from "../shared/place";
import { familyOf, Words, type TextLook } from "../shared/words";
import type { PARAMS } from "./spec";

type P = typeof PARAMS;
const CHANGE_S = 0.9;

/** One song's block, set for one size. */
interface Block {
  key: string;
  title: Words;
  artist: Words;
  album: Words | null;
  cover: Picture | null;
  /** Of the text column. */
  width: number;
  height: number;
  coverSize: number;
  gap: number;
}

const two = (n: number) => String(n).padStart(2, "0");
/** 3:07, 1:02:03. */
export function clockOf(seconds: number): string {
  const s = Math.max(0, Math.floor(Number.isFinite(seconds) ? seconds : 0));
  const h = Math.floor(s / 3600);
  const m = Math.floor(s / 60) % 60;
  return h > 0 ? `${h}:${two(m)}:${two(s % 60)}` : `${m}:${two(s % 60)}`;
}

/** 0–1: how much of the block is there, `age` seconds after a song began (the picture's own time, not the song's). */
export function presence(when: string, age: number, stay: number): number {
  if (when !== "change") return 1;
  return age < stay ? 1 : 1 - ease((age - stay) / 1.2);
}

class TrackInfo implements Painted {
  dirty = true;
  private block: Block | null = null;
  private old: Block | null = null;
  private way = 1;
  private age = 0;
  private there = 1;
  private media: StageMedia | null = null;
  private revision = -1;
  private width = 0;
  private height = 0;
  private position = 0;
  private duration = 0;
  private readonly region = newRegion();
  private readonly color = new Ink();
  private readonly seen = new Seen(8);
  private readonly style = plain([1, 1, 1, 1]);
  private readonly times: { passed: Words | null; whole: Words | null; second: number; length: number } = { passed: null, whole: null, second: -1, length: -1 };

  constructor(private readonly env: LayerEnv<P>) {}

  update(ctx: UpdateContext): void {
    const { params, gl } = this.env;
    const { size, media } = ctx;
    const edited = params.revision !== this.revision || size.width !== this.width || size.height !== this.height;
    let set = false;
    if (edited || media !== this.media) {
      set = this.set(ctx, edited);
      this.media = media;
      this.revision = params.revision;
      this.width = size.width;
      this.height = size.height;
    }
    this.age += ctx.wall;
    if (this.way < 1) this.way = Math.min(1, this.way + ctx.wall / CHANGE_S);
    else if (this.old) {
      drop(this.old, gl);
      this.old = null;
    }
    this.there = presence(params.str("when"), this.age, params.num("stay"));
    const progress = params.bool("progress");
    if (progress) {
      this.position = ctx.frame.position;
      this.duration = ctx.frame.duration || media.track?.durationS || 0;
      set = this.setTimes(ctx) || set;
    }
    this.style.color = this.color.of(params, "color", ctx.palette);
    // The line moves by a pixel now and then: often enough.
    const along = progress && this.duration > 0 ? Math.round((this.position / this.duration) * this.region.width) : 0;
    this.dirty = this.seen.see(this.way).see(this.there).see(this.color.version).see(params.num("shadow")).see(params.num("plate")).see(ctx.palette.version).see(along).changed() || set;
  }

  private look(px: number, weight: number, fonts: StageMedia["fonts"], heading: boolean): TextLook {
    return { family: familyOf(heading ? this.env.params.str("font") : "body", fonts), weight, size: px, leading: 1.2, align: this.region.alignX, spacing: heading ? -0.012 : 0 };
  }

  private set(ctx: UpdateContext, edited: boolean): boolean {
    const { params, gl } = this.env;
    const { size, media } = ctx;
    const { track } = media;
    const unit = unitOf(size);
    const { region } = this;
    regionOf(params.str("place"), size, media.insets, unit * 0.065, region);
    const album = params.bool("album") ? [track?.album, track?.year].filter(Boolean).join(" · ") : "";
    const key = track ? `${track.id}\n${track.title}\n${track.artist}\n${album}` : "";
    const cover = params.bool("cover") ? media.artwork : null;
    if (!edited && this.block?.key === key && (this.block.cover?.source ?? null) === cover && media.fonts === this.media?.fonts) return true;

    const px = Math.max(params.num("size") * unit, 14 * size.ratio);
    const small = Math.max(px * 0.52, 11 * size.ratio);
    const beside = cover && region.alignX !== 0;
    const gap = px * 0.42;
    // The cover is as high as the text beside it, or stands above it when that is in the middle.
    const coverSize = cover ? (beside ? px * 1.2 + small * 1.2 * (album ? 2 : 1) + gap * 0.35 : px * 3.2) : 0;
    const width = Math.min(region.width, unit * 1.3) - (beside ? coverSize + gap : 0);
    const title = new Words(track?.title ?? "", this.look(px, 700, media.fonts, true), width, 2);
    const artist = new Words(track?.artist ?? "", this.look(small, 500, media.fonts, false), width, 1);
    const line = album ? new Words(album, this.look(small, 400, media.fonts, false), width, 1) : null;
    const height = title.height + artist.height + (line ? line.height : 0) + gap * 0.35;
    const next: Block = {
      key,
      title,
      artist,
      album: line,
      cover: cover ? new Picture(cover) : null,
      width: Math.max(title.width, artist.width, line?.width ?? 0),
      height,
      coverSize,
      gap,
    };
    const moves = this.block !== null && this.block.key !== key;
    drop(this.old, gl);
    this.old = null;
    if (moves) {
      this.old = this.block;
      this.way = 0;
      this.age = 0;
    } else {
      drop(this.block, gl);
      this.way = 1;
    }
    this.block = next;
    this.times.second = this.times.length = -1;
    return true;
  }

  /** New digits once a second. */
  private setTimes(ctx: UpdateContext): boolean {
    const { times } = this;
    const { size, media } = ctx;
    const second = Math.floor(this.position);
    const length = Math.round(this.duration);
    if (second === times.second && length === times.length) return false;
    const px = Math.max(this.env.params.num("size") * unitOf(size) * 0.36, 11 * size.ratio);
    const look = this.look(px, 500, media.fonts, false);
    times.passed?.dispose(this.env.gl);
    times.passed = new Words(clockOf(second), look, 1e4, 1);
    if (length !== times.length) {
      times.whole?.dispose(this.env.gl);
      times.whole = new Words(clockOf(length), look, 1e4, 1);
    }
    times.second = second;
    times.length = length;
    return true;
  }

  paint(painter: Painter): void {
    const { params } = this.env;
    this.style.shadow = params.num("shadow");
    if (this.there <= 0) return;
    const plate = params.num("plate");
    const { block, old, way } = this;
    if (plate > 0 && block) this.panel(painter, block, old, plate);
    if (old) this.put(painter, old, 1 - ease(way * 2.4), -settle(way) * 0.35, 1);
    if (block) this.put(painter, block, 1, 0, way);
    if (params.bool("progress") && this.duration > 0 && block) this.line(painter, block);
  }

  private get lineHeight(): number {
    return this.env.params.bool("progress") && this.duration > 0 && this.times.passed ? this.times.passed.height * 1.7 : 0;
  }

  /** Left edge, top edge of the whole block. */
  private edges(b: Block): { x: number; y: number; width: number; height: number } {
    const { region } = this;
    const beside = b.coverSize > 0 && region.alignX !== 0;
    const width = beside ? b.coverSize + b.gap + b.width : Math.max(b.width, b.coverSize);
    const height = (beside ? Math.max(b.height, b.coverSize) : b.height + (b.coverSize ? b.coverSize + b.gap : 0)) + this.lineHeight;
    return { x: lean(region.x, region.width, width, region.alignX), y: lean(region.y, region.height, height, region.alignY), width, height };
  }

  private panel(painter: Painter, block: Block, old: Block | null, plate: number): void {
    const to = this.edges(block);
    const from = old ? this.edges(old) : to;
    const k = ease(this.way * 1.5);
    const pad = block.title.look.size * 0.5;
    const mix = (a: number, b: number) => a + (b - a) * k;
    const width = Math.max(mix(from.width, to.width), this.lineHeight ? this.lineWidth(block) : 0);
    painter.panel(mix(from.x, to.x) - pad, mix(from.y, to.y) - pad, width + pad * 2, mix(from.height, to.height) + pad * 2, pad * 0.8, this.env.palette.background, plate * this.there);
  }

  /** `below`: of the title's size; `way`: how far it has come in, row after row. */
  private put(painter: Painter, b: Block, alpha: number, below: number, way: number): void {
    const { region, style } = this;
    const { x, y, width } = this.edges(b);
    const px = b.title.look.size;
    const beside = b.coverSize > 0 && region.alignX !== 0;
    const lift = below * px;
    let top = y;
    let left = x;
    if (b.cover) {
      const k = way >= 1 ? 1 : settle(way * 1.3);
      const cx = beside ? (region.alignX < 0 ? x : x + width - b.coverSize) : x + (width - b.coverSize) / 2;
      painter.picture(b.cover, Math.round(cx), Math.round(y + lift + (1 - k) * px * 0.3), Math.round(b.coverSize), Math.round(b.coverSize), b.coverSize * 0.07, alpha * k * this.there);
      if (beside && region.alignX < 0) left += b.coverSize + b.gap;
      if (!beside) top += b.coverSize + b.gap;
    }
    if (beside) top += Math.max(0, (b.coverSize - b.height) / 2);
    const column = beside ? b.width : width;
    const row = (words: Words | null, at: number, dim: number, order: number) => {
      if (!words) return;
      const k = way >= 1 ? 1 : ease(way * 1.7 - 0.25 - order * 0.16);
      style.alpha = alpha * dim * k * this.there;
      const rise = way >= 1 ? 0 : (1 - settle(way * 1.7 - 0.25 - order * 0.16)) * px * 0.35;
      painter.text(words, Math.round(lean(left, column, words.width, region.alignX)), Math.round(at + lift) + rise, style);
    };
    row(b.title, top, 1, 0);
    row(b.artist, top + b.title.height + b.gap * 0.15, 0.86, 1);
    row(b.album, top + b.title.height + b.artist.height + b.gap * 0.35, 0.72, 2);
  }

  private lineWidth(block: Block): number {
    return Math.max(this.edges(block).width, Math.min(this.region.width, block.title.look.size * 6.5));
  }

  private line(painter: Painter, block: Block): void {
    const { region, times, style } = this;
    if (!times.passed || !times.whole) return;
    const { y, height } = this.edges(block);
    const width = this.lineWidth(block);
    const x = Math.round(lean(region.x, region.width, width, region.alignX));
    const h = Math.max(2, Math.round(block.title.look.size * 0.055));
    const top = Math.round(y + height - this.lineHeight + times.passed.height * 0.35);
    const share = Math.max(0, Math.min(1, this.position / this.duration));
    painter.panel(x, top, width, h, h / 2, style.color, 0.26 * this.there);
    painter.panel(x, top, Math.max(h, width * share), h, h / 2, style.color, 0.95 * this.there);
    style.alpha = 0.7 * this.there;
    painter.text(times.passed, x, top + h * 2, style);
    painter.text(times.whole, x + width - times.whole.width, top + h * 2, style);
  }

  dispose(): void {
    drop(this.block, null);
    drop(this.old, null);
    this.times.passed?.dispose(null);
    this.times.whole?.dispose(null);
  }
}

function drop(block: Block | null, scope: LayerEnv["gl"]): void {
  if (!block) return;
  block.title.dispose(scope);
  block.artist.dispose(scope);
  block.album?.dispose(scope);
  block.cover?.forget(scope);
}

export const create: LayerModule["create"] = (env) => paintedLayer(env, new TrackInfo(env as unknown as LayerEnv<P>));
