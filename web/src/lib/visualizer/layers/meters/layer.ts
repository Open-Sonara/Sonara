import type { LayerEnv, LayerInstance, LayerModule, Size, UpdateContext } from "../../render/types";
import { readableOn } from "../../scene/color";
import { drawFace, drawGlass, drawNeedle, placeFaces, type Box, type FaceLook } from "./face";
import { Ballistics, deflection, Levels, onScale, PeakHold, SCALES, SILENT_DB, SongLevel, toDb, type Scale } from "./model";
import type { PARAMS } from "./spec";

type P = typeof PARAMS;

/** One bar of a meter: where it is, and where its scale is written. */
interface Track extends Box {
  name: string;
}

const canvas = (): HTMLCanvasElement => document.createElement("canvas");
const KINDS = ["needle", "bar", "peaks", "loudness", "correlation", "balance"];
const NUMBERS = ["thickness", "blocks", "unlit", "lamp", "reference"] as const;
const SWITCHES = ["upright", "labels", "auto"] as const;
const COLORS = ["face", "ink", "zone", "frame", "needle"] as const;

class Meters implements LayerInstance {
  dirty = true;
  private readonly levels = new Levels();
  private readonly needles = [new Ballistics(), new Ballistics(), new Ballistics()] as const;
  private readonly peaks = [new PeakHold(), new PeakHold(), new PeakHold()] as const;
  private readonly song = new SongLevel();
  private loudness: number | null = null;
  /** Where the marker of the meters with a middle is, −1…1. */
  private side = 0;
  private readonly drawn = new Float32Array(8).fill(NaN);
  private readonly signature = new Float64Array(40).fill(NaN);
  private at = 0;
  private changed = false;
  private needleCss = "";
  private readonly needleFor = new Float32Array(8).fill(NaN);

  // What stands still, drawn when something about it changes
  private back: HTMLCanvasElement | null = null;
  private front: HTMLCanvasElement | null = null;
  /** Counts the drawings of what stands still. */
  private key = 0;
  private restale = true;
  private places: Box[] = [];
  private tracks: Track[] = [];
  private lit: CanvasGradient | null = null;
  private litKey = -1;
  private digits = "";
  private digitsAge = 1;

  constructor(private readonly env: LayerEnv<P>) {}

  update(ctx: UpdateContext): void {
    const { params } = this.env;
    const { levels, drawn } = this;
    const { dt } = ctx;
    levels.read(ctx.frame, dt);
    const reference = params.bool("auto") ? this.song.step(toDb(levels.rms[2] * Math.SQRT2), dt) : params.num("reference");
    const fall = params.num("fall");
    const hold = params.num("hold");
    for (let i = 0; i < 3; i += 1) {
      this.needles[i].step(deflection(toDb(levels.rms[i] * Math.SQRT2) - reference), dt);
      this.peaks[i].step(toDb(levels.peak[i]), dt, fall, hold);
    }
    const goal = params.str("kind") === "balance" ? levels.balance : levels.correlation;
    this.side += (goal - this.side) * (1 - Math.exp(-dt / 0.12));
    const { loudness } = ctx.frame;
    this.loudness = loudness === null || this.loudness === null ? loudness : this.loudness + (loudness - this.loudness) * (1 - Math.exp(-dt / 0.2));
    this.digitsAge += dt;
    // Nothing is drawn while nothing moves: a tenth of a pixel at most.
    if (this.stale(ctx.size.width, ctx.size.height)) this.restale = true;
    let moved = this.back === null || this.restale;
    for (let i = 0; i < 8; i += 1) {
      const value = i < 3 ? this.needles[i].value : i < 6 ? this.peaks[i - 3].value / 54 + this.peaks[i - 3].held / 540 : i === 6 ? this.side : (this.loudness ?? -99) / 40;
      if (Math.abs(value - drawn[i]) > 1e-4 || drawn[i] !== drawn[i]) {
        drawn[i] = value;
        moved = true;
      }
    }
    this.dirty = moved;
  }

