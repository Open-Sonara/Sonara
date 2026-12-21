/**
 * The song's words. Where a line stands and how much of it is lit follows from the song's position alone, so seeking,
 * pausing and pictures of a single moment are right by themselves; only the scrolling eases in the picture's own time.
 */
import type { LayerEnv, LayerModule, Size, Space, StageMedia, UpdateContext } from "../../render/types";
import { apart, ease, Ink, Seen, settle } from "../shared/ink";
import { paintedLayer, plain, type Painted, type Painter } from "../shared/painter";
import { lean, newRegion, regionOf, unitOf, type Region } from "../shared/place";
import { planeMatrix, type PlaneAt } from "../shared/plane";
import { breakable } from "../shared/type";
import { familyOf, rowsOf, widthOf, Words, type TextLook } from "../shared/words";
import { itemAt, lineFrom, modelOf, pagesOf, posterRows, sungOf, type Item, type Model } from "./model";
import type { PARAMS } from "./spec";

type P = typeof PARAMS;

/** Lines kept as pictures: what is visible, and a few that were. */
const KEPT = 18;
const EMPTY: Model = { items: [], estimated: false };
const NO_RANGES: { from: number; to: number }[] = [];
const ramp = (t: number, seconds: number) => ease(t / seconds);
/** Names of kept lines, made once. */
const KEYS = Array.from({ length: 400 }, (_, i) => String(i));

interface Row {
  key: string;
  words: Words;
  /** Index of the row's first timed word in the line. */
  first: number;
  order: number;
}

class Lyrics implements Painted {
  dirty = true;
  private model = EMPTY;
  private readonly kept = new Map<string, Words>();
  private source: StageMedia["lyrics"] | undefined = undefined;
  private media: StageMedia | null = null;
  private revision = -1;
  private width = 0;
  private height = 0;
  private px = 40;
  private small = 14;
  /** Seconds into the lyrics. */
  private t = 0;
  /** Where the scrolling stands, in items, and how fast it moves. */
  private at = 0;
  private speed = 0;
  private pages: string[] = [];
  private pageKeys: string[] = [];
  /** Who the words come from, and whether their timing is a guess. */
  private noteLine = "";
  private page = 0;
  private pageBefore = -1;
  private pageWay = 1;
  private time = 0;
  private motion = 1;
  /** The camera of a scene with 3D layers: lyrics in space stand in that space. */
  private space: Space | undefined;
  private readonly region = newRegion();
  private readonly body: Region = newRegion();
  private readonly soft = new Ink();
  private readonly strong = new Ink();
  private readonly dimmed = new Float32Array(4);
  private readonly lit = new Float32Array(4);
  private readonly style = plain([1, 1, 1, 1]);
  private readonly seen = new Seen(12);
  private readonly inks = new Seen(3);
  private readonly view = new Float32Array(16);
  private readonly plane: PlaneAt = { x: 0, y: 0, z: 0, yaw: 0, pitch: 0, roll: 0, scale: 1 };

  constructor(private readonly env: LayerEnv<P>) {}

  // Every frame ------------------------------------------------------------------------------------------------------

  update(ctx: UpdateContext): void {
    const { params } = this.env;
    const { size, media, frame, wall } = ctx;
    this.space = ctx.space;
    const edited = params.revision !== this.revision || size.width !== this.width || size.height !== this.height || media.fonts !== this.media?.fonts || media.insets !== this.media?.insets;
    const other = media.lyrics !== this.source;
    if (other) {
      this.source = media.lyrics;
      this.model = media.lyrics?.synced ? modelOf(media.lyrics.lines) : EMPTY;
      this.at = this.speed = 0;
    }
    if (edited || other || media.track !== this.media?.track) {
      this.forget();
      this.revision = params.revision;
      this.width = size.width;
      this.height = size.height;
      this.media = media;
      this.setUp(size, media);
    }
    this.media = media;
    this.t = frame.position - (media.lyrics?.offsetMs ?? 0) / 1000 - params.num("offset");
    this.time = ctx.time;
    this.motion = ctx.motion;

    const soft = this.soft.of(params, "color", ctx.palette);
    const strong = this.strong.of(params, "highlight", ctx.palette);
    this.dimmed.set(soft);
    this.dimmed[3] = soft[3] * params.num("dim");
    if (this.inks.see(this.soft.version).see(this.strong.version).see(params.num("dim")).changed()) {
      this.lit.set(strong);
      if (!String(params.baseValue("highlight")).startsWith("#")) apart(this.lit, soft, this.dimmed[3], ctx.palette.background);
    }
    this.glide(wall, other);
    this.turnPage(frame.position / (frame.duration || media.track?.durationS || 1), wall, other || edited);

    const changed = this.seen
      .see(this.t)
      .see(this.at)
      .see(this.pageWay)
      .see(this.page)
      .see(this.soft.version)
      .see(this.strong.version)
      .see(params.num("dim"))
      .see(params.num("glow"))
      .see(params.num("shadow"))
      .see(params.num("plate"))
      .see(ctx.palette.version)
      .see(params.str("style") === "space" || params.str("style") === "float" ? this.time : 0)
      .changed();
    this.dirty = changed || edited || other;
  }

