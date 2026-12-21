import type { LayerEnv, LayerModule, StageMedia, UpdateContext } from "../../render/types";
import { ease, Ink, Seen, settle } from "../shared/ink";
import { paintedLayer, plain, type Painted, type Painter } from "../shared/painter";
import { lean, newRegion, regionOf, unitOf } from "../shared/place";
import { familyOf, Words } from "../shared/words";
import type { PARAMS } from "./spec";

type P = typeof PARAMS;
const CHANGE_S = 0.7;

/** What a field says about the song that plays; unknown fields stay as they were written. */
export function filledIn(template: string, media: Pick<StageMedia, "track" | "next">): string {
  const { track, next } = media;
  const fields: Record<string, string> = {
    title: track?.title ?? "",
    artist: track?.artist ?? "",
    album: track?.album ?? "",
    year: track?.year ? String(track.year) : "",
    genre: track?.genre ?? "",
    next: next ? `${next.title} · ${next.artist}` : "",
  };
  let asked = 0;
  let empty = 0;
  const out = template.replace(/\{(\w+)\}/g, (whole, name: string) => {
    if (!Object.hasOwn(fields, name)) return whole;
    asked += 1;
    if (!fields[name]) empty += 1;
    return fields[name];
  });
  // "by" without anybody: nothing at all is better.
  return asked > 0 && asked === empty ? "" : out.trim();
}

class Text implements Painted {
  dirty = true;
  private words: Words | null = null;
  private old: Words | null = null;
  private way = 1;
  private media: StageMedia | null = null;
  private revision = -1;
  private width = 0;
  private height = 0;
  private margin = 0;
  private readonly region = newRegion();
  private readonly color = new Ink();
  private readonly seen = new Seen(5);
  private readonly style = plain([1, 1, 1, 1]);

  constructor(private readonly env: LayerEnv<P>) {}

  update(ctx: UpdateContext): void {
    const { params } = this.env;
    const { size } = ctx;
    const edited = params.revision !== this.revision || size.width !== this.width || size.height !== this.height;
    let set = false;
    if (edited || ctx.media !== this.media) {
      set = this.set(ctx, edited);
      this.media = ctx.media;
      this.revision = params.revision;
      this.width = size.width;
      this.height = size.height;
    }
    if (this.way < 1) this.way = Math.min(1, this.way + ctx.wall / CHANGE_S);
    else if (this.old) this.old = (this.old.dispose(this.env.gl), null);
    this.style.color = this.color.of(params, "color", ctx.palette);
    this.dirty = this.seen.see(this.way).see(this.color.version).see(params.num("shadow")).see(params.num("plate")).see(ctx.palette.version).changed() || set;
  }

  private set(ctx: UpdateContext, edited: boolean): boolean {
    const { params, gl } = this.env;
    const { size, media } = ctx;
    const content = params.str("content");
    let text = filledIn(content === "own" ? params.str("text") : `{${content}}`, media);
    if (params.bool("upper")) text = text.toLocaleUpperCase();
    const unit = unitOf(size);
    this.margin = unit * 0.06;
    regionOf(params.str("place"), size, media.insets, this.margin, this.region);
    if (!edited && this.words?.text === text && media.fonts === this.media?.fonts) return true;
    const px = Math.max(params.num("size") * unit, 11 * size.ratio);
    const look = { family: familyOf(params.str("font"), media.fonts), weight: params.num("weight"), size: px, spacing: params.num("spacing"), align: this.region.alignX };
    const words = new Words(text, look, this.region.width * params.num("width"), params.num("rows"));
    // Another song's text moves in; an edit is there at once.
    const moves = this.words !== null && this.words.text !== text && !edited && params.str("change") !== "cut";
    this.old?.dispose(gl);
    this.old = null;
    if (moves) {
      this.old = this.words;
      this.way = 0;
    } else {
      this.words?.dispose(gl);
      this.way = 1;
    }
    this.words = words;
    return true;
  }

  paint(painter: Painter): void {
    const { params } = this.env;
    const rises = params.str("change") === "rise" ? 0.5 : 0;
    this.style.shadow = params.num("shadow");
    const plate = params.num("plate");
    const into = ease(this.way * 1.6 - 0.6);
    if (plate > 0) {
      const from = this.old && !this.old.empty ? this.old : this.words!;
      const to = this.words!.empty ? from : this.words!;
      const w = from.width + (to.width - from.width) * into;
      const h = from.height + (to.height - from.height) * into;
      const pad = to.look.size * 0.45;
      const there = (from.empty ? 0 : 1 - into) + (this.words!.empty ? 0 : into);
      const { x, y, width, height, alignX, alignY } = this.region;
      painter.panel(lean(x, width, w, alignX) - pad * 1.3, lean(y, height, h, alignY) - pad * 0.7, w + pad * 2.6, h + pad * 1.4, pad, this.env.palette.background, plate * Math.min(1, there));
    }
    if (this.old) this.put(painter, this.old, 1 - ease(this.way * 2.2), -settle(this.way) * rises);
    this.put(painter, this.words!, into, (1 - settle(this.way * 1.4 - 0.4)) * rises);
  }

  private put(painter: Painter, words: Words, alpha: number, below: number): void {
    const { x, y, width, height, alignX, alignY } = this.region;
    this.style.alpha = alpha;
    painter.text(words, Math.round(lean(x, width, words.width, alignX)), Math.round(lean(y, height, words.height, alignY)) + below * words.look.size, this.style);
  }

  dispose(): void {
    this.words?.dispose(null);
    this.old?.dispose(null);
  }
}

export const create: LayerModule["create"] = (env) => paintedLayer(env, new Text(env as unknown as LayerEnv<P>));