  private look(name: string): FaceLook {
    const { params, media } = this.env;
    const numbers = params.bool("labels") && !params.bool("auto");
    return {
      face: params.color("face"),
      ink: params.color("ink"),
      needle: params.color("needle"),
      zone: params.color("zone"),
      frame: params.color("frame"),
      lamp: params.num("lamp"),
      numbers,
      name: params.bool("labels") ? name : "",
      note: numbers ? `0 VU = ${params.num("reference") < 0 ? "−" : ""}${Math.abs(Math.round(params.num("reference") * 10) / 10)} dBFS` : "",
      fonts: media.fonts,
    };
  }

  private names(): readonly string[] {
    return this.env.params.str("channels") === "mix" ? [""] : ["Left", "Right"];
  }

  /** Whether what stands still has to be drawn again: compared as numbers, so that asking costs nothing. */
  private stale(width: number, height: number): boolean {
    const { params, palette } = this.env;
    this.at = 0;
    this.changed = false;
    this.see(width);
    this.see(height);
    // Indexed loops: no iterator objects in each frame.
    for (let i = 0; i < NUMBERS.length; i += 1) this.see(params.num(NUMBERS[i]));
    for (let i = 0; i < SWITCHES.length; i += 1) this.see(params.bool(SWITCHES[i]) ? 1 : 0);
    this.see(KINDS.indexOf(params.str("kind")));
    this.see(params.str("channels") === "mix" ? 1 : 0);
    this.see(params.gradient("colors").version);
    this.see(palette.version);
    for (let k = 0; k < COLORS.length; k += 1) {
      const c = params.color(COLORS[k]);
      for (let i = 0; i < 4; i += 1) this.see(c[i]);
    }
    return this.changed;
  }

  private see(value: number): void {
    if (this.signature[this.at] !== value) this.changed = true;
    this.signature[this.at++] = value;
  }

  /** Draws what stands still, when it has changed. */
  private prepare(size: Size): void {
    if (this.back && !this.restale) return;
    this.restale = false;
    this.key += 1;
    this.back ??= canvas();
    this.front ??= canvas();
    for (const c of [this.back, this.front]) {
      c.width = size.width;
      c.height = size.height;
    }
    const back = this.back.getContext("2d");
    const front = this.front.getContext("2d");
    if (!back || !front) return;
    const names = this.names();
    if (this.env.params.str("kind") === "needle") {
      this.places = placeFaces(names.length, size.width, size.height);
      this.places.forEach((box, i) => {
        const look = this.look(names[i]);
        drawFace(back, box, look);
        drawGlass(front, box, look);
      });
      return;
    }
    this.tracks = this.placeTracks(size);
    for (const track of this.tracks) this.drawTrack(back, track, size);
  }

  private scale(): Scale {
    return SCALES[this.env.params.str("kind") as keyof typeof SCALES] ?? SCALES.bar;
  }

  /** Thickness of a bar's writing. */
  private text(size: Size): number {
    return Math.max(9, Math.min(size.height * 0.03, size.width * 0.035));
  }

  private placeTracks(size: Size): Track[] {
    const { params } = this.env;
    const upright = params.bool("upright");
    const kind = params.str("kind");
    const names = kind === "bar" || kind === "peaks" ? this.names() : [""];
    const text = params.bool("labels") ? this.text(size) : 0;
    const long = upright ? size.height * 0.94 - text * (names[0] ? 2.4 : 1) : size.width * 0.94 - text * (names[0] ? 1.6 : 1);
    const wide = Math.max(2, params.num("thickness") * size.height);
    const gap = Math.max(2, wide * 0.28);
    const across = wide * names.length + gap * (names.length - 1);
    const first = ((upright ? size.width - text * 2.2 : size.height - text * 1.8) - across) / 2;
    return names.map((name, i) => {
      const at = first + i * (wide + gap);
      return upright ? { name: name && name[0], x: at, y: (size.height - long) / 2 - (names[0] ? text * 0.7 : 0), width: wide, height: long } : { name: name && name[0], x: (size.width - long) / 2 + (names[0] ? text * 0.8 : 0), y: at, width: long, height: wide };
    });
  }