  /** The scrolling follows the song like something with weight: quick, without a jolt, never past its goal. */
  private glide(wall: number, atOnce: boolean): void {
    const { items } = this.model;
    // A moment early: the line is in its place when its first word comes.
    const goal = Math.max(0, itemAt(items, this.t + 0.22));
    const far = Math.abs(goal - this.at);
    if (atOnce || far > 12) {
      this.at = goal;
      this.speed = 0;
      return;
    }
    let left = Math.min(0.1, wall);
    while (left > 0) {
      const dt = Math.min(0.01, left);
      this.speed += ((goal - this.at) * 120 - this.speed * 22) * dt;
      this.at += this.speed * dt;
      left -= dt;
    }
    if (far < 0.0005 && Math.abs(this.speed) < 0.001) {
      this.at = goal;
      this.speed = 0;
    }
  }

  private turnPage(share: number, wall: number, atOnce: boolean): void {
    if (!this.pages.length) return;
    const page = Math.max(0, Math.min(this.pages.length - 1, Math.floor(share * this.pages.length)));
    if (page !== this.page) {
      this.pageBefore = this.page;
      this.page = page;
      this.pageWay = 0;
    }
    this.pageWay = atOnce ? 1 : Math.min(1, this.pageWay + wall / 0.8);
  }

  private setUp(size: Size, media: StageMedia): void {
    const { params } = this.env;
    const unit = unitOf(size);
    const style = params.str("style");
    this.px = Math.max(params.num("size") * unit * (style === "subtitle" ? 0.62 : style === "space" ? 1.05 : 1), 13 * size.ratio);
    this.small = Math.max(unit * 0.019, 10.5 * size.ratio);
    regionOf(params.str("place"), size, media.insets, unit * 0.07, this.region);
    // Lines that move up through their place take half of the picture at its top or bottom, not all of it.
    if ((style === "scroll" || style === "float") && this.region.alignY !== 0) {
      const half = this.region.height * 0.55;
      if (this.region.alignY === 1) this.region.y += this.region.height - half;
      this.region.height = half;
    }
    Object.assign(this.body, this.region);
    this.noteLine = this.noteText();
    if (this.noteLine) this.body.height = Math.max(1, this.body.height - this.small * 2.4);
    this.pages = [];
    const { lyrics } = media;
    if (lyrics && !lyrics.synced && lyrics.plain) {
      const look = this.look(this.pagePx, 500);
      const rows = Math.max(3, Math.floor((this.body.height - this.small * 3) / (look.size * 1.45)));
      this.pages = pagesOf(lyrics.plain, rows, (line) => rowsOf(line, look, this.body.width));
      this.pageKeys = this.pages.flatMap((_, i) => [`label ${i}`, `page ${i}`]);
      this.page = 0;
      this.pageBefore = -1;
      this.pageWay = 1;
    }
  }

  private get pagePx(): number {
    return Math.max(this.px * 0.5, this.small * 1.25);
  }

  /** What has to stand under the words: who they come from, and that their timing is a guess. */
  private noteText(): string {
    const { lyrics } = this.media!;
    if (!lyrics) return "";
    const credit = lyrics.synced || this.pages.length || lyrics.plain ? (lyrics.credit ?? "") : "";
    return [credit, this.model.estimated ? "Estimated word timing" : ""].filter(Boolean).join(" · ");
  }

  // Texts as pictures ------------------------------------------------------------------------------------------------