  /** A piece of a track, `from` and `to` 0–1 along it. */
  private piece(ctx: CanvasRenderingContext2D, t: Track, from: number, to: number, blocks: number): void {
    const upright = t.height > t.width;
    const long = upright ? t.height : t.width;
    const wide = upright ? t.width : t.height;
    if (blocks === 0) {
      if (to <= from) return;
      const r = Math.min(wide / 2, long * 0.02);
      if (upright) ctx.roundRect(t.x, t.y + (1 - to) * long, wide, (to - from) * long, r);
      else ctx.roundRect(t.x + from * long, t.y, (to - from) * long, wide, r);
      return;
    }
    const step = long / blocks;
    const gap = Math.max(1, step * 0.24);
    const r = Math.min(wide, step - gap) * 0.2;
    const last = Math.min(blocks, Math.round(to * blocks));
    for (let k = Math.max(0, Math.round(from * blocks)); k < last; k += 1) {
      if (upright) ctx.roundRect(t.x, t.y + long - (k + 1) * step + gap / 2, wide, step - gap, r);
      else ctx.roundRect(t.x + k * step + gap / 2, t.y, step - gap, wide, r);
    }
  }

  /** Colors along the tracks: the gradient, then the loud end's color. */
  private style(ctx: CanvasRenderingContext2D): CanvasGradient {
    if (this.lit && this.litKey === this.key) return this.lit;
    this.litKey = this.key;
    const { params } = this.env;
    const t = this.tracks[0];
    const upright = t.height > t.width;
    const gradient = upright ? ctx.createLinearGradient(0, t.y + t.height, 0, t.y) : ctx.createLinearGradient(t.x, 0, t.x + t.width, 0);
    const { zone, middle } = this.scale();
    const colors = params.gradient("colors");
    const end = zone < 1 ? zone - 0.002 : 1;
    for (let i = 0; i <= 16; i += 1) gradient.addColorStop((i / 16) * end, colors.css(middle ? Math.abs(i / 8 - 1) : i / 16));
    if (zone < 1) {
      gradient.addColorStop(zone, params.css("zone"));
      gradient.addColorStop(1, params.css("zone"));
    }
    this.lit = gradient;
    return gradient;
  }

  private drawTrack(ctx: CanvasRenderingContext2D, track: Track, size: Size): void {
    const { params, media, palette } = this.env;
    const scale = this.scale();
    ctx.globalAlpha = params.num("unlit");
    ctx.fillStyle = this.style(ctx);
    ctx.beginPath();
    this.piece(ctx, track, 0, 1, params.num("blocks"));
    ctx.fill();
    ctx.globalAlpha = 1;
    if (!params.bool("labels")) return;
    const upright = track.height > track.width;
    const text = this.text(size);
    ctx.font = `500 ${text}px ${media.fonts.body}`;
    const rgb = palette.text;
    ctx.fillStyle = `rgba(${Math.round(rgb[0] * 255)},${Math.round(rgb[1] * 255)},${Math.round(rgb[2] * 255)},0.72)`;
    ctx.textBaseline = "middle";
    if (track.name) {
      ctx.textAlign = "center";
      if (upright) ctx.fillText(track.name, track.x + track.width / 2, track.y + track.height + text * 0.95);
      else ctx.fillText(track.name, track.x - text * 1.1, track.y + track.height / 2);
    }
    if (track !== this.tracks[this.tracks.length - 1]) return;
    // The scale stands beside the last track. With its own level per song a volume has no numbers.
    const numbers = !(params.str("kind") === "bar" && params.bool("auto"));
    for (const mark of scale.marks) {
      if (upright) {
        const y = track.y + (1 - mark.at) * track.height;
        ctx.fillRect(track.x + track.width + text * 0.35, y - 0.5, text * 0.35, 1);
        ctx.textAlign = "left";
        if (numbers) ctx.fillText(mark.text, track.x + track.width + text * 0.95, y);
      } else {
        const x = track.x + mark.at * track.width;
        ctx.fillRect(x - 0.5, track.y + track.height + text * 0.35, 1, text * 0.35);
        ctx.textAlign = "center";
        if (numbers) ctx.fillText(mark.text, x, track.y + track.height + text * 1.35);
      }
    }
    if (!scale.unit || !numbers || upright) return;
    ctx.textAlign = "right";
    ctx.globalAlpha = 0.75;
    ctx.fillText(scale.unit === "VU" ? this.look("").note || "VU" : scale.unit === "LUFS" ? "LUFS over 3 seconds, estimated" : scale.unit, track.x + track.width, track.y + track.height + text * 2.75);
    ctx.globalAlpha = 1;
  }