  private look(size: number, weight?: number, leading = 1.18): TextLook {
    const { params } = this.env;
    return { family: familyOf(params.str("font"), this.media!.fonts), weight: weight ?? params.num("weight"), size, spacing: -0.012, leading, align: this.region.alignX };
  }

  /** A text drawn before, now the newest (the oldest goes first). */
  private got(key: string): Words | undefined {
    const words = this.kept.get(key);
    if (words) {
      this.kept.delete(key);
      this.kept.set(key, words);
    }
    return words;
  }

  private store(key: string, words: Words): Words {
    this.kept.set(key, words);
    if (this.kept.size > KEPT) {
      const [oldest, gone] = this.kept.entries().next().value!;
      gone.dispose(this.env.gl);
      this.kept.delete(oldest);
    }
    return words;
  }

  private forget(): void {
    for (const words of this.kept.values()) words.dispose(this.env.gl);
    this.kept.clear();
  }

  /** A line, smaller when it doesn't fit into its rows. */
  private wordsOf(item: Item, index: number, rows: number): Words {
    const key = KEYS[index] ?? String(index);
    const known = this.got(key);
    if (known) return known;
    let words = this.fitted(item, this.px, rows);
    for (let i = 1; words.setting.cut && i < 5; i += 1) words = this.fitted(item, this.px * 0.86 ** i, rows);
    return this.store(key, words);
  }

  private fitted(item: Item, px: number, rows: number): Words {
    const look = this.look(px);
    const words = new Words(item.text, look, this.body.width, rows, item.words.length ? item.words : NO_RANGES);
    // Lines from the right lean on the other edge.
    if (words.setting.rtl && look.align) look.align = look.align === 1 ? -1 : 1;
    return words;
  }

  // Drawing ----------------------------------------------------------------------------------------------------------

  paint(painter: Painter, size: Size): void {
    const { params } = this.env;
    this.style.shadow = params.num("shadow");
    this.style.scale = 1;
    this.style.blur = this.style.glow = 0;
    if (!this.model.items.length) {
      if (this.pages.length) this.drawPages(painter);
      else if (params.str("without") === "title") this.title(painter);
      this.note(painter);
      return;
    }
    switch (params.str("style")) {
      case "karaoke":
        this.karaoke(painter);
        break;
      case "lines":
        this.one(painter, 0.35, true);
        break;
      case "subtitle":
        this.one(painter, 0, false);
        break;
      case "float":
        this.float(painter);
        break;
      case "big":
        this.big(painter);
        break;
      case "space":
        this.plane.pitch = -34;
        this.plane.yaw = 5 * Math.sin(this.time * 0.17) * this.motion;
        this.plane.roll = 1.2 * Math.sin(this.time * 0.13) * this.motion;
        this.plane.y = -0.06;
        painter.view(this.space?.plane(this.view, this.plane) ?? planeMatrix(this.view, this.plane, size.width / size.height));
        this.scroll(painter, true);
        painter.view(null);
        break;
      default:
        this.scroll(painter, false);
    }
    this.note(painter);
  }

  private x(words: Words): number {
    const { body } = this;
    const { align = 0 } = words.look;
    return lean(body.x, body.width, words.width, align);
  }

  /** How much a line is lit as a whole, 0–1: from its beginning until the next thing begins. */
  private lightOf(index: number): number {
    const { items } = this.model;
    const item = items[index];
    const next = items[index + 1];
    const until = next ? next.start + (next.kind === "gap" ? 0.7 : 0) : item.end + 1.5;
    return ramp(this.t - item.start + 0.08, 0.22) * (1 - ramp(this.t - until, 0.4));
  }

  /** One line: words that fill up, or the whole of it lit. `light`: from `lightOf`, or 1. */
  private line(painter: Painter, item: Item, words: Words, x: number, y: number, alpha: number, light: number, whole = false): void {
    const { style, dimmed, lit } = this;
    style.color = dimmed;
    if (light < 1) {
      style.glow = 0;
      style.alpha = alpha * (1 - light);
      painter.text(words, x, y, style);
    }
    if (light <= 0) return;
    style.alpha = alpha * light;
    style.glow = this.env.params.num("glow") * light;
    if (whole || !item.words.length) {
      style.color = lit;
      painter.text(words, x, y, style);
      style.glow = 0;
      return;
    }
    const { pieces, look } = words;
    for (let i = 0; i < pieces.length; i += 1) {
      const word = item.words[i];
      const sung = sungOf(word, this.t);
      // A word rises a little as it's sung, and stays there until the line is over.
      const lift = settle((this.t - word.start) / Math.max(0.25, word.end - word.start)) * look.size * 0.035 * this.motion;
      const row = pieces[i];
      let wide = 0;
      for (let k = 0; k < row.length; k += 1) wide += row[k].width;
      let before = 0;
      for (let k = 0; k < row.length; k += 1) {
        const fill = wide > 0 ? (sung * wide - before) / Math.max(1, row[k].width) : sung;
        painter.piece(words, row[k], x, y, style, lit, Math.max(0, Math.min(1, fill)), lift);
        before += row[k].width;
      }
    }
    style.glow = 0;
  }

  /** Three dots that fill while the music plays without words. `alpha` already counts how near its ends are. */
  private dots(painter: Painter, gap: Item, x: number, y: number, align: number, alpha: number): void {
    const r = this.px * 0.13;
    const step = r * 3.6;
    const share = Math.max(0, Math.min(1, (this.t - gap.start) / Math.max(0.1, gap.end - gap.start)));
    const left = x - ((step * 2 + r * 2) * (align + 1)) / 2;
    const breath = 1 + 0.08 * Math.sin(this.t * 1.9) * this.motion;
    for (let i = 0; i < 3; i += 1) {
      const full = ease(share * 3 - i);
      const size = r * breath * (0.85 + 0.25 * full);
      const cx = left + r + i * step;
      painter.panel(cx - size, y - size, size * 2, size * 2, size, this.lit, alpha * (0.22 + 0.7 * full));
    }
  }

  private quiet(gap: Item): number {
    return ramp(this.t - gap.start - 0.5, 0.6) * (1 - ramp(this.t - gap.end + 0.5, 0.5));
  }

  // Styles -----------------------------------------------------------------------------------------------------------

  private heightOf(index: number, rows: number): number {
    const item = this.model.items[index];
    return item.kind === "gap" ? this.px * 0.9 : this.wordsOf(item, index, rows).height + this.px * 0.62;
  }

  /** Pixels from where the scrolling stands down to the middle of an item. */
  private distance(index: number, rows: number): number {
    const { at } = this;
    const base = Math.floor(at);
    let sum = 0;
    for (let i = Math.min(index, base); i < Math.max(index, base); i += 1) sum += (this.heightOf(i, rows) + this.heightOf(i + 1, rows)) / 2;
    const part = at > base && base + 1 < this.model.items.length ? ((at - base) * (this.heightOf(base, rows) + this.heightOf(base + 1, rows))) / 2 : 0;
    return (index < base ? -sum : sum) - part;
  }

  private scroll(painter: Painter, deep: boolean): void {
    const { items } = this.model;
    const { body, px, style, at } = this;
    const rows = 3;
    const base = Math.max(0, Math.min(items.length - 1, Math.floor(at)));
    const anchor = body.y + body.height * (deep ? 0.6 : body.alignY < 0 ? 0.2 : body.alignY > 0 ? 0.72 : 0.44);
    const top = deep ? body.y - body.height * 0.55 : body.y;
    const bottom = body.y + body.height * (deep ? 1.1 : 1);
    const fade = body.height * 0.16;
    for (let way = -1; way <= 1; way += 2) {
      for (let i = way < 0 ? base : base + 1, n = 0; i >= 0 && i < items.length && n < 9; i += way, n += 1) {
        const own = this.heightOf(i, rows);
        const y = anchor + this.distance(i, rows);
        if (y + own / 2 < top || y - own / 2 > bottom) break;
        const away = Math.abs(i - at);
        const edge = Math.min(1, Math.max(0, (y - own * 0.32 - top) / fade), Math.max(0, (bottom - y - own * 0.32) / fade));
        const alpha = edge * Math.max(0.25, 1 - Math.max(0, away - 1) * 0.16);
        const item = items[i];
        if (item.kind === "gap") {
          const { alignX } = this.region;
          this.dots(painter, item, lean(body.x, body.width, 0, alignX), y, alignX, alpha * this.quiet(item));
          continue;
        }
        const words = this.wordsOf(item, i, rows);
        const small = Math.min(1, away) * 0.07;
        style.scale = 1 - small;
        // Out of focus with distance, as far as the graphics card does it for nothing.
        style.blur = Math.max(0, away - 0.6) * px * 0.013;
        const x = this.x(words) + (small * words.width * (words.look.align ?? 0)) / 2;
        this.line(painter, item, words, x, y - words.height / 2, alpha, this.lightOf(i));
      }
    }
    style.scale = 1;
    style.blur = 0;
  }