  draw2d(ctx: CanvasRenderingContext2D, size: Size): void {
    const { params } = this.env;
    this.prepare(size);
    if (!this.back || !this.front) return;
    const kind = params.str("kind");
    const mix = this.names().length === 1;
    ctx.drawImage(this.back, 0, 0);
    if (kind === "needle") {
      const css = this.needleColor();
      for (let i = 0; i < this.places.length; i += 1) drawNeedle(ctx, this.places[i], this.needles[mix ? 2 : i].value, css);
      ctx.drawImage(this.front, 0, 0);
      return;
    }
    const scale = this.scale();
    const blocks = params.num("blocks");
    ctx.fillStyle = this.style(ctx);
    for (let i = 0; i < this.tracks.length; i += 1) {
      const track = this.tracks[i];
      const n = mix ? 2 : i;
      ctx.beginPath();
      if (scale.middle) {
        const at = (this.side + 1) / 2;
        const thin = blocks > 0 ? 0.5 / blocks : 0.004;
        ctx.globalAlpha = 0.45;
        this.piece(ctx, track, Math.min(0.5, at), Math.max(0.5, at), blocks);
        ctx.fill();
        ctx.globalAlpha = 1;
        ctx.beginPath();
        this.piece(ctx, track, Math.max(0, at - thin), Math.min(1, at + thin), blocks);
        ctx.fill();
        continue;
      }
      const vu = this.needles[n].value;
      const peak = this.peaks[n];
      const value = kind === "bar" ? toDb(vu / deflection(0)) : kind === "peaks" ? peak.value : (this.loudness ?? SILENT_DB);
      this.piece(ctx, track, 0, onScale(value, scale), blocks);
      ctx.fill();
      if (kind === "peaks" && params.num("hold") > 0 && peak.held > scale.low) {
        const at = onScale(peak.held, scale);
        const thin = blocks > 0 ? 1 / blocks : 0.006;
        ctx.beginPath();
        this.piece(ctx, track, Math.max(0, at - thin), Math.max(thin, at), blocks);
        ctx.fill();
      }
    }
    if (kind === "loudness" && params.bool("labels")) this.writeLoudness(ctx, size);
  }

  /** The needle's color, darkened or lightened until it stands out from the face; worked out when one of them changes. */
  private needleColor(): string {
    const { params } = this.env;
    const needle = params.color("needle");
    const face = params.color("face");
    const known = this.needleFor;
    let same = this.needleCss !== "";
    for (let i = 0; i < 4; i += 1) if (known[i] !== needle[i] || known[4 + i] !== face[i]) same = false;
    if (same) return this.needleCss;
    known.set(needle, 0);
    known.set(face, 4);
    const color = readableOn(needle, face, 3);
    this.needleCss = `rgb(${Math.round(color[0] * 255)},${Math.round(color[1] * 255)},${Math.round(color[2] * 255)})`;
    return this.needleCss;
  }

  /** The number itself, four times a second: faster can't be read. */
  private writeLoudness(ctx: CanvasRenderingContext2D, size: Size): void {
    const { params, media } = this.env;
    if (this.digitsAge > 0.25) {
      this.digitsAge = 0;
      this.digits = this.loudness === null ? "–" : `${this.loudness < 0 ? "−" : ""}${Math.abs(this.loudness).toFixed(1)}`;
    }
    const track = this.tracks[0];
    const upright = track.height > track.width;
    const px = Math.min(size.height * 0.16, size.width * 0.12);
    ctx.font = `600 ${px}px ${media.fonts.display}`;
    ctx.textBaseline = "alphabetic";
    ctx.fillStyle = params.gradient("colors").css(onScale(this.loudness ?? SILENT_DB, SCALES.loudness));
    ctx.textAlign = upright ? "right" : "left";
    if (upright) ctx.fillText(this.digits, track.x - px * 0.35, track.y + track.height);
    else ctx.fillText(this.digits, track.x, track.y - px * 0.3);
  }

  dispose(): void {
    for (const c of [this.back, this.front]) if (c) c.width = c.height = 0;
    this.back = this.front = this.lit = null;
  }
}

export const create: LayerModule["create"] = (env) => new Meters(env as unknown as LayerEnv<P>);