  /** Two places that take turns: while one line is sung, the next one is already there to be read. */
  private karaoke(painter: Painter): void {
    const { items } = this.model;
    const { body, px, t } = this;
    const now = itemAt(items, t);
    const item = now >= 0 ? items[now] : null;
    const gap = item?.kind === "gap" ? item : null;
    const slot = Math.max(px * 1.18, Math.min(px * 2.5, body.height * 0.4));
    const middle = lean(body.y + slot * 1.1, body.height - slot * 2.2, 0, body.alignY);
    this.middle = middle;
    const put = this.put;
    if (!item || gap) {
      const next = lineFrom(items, now + 1);
      // The last lines go, and the next ones are there in time to take a breath.
      const start = next >= 0 ? items[next].start : Infinity;
      const coming = ramp(t - start + 3.4, 0.6);
      if (gap) {
        let last = now - 1;
        const leaving = 1 - ramp(t - gap.start - 0.6, 0.6);
        if (last >= 0) put(painter, last, leaving, this.lightOf(last));
        // Lines that wait in the other place stay when they come soon enough.
        last = next;
        if (coming < 1 && last >= 0) put(painter, last, leaving, 0);
        // The dots make room for the lines and go on counting above them.
        const upper = next < 0 ? -1 : items[next].line % 2 === 0 ? next : lineFrom(items, next + 1);
        const above = coming > 0 && upper >= 0 ? this.wordsOf(items[upper], upper, 2).height + px * 0.95 : 0;
        this.dots(painter, gap, lean(body.x, body.width, 0, body.alignX), middle - above * settle(coming), body.alignX, this.quiet(gap));
      }
      if (next < 0) return;
      put(painter, next, coming, 0);
      put(painter, lineFrom(items, next + 1), coming, 0);
      return;
    }
    const next = lineFrom(items, now + 1);
    const change = ramp(t - item.start - 0.34, 0.35);
    // The line before, still in the place where the one after this will stand.
    let before = now - 1;
    if (before >= 0 && items[before].kind === "gap") before = -1;
    put(painter, before, 1 - ramp(t - item.start - 0.08, 0.28), this.lightOf(before < 0 ? now : before));
    if (next >= 0 && next === now + 1) put(painter, next, before < 0 ? 1 : change, 0);
    else if (next >= 0) put(painter, next, before < 0 ? ramp(3.4 - (items[next].start - t), 0.6) : Math.min(change, 1), 0);
    put(painter, now, 1, Math.max(this.lightOf(now), ramp(t - item.start + 0.08, 0.2)));
  }

  private middle = 0;
  /** One of karaoke's two places (a bound method: nothing is made per frame). */
  private readonly put = (painter: Painter, index: number, alpha: number, light: number): void => {
    if (index < 0 || alpha <= 0) return;
    const { items } = this.model;
    const { px, middle } = this;
    const own = items[index];
    const words = this.wordsOf(own, index, 2);
    const y = own.line % 2 === 0 ? middle - px * 0.22 - words.height : middle + px * 0.22;
    this.line(painter, own, words, this.x(words), y, alpha, light);
  };

  /** The current line alone. */
  private one(painter: Painter, rises: number, fills: boolean): void {
    const { items } = this.model;
    const { body, t, px } = this;
    const now = itemAt(items, t + 0.12);
    const quick = rises > 0 ? 0.32 : 0.14;
    const plate = this.env.params.num("plate");
    for (let i = Math.max(0, now - 1); i <= now; i += 1) {
      const item = items[i];
      const next = items[i + 1];
      if (item.kind === "gap") {
        if (fills) this.dots(painter, item, lean(body.x, body.width, 0, body.alignX), lean(body.y + px, body.height - px * 2, 0, body.alignY), body.alignX, this.quiet(item));
        continue;
      }
      const until = next ? next.start - 0.12 + (next.kind === "gap" ? 0.9 : 0) : item.end + 1.2;
      const into = ramp(t - item.start + 0.12, quick);
      const out = ramp(t - until, quick);
      const alpha = into * (1 - out);
      if (alpha <= 0) continue;
      const words = this.wordsOf(item, i, 3);
      const y = lean(body.y, body.height, words.height, body.alignY) + ((1 - settle(into)) - out) * rises * px;
      const x = this.x(words);
      if (plate > 0) painter.panel(x - px * 0.45, y - px * 0.18, words.width + px * 0.9, words.height + px * 0.36, px * 0.3, this.env.palette.background, plate * alpha);
      this.line(painter, item, words, x, y, alpha, 1, !fills);
    }
  }

  private float(painter: Painter): void {
    const { items } = this.model;
    const { body, px, t, time, motion, style, at } = this;
    const now = itemAt(items, t);
    for (let i = Math.max(0, now - 4); i <= now; i += 1) {
      const item = items[i];
      if (item.kind === "gap") {
        this.dots(painter, item, lean(body.x, body.width, 0, body.alignX), body.y + body.height * 0.72, body.alignX, this.quiet(item));
        continue;
      }
      const age = Math.max(0, at - i);
      const into = ramp(t - item.start + 0.05, 0.5);
      // After the last line, and in a pause, what is left drifts on.
      const over = Math.max(0, t - item.end - 2) * 0.12;
      const alpha = into * Math.max(0, 1 - (age + over) / 3.3) ** 1.2;
      if (alpha <= 0.01) continue;
      const words = this.wordsOf(item, i, 2);
      const side = Math.sin(i * 2.4 + this.env.seed * 6) * 0.5;
      const room = Math.max(0, body.width - words.width);
      const x = body.x + room * (0.5 + side * 0.75) + Math.sin(time * 0.35 + i * 1.7) * px * 0.22 * motion;
      const y = body.y + body.height * 0.7 - words.height / 2 + this.distance(i, 2) - (over * 1.75 - (1 - settle(into)) * 0.4) * px + Math.sin(time * 0.5 + i) * px * 0.08 * motion;
      style.scale = 1 - 0.07 * age;
      style.blur = Math.max(0, age - 0.4) * px * 0.028;
      this.line(painter, item, words, x, y, alpha, Math.max(this.lightOf(i), 0.35));
    }
    style.scale = 1;
    style.blur = 0;
  }

  /** The line as a block: every row as wide as the others, so short ones become huge. */
  private big(painter: Painter): void {
    const { items } = this.model;
    const { body, t, px, style } = this;
    const now = itemAt(items, t + 0.1);
    for (let i = Math.max(0, now - 1); i <= now; i += 1) {
      const item = items[i];
      const next = items[i + 1];
      if (item.kind === "gap") {
        this.dots(painter, item, lean(body.x, body.width, 0, body.alignX), lean(body.y + px, body.height - px * 2, 0, body.alignY), body.alignX, this.quiet(item));
        continue;
      }
      const until = next ? next.start - 0.1 + (next.kind === "gap" ? 0.9 : 0) : item.end + 1.2;
      const into = ramp(t - item.start + 0.1, 0.22);
      const out = ramp(t - until, 0.2);
      const alpha = into * (1 - out);
      if (alpha <= 0) continue;
      const rows = this.poster(item, i);
      let height = 0;
      for (const row of rows) height += row.words.height;
      let y = lean(body.y, body.height, height, body.alignY);
      for (const { words, first, order } of rows) {
        const x = this.x(words);
        style.color = this.dimmed;
        if (!item.words.length) {
          // Row after row as a way of coming in; nothing here says when each is sung.
          const k = ramp(t - item.start + 0.1 - order * 0.07, 0.3);
          style.color = this.lit;
          style.alpha = alpha * k;
          style.glow = this.env.params.num("glow");
          painter.text(words, x, y + (1 - settle(k)) * words.look.size * 0.18, style);
          style.glow = 0;
        } else {
          for (let w = 0; w < words.pieces.length; w += 1) {
            const word = item.words[first + w];
            const k = ramp(t - word.start + 0.03, 0.16);
            style.alpha = alpha * (0.45 + 0.55 * k);
            style.glow = this.env.params.num("glow") * k;
            for (const piece of words.pieces[w]) painter.piece(words, piece, x, y, style, this.lit, k >= 1 ? 1 : k, (settle(k) - 1) * words.look.size * 0.07 * this.motion);
          }
          style.glow = 0;
        }
        y += words.height;
      }
    }
  }

  private readonly posters = new Map<Item, Row[]>();

  private poster(item: Item, index: number): Row[] {
    const known = this.posters.get(item);
    let whole = known !== undefined;
    for (let r = 0; whole && r < known!.length; r += 1) whole = this.got(known![r].key) === known![r].words;
    if (whole) return known!;
    const { body } = this;
    // It may break only where words begin, or a word would light up in two rows.
    const parts = item.words.length ? item.words.map((w) => item.text.slice(w.from, w.to)) : breakable(item.text);
    const ranges = posterRows(parts);
    const wide = Math.min(body.width, body.height * 1.7);
    const most = this.px * 3.4;
    const sizes = ranges.map(({ from, to }) => Math.min(most, (wide / Math.max(0.1, widthOf(item.text.slice(from, to).trim(), this.look(100)))) * 100 * 0.995));
    const tall = sizes.reduce((sum, s) => sum + s * 1.02, 0);
    const shrink = Math.min(1, body.height / tall);
    let first = 0;
    const rows = ranges.map(({ from, to }, r) => {
      const inside = item.words.filter((w) => w.from >= from && w.from < to);
      const key = `${index}/${r}`;
      const words = this.got(key) ?? this.store(key, new Words(item.text.slice(from, to), this.look(sizes[r] * shrink, undefined, 1.02), wide * 1.05, 1, inside.map((w) => ({ from: w.from - from, to: w.to - from }))));
      const row = { key, words, first, order: r };
      first += inside.length;
      return row;
    });
    if (this.posters.size > 6) this.posters.clear();
    this.posters.set(item, rows);
    return rows;
  }

  // Without timing ---------------------------------------------------------------------------------------------------

  private drawPages(painter: Painter): void {
    const { body, style, small, pages } = this;
    const key = this.pageKeys[this.page * 2];
    let head = this.got(key);
    if (!head) {
      const label = pages.length > 1 ? `No timing for these lyrics · page ${this.page + 1} of ${pages.length}` : "No timing for these lyrics";
      head = this.store(key, new Words(label, { ...this.look(small, 500), spacing: 0 }, body.width, 1));
    }
    style.color = this.soft.rgba;
    style.alpha = 0.6;
    painter.text(head, this.x(head), body.y, style);
    if (this.pageWay < 1) this.show(painter, this.pageBefore, 1 - ease(this.pageWay * 2));
    this.show(painter, this.page, ease(this.pageWay * 2 - 1));
  }

  private show(painter: Painter, page: number, alpha: number): void {
    const { body, style, small, pages } = this;
    if (page < 0 || page >= pages.length || alpha <= 0) return;
    const key = this.pageKeys[page * 2 + 1];
    const words = this.got(key) ?? this.store(key, new Words(pages[page], { ...this.look(this.pagePx, 500, 1.45), spacing: 0 }, body.width, 99));
    style.alpha = alpha * 0.92;
    const top = body.y + small * 3;
    painter.text(words, this.x(words), lean(top, body.height - small * 3, words.height, body.alignY), style);
  }

  private title(painter: Painter): void {
    const { track } = this.media!;
    if (!track) return;
    const { body, px, style } = this;
    const title = this.got("title") ?? this.store("title", new Words(track.title, this.look(px), body.width, 2));
    const artist = this.got("artist") ?? this.store("artist", new Words(track.artist, this.look(px * 0.5, 500), body.width, 1));
    const y = lean(body.y, body.height, title.height + artist.height + px * 0.15, body.alignY);
    style.color = this.soft.rgba;
    style.alpha = 1;
    painter.text(title, this.x(title), y, style);
    style.alpha = 0.75;
    painter.text(artist, this.x(artist), y + title.height + px * 0.15, style);
  }

  private note(painter: Painter): void {
    const text = this.noteLine;
    if (!text) return;
    const { region, small, style } = this;
    const words = this.got("note") ?? this.store("note", new Words(text, { ...this.look(small, 500), spacing: 0, family: this.media!.fonts.body }, region.width, 1));
    style.color = this.soft.rgba;
    style.alpha = 0.55;
    painter.text(words, this.x(words), region.y + region.height - words.height, style);
  }

  dispose(): void {
    for (const words of this.kept.values()) words.dispose(null);
    this.kept.clear();
    this.posters.clear();
  }
}

export const create: LayerModule["create"] = (env) => paintedLayer(env, new Lyrics(env as unknown as LayerEnv<P>));
