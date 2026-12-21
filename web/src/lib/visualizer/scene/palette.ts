/**
 * The colors of a picture: 2–6 of them, a background and a text color, from the preset, the cover, the theme …
 * `resolvePalette` picks them (pure, from data the app hands in; nothing is fetched here), `PaletteState` moves them:
 * it glides to new colors, turns the palette, and answers what "palette:2" or a place on the gradient looks like now.
 */
import { contrast, fromOklab, luminance, normalizeHex, oklch, parseHex, readableOn, toHex, toOklab, type Rgba } from "./color";
import type { GradientStop } from "./schema";
import type { PaletteSpec } from "./types";

export const PALETTE_SOURCES = [
  { id: "preset", label: "Colors of the preset" },
  { id: "artwork", label: "The cover" },
  { id: "playlist", label: "The playlist’s or collection’s cover" },
  { id: "theme", label: "The theme" },
  { id: "genre", label: "The genre" },
  { id: "time", label: "The time of day" },
  { id: "procedural", label: "Made for each song" },
  { id: "custom", label: "Colors of your own" },
] as const;

export const PALETTE_BEHAVIORS = [
  { id: "fixed", label: "Stay" },
  { id: "rotate", label: "Turn slowly" },
  { id: "beat", label: "Move on with the beat" },
] as const;

export const DEFAULT_PALETTE: PaletteSpec = {
  source: "preset",
  colors: ["#4cc9f0", "#4361ee", "#9b5de5", "#f15bb5"],
  background: "#07080d",
  text: "#f4f5fb",
  behavior: "fixed",
  speed: 0.3,
  shift: 0,
  monochrome: false,
  contrast: "normal",
};

/** What the app knows; everything is optional. */
export interface PaletteInputs {
  /** The cover's stored colors, most important first. */
  artwork?: string[] | null;
  playlist?: string[] | null;
  genre?: string[] | null;
  theme?: { colors: string[]; background: string; text: string } | null;
  /** For "procedural": the same text always gives the same colors (a track id). */
  seed?: string | null;
  /** 0–24, for "time". */
  hour?: number;
}

export interface ResolvedPalette {
  colors: string[];
  background: string;
  text: string;
  /** What they really come from: "preset" when the wanted source had nothing. */
  source: string;
}

/** Cover colors can be dull, dark or all alike: makes them usable as light on a dark ground, keeping their hues. */
export function enliven(colors: readonly string[]): string[] {
  const seen: { L: number; C: number; h: number }[] = [];
  const lab = [0, 0, 0];
  const rgb: [number, number, number, number] = [0, 0, 0, 1];
  for (const raw of colors.slice(0, 8)) {
    const hex = normalizeHex(raw);
    if (!hex) continue;
    parseHex(hex, rgb);
    toOklab(rgb[0], rgb[1], rgb[2], lab);
    const C = Math.hypot(lab[1], lab[2]);
    const h = (Math.atan2(lab[2], lab[1]) * 180) / Math.PI;
    const L = Math.max(0.55, Math.min(0.86, 0.35 + lab[0] * 0.6));
    // Greys stay grey (a black and white cover must not turn pink); faint colors become a little stronger.
    const chroma = C < 0.02 ? C : Math.max(0.07, Math.min(0.2, C * 1.25));
    if (seen.some((s) => Math.abs(s.L - L) < 0.05 && Math.hypot(s.C * Math.cos((s.h * Math.PI) / 180) - chroma * Math.cos((h * Math.PI) / 180), s.C * Math.sin((s.h * Math.PI) / 180) - chroma * Math.sin((h * Math.PI) / 180)) < 0.035)) continue;
    seen.push({ L, C: chroma, h });
  }
  if (!seen.length) return [];
  // One or two colors: add neighbors, or the picture is flat.
  for (let i = 0; seen.length < 3; i += 1) {
    const from = seen[i % seen.length];
    seen.push({ L: Math.max(0.5, Math.min(0.88, from.L + (i % 2 ? -0.14 : 0.12))), C: from.C, h: from.h + (i % 2 ? -28 : 28) });
  }
  return seen.slice(0, 6).map((s) => oklch(s.L, s.C, s.h));
}

/** A dark ground with a hint of the first color. */
function groundFor(color: string): string {
  const rgb: [number, number, number, number] = [0, 0, 0, 1];
  const lab = [0, 0, 0];
  parseHex(color, rgb);
  toOklab(rgb[0], rgb[1], rgb[2], lab);
  const out = [0, 0, 0];
  fromOklab(0.13, lab[1] * 0.18, lab[2] * 0.18, out);
  return toHex(out);
}

function hash(text: string): number {
  let h = 2166136261;
  for (let i = 0; i < text.length; i += 1) h = Math.imul(h ^ text.charCodeAt(i), 16777619);
  return (h >>> 0) / 4294967296;
}

/** Four related colors from a text: one hue, its neighbors and a counterpoint. */
export function proceduralColors(seed: string): string[] {
  const hue = hash(seed) * 360;
  const spread = 24 + hash(`${seed}/spread`) * 40;
  const turn = hash(`${seed}/turn`) < 0.5 ? 1 : -1;
  return [oklch(0.72, 0.15, hue), oklch(0.6, 0.17, hue + turn * spread), oklch(0.78, 0.12, hue + turn * spread * 2), oklch(0.82, 0.13, hue + 180 - turn * 20)];
}

/** Warm in the morning and evening, clear at noon, deep at night. */
export function colorsOfHour(hour: number): string[] {
  const stops: { at: number; hues: [number, number, number]; L: number; C: number }[] = [
    { at: 0, hues: [275, 300, 235], L: 0.55, C: 0.12 },
    { at: 6, hues: [35, 70, 330], L: 0.74, C: 0.13 },
    { at: 12, hues: [220, 190, 95], L: 0.78, C: 0.12 },
    { at: 18, hues: [45, 15, 330], L: 0.7, C: 0.16 },
    { at: 24, hues: [275, 300, 235], L: 0.55, C: 0.12 },
  ];
  const h = ((hour % 24) + 24) % 24;
  let i = 0;
  while (i < stops.length - 2 && h >= stops[i + 1].at) i += 1;
  const a = stops[i];
  const b = stops[i + 1];
  const t = (h - a.at) / (b.at - a.at);
  return a.hues.map((hue, k) => {
    const way = ((b.hues[k] - hue + 540) % 360) - 180;
    return oklch(a.L + (b.L - a.L) * t, a.C + (b.C - a.C) * t, hue + way * t);
  });
}

/** Picks the colors for a preset (or for the person's own palette, which has the same shape). */
export function resolvePalette(spec: PaletteSpec, inputs: PaletteInputs = {}): ResolvedPalette {
  let colors: string[] = spec.colors;
  let { background, text } = spec;
  let source = "preset";
  const take = (list: string[] | null | undefined, id: string) => {
    if (!list?.length) return;
    colors = list;
    source = id;
  };
  switch (spec.source) {
    case "artwork":
      take(enliven(inputs.artwork ?? []), "artwork");
      break;
    case "playlist":
      take(enliven(inputs.playlist ?? inputs.artwork ?? []), inputs.playlist?.length ? "playlist" : "artwork");
      break;
    case "genre":
      take(inputs.genre, "genre");
      break;
    case "time":
      if (inputs.hour !== undefined) take(colorsOfHour(inputs.hour), "time");
      break;
    case "procedural":
      if (inputs.seed) take(proceduralColors(inputs.seed), "procedural");
      break;
    case "theme":
      if (inputs.theme?.colors.length) {
        ({ background, text } = inputs.theme);
        take(inputs.theme.colors, "theme");
      }
      break;
    case "custom":
      source = "custom";
      break;
  }
  if (source !== "preset" && source !== "theme" && source !== "custom") background = groundFor(colors[0]);
  colors = colors.map((c) => normalizeHex(c)?.slice(0, 7) ?? "#ffffff").slice(0, 6);
  if (colors.length < 2) colors = [colors[0], colors[0]];
  if (spec.monochrome) colors = oneHue(colors);
  background = normalizeHex(background) ?? "#000000";
  if (spec.contrast === "high") ({ colors, background } = farApart(colors, background));
  const ground: [number, number, number, number] = [0, 0, 0, 1];
  const ink: [number, number, number, number] = [0, 0, 0, 1];
  parseHex(background, ground);
  parseHex(normalizeHex(text) ?? "#ffffff", ink);
  return { colors, background, text: toHex(readableOn(ink, ground, spec.contrast === "high" ? 7 : 4.5)), source };
}

function oneHue(colors: string[]): string[] {
  const rgb: [number, number, number, number] = [0, 0, 0, 1];
  const lab = [0, 0, 0];
  parseHex(colors[0], rgb);
  toOklab(rgb[0], rgb[1], rgb[2], lab);
  const C = Math.hypot(lab[1], lab[2]);
  const h = (Math.atan2(lab[2], lab[1]) * 180) / Math.PI;
  const n = colors.length;
  return colors.map((_, i) => oklch(0.9 - (0.48 * i) / Math.max(1, n - 1), Math.min(0.17, C * (0.55 + (0.7 * i) / n)), h));
}

/** High contrast: black (or white) ground, colors that keep at least 4.5:1 to it and differ in lightness. */
function farApart(colors: string[], background: string): { colors: string[]; background: string } {
  const rgb: [number, number, number, number] = [0, 0, 0, 1];
  parseHex(background, rgb);
  const dark = luminance(rgb) < 0.5;
  const ground: [number, number, number] = dark ? [0, 0, 0] : [1, 1, 1];
  const out = colors.map((hex, i) => {
    parseHex(hex, rgb);
    const lab = [0, 0, 0];
    toOklab(rgb[0], rgb[1], rgb[2], lab);
    const L = dark ? 0.95 - 0.07 * (i % 4) : 0.2 + 0.08 * (i % 4);
    const c = [0, 0, 0];
    fromOklab(L, lab[1], lab[2], c);
    return toHex(contrast(c, ground) >= 4.5 ? c : readableOn(c, ground, 4.5));
  });
  return { colors: out, background: dark ? "#000000" : "#ffffff" };
}

// ---------------------------------------------------------------------------------------------------------------------

interface Colors {
  count: number;
  /** OKLab, six at most. */
  lab: Float32Array;
  background: Float32Array;
  text: Float32Array;
}

function emptyColors(): Colors {
  return { count: 2, lab: new Float32Array(18), background: new Float32Array(4), text: new Float32Array(4) };
}

const LUT_SIZE = 256;
const smooth = (t: number) => t * t * (3 - 2 * t);

export class PaletteState {
  /** Goes up whenever any color looks different from before. */
  version = 0;
  /** Turns, 0–1 (added to every place in the palette). */
  turn = 0;
  /** Colors in the palette (2–6). */
  count = 2;
  readonly background = new Float32Array(4);
  readonly text = new Float32Array(4);
  private from = emptyColors();
  private to = emptyColors();
  private way = 1;
  private seconds = 1.2;
  private turnGoal = 0;
  private drift = 0;
  private lastShift = 0;
  private started = false;
  private readonly labA = new Float32Array(3);
  private readonly labB = new Float32Array(3);
  private readonly table = new Uint8Array(LUT_SIZE * 4);
  private tableTone = -1;
  /** Like `version`, but not for turns: the table doesn't contain them. */
  private tone = 0;

  /** New colors; the picture glides to them in `seconds` (0 = at once). */
  set(next: ResolvedPalette, seconds = 1.2): void {
    const goal = emptyColors();
    goal.count = Math.max(2, Math.min(6, next.colors.length));
    const c = new Float32Array(4);
    for (let i = 0; i < goal.count; i += 1) {
      parseHex(normalizeHex(next.colors[i]) ?? "#ffffff", c);
      toOklab(c[0], c[1], c[2], goal.lab, i * 3);
    }
    parseHex(normalizeHex(next.background) ?? "#000000", goal.background);
    parseHex(normalizeHex(next.text) ?? "#ffffff", goal.text);
    // A change in the middle of a change starts from what is on screen, not from the old colors.
    this.from = this.way < 1 ? this.shown() : this.to;
    this.to = goal;
    this.count = goal.count;
    this.seconds = seconds;
    this.way = this.started && seconds > 0 ? 0 : 1;
    this.started = true;
    this.version += 1;
    this.tone += 1;
    this.mixGround();
  }

  private shown(): Colors {
    const mixed = emptyColors();
    mixed.count = this.to.count;
    for (let i = 0; i < mixed.count; i += 1) {
      this.lab(i / mixed.count, this.labA);
      mixed.lab.set(this.labA, i * 3);
    }
    mixed.background.set(this.background);
    mixed.text.set(this.text);
    return mixed;
  }

  /** Moves colors for a frame. `shift` 0–1 comes from the scene (and mappings), `speed` 0–1. */
  update(dt: number, behavior: string, shift: number, speed: number, beat: boolean): void {
    let changed = false;
    if (this.way < 1) {
      this.way = Math.min(1, this.way + dt / Math.max(0.05, this.seconds));
      this.mixGround();
      this.tone += 1;
      changed = true;
    }
    if (behavior === "rotate") this.drift += (dt * speed * 6) / 60;
    else if (behavior === "beat" && beat) this.turnGoal += Math.max(0.05, speed) / this.count;
    if (Math.abs(this.turnGoal - this.drift) > 1e-4 && behavior === "beat") this.drift += (this.turnGoal - this.drift) * (1 - Math.exp(-dt / 0.25));
    const turn = this.drift + shift;
    if (Math.abs(turn - this.lastShift) > 1e-4) {
      this.lastShift = turn;
      this.turn = turn - Math.floor(turn);
      changed = true;
    }
    if (changed) this.version += 1;
  }

  /** Still on its way to new colors. */
  get gliding(): boolean {
    return this.way < 1;
  }

  private mixGround(): void {
    const t = smooth(this.way);
    for (let i = 0; i < 4; i += 1) {
      this.background[i] = this.from.background[i] + (this.to.background[i] - this.from.background[i]) * t;
      this.text[i] = this.from.text[i] + (this.to.text[i] - this.from.text[i]) * t;
    }
  }

  /** OKLab at a place on the closed ring of colors, without the turn. */
  private lab(t: number, out: Float32Array): void {
    ring(this.to, t, out);
    if (this.way >= 1) return;
    ring(this.from, t, this.labB);
    const k = smooth(this.way);
    for (let i = 0; i < 3; i += 1) out[i] = this.labB[i] + (out[i] - this.labB[i]) * k;
  }

  /** The palette as a closed ring: 0 is the first color, 1 the first again. */
  ring(t: number, out: Rgba): Rgba {
    this.lab(t + this.turn, this.labA);
    fromOklab(this.labA[0], this.labA[1], this.labA[2], out as Float32Array);
    out[3] = 1;
    return out;
  }

  /** From the first color (0) to the last (1), clamped. */
  ramp(t: number, out: Rgba): Rgba {
    const x = t > 0 ? (t < 1 ? t : 1) : 0;
    return this.ring((x * (this.count - 1)) / this.count, out);
  }

  /** What a color parameter means right now. */
  resolve(ref: string, out: Rgba): Rgba {
    if (ref.charCodeAt(0) === 35) return parseHex(ref, out);
    if (ref === "transparent") {
      out[0] = out[1] = out[2] = out[3] = 0;
      return out;
    }
    const place = ref.slice(8);
    if (place === "bg" || place === "text") {
      const from = place === "bg" ? this.background : this.text;
      for (let i = 0; i < 4; i += 1) out[i] = from[i];
      return out;
    }
    return this.ring((Number(place) % this.count) / this.count, out);
  }

  /** Goes up when `lut()` changes. */
  get lutVersion(): number {
    return this.tone;
  }

  /** The ring as 256 RGBA8 texels, without the turn (shaders add it: `palette(t)`). */
  lut(): Uint8Array {
    if (this.tableTone === this.tone) return this.table;
    this.tableTone = this.tone;
    const rgb = this.labB;
    for (let i = 0; i < LUT_SIZE; i += 1) {
      this.lab(i / LUT_SIZE, this.labA);
      fromOklab(this.labA[0], this.labA[1], this.labA[2], rgb);
      this.table[i * 4] = rgb[0] * 255 + 0.5;
      this.table[i * 4 + 1] = rgb[1] * 255 + 0.5;
      this.table[i * 4 + 2] = rgb[2] * 255 + 0.5;
      this.table[i * 4 + 3] = 255;
    }
    return this.table;
  }
}

function ring(colors: Colors, t: number, out: Float32Array): void {
  const at = (t - Math.floor(t)) * colors.count;
  const i = Math.floor(at) % colors.count;
  const j = (i + 1) % colors.count;
  const f = at - Math.floor(at);
  for (let k = 0; k < 3; k += 1) out[k] = colors.lab[i * 3 + k] + (colors.lab[j * 3 + k] - colors.lab[i * 3 + k]) * f;
}

/** A gradient parameter, resolved against the palette and drawn into 256 texels. */
export class GradientTable {
  readonly data = new Uint8Array(LUT_SIZE * 4);
  version = 0;
  private stops: GradientStop[] | null = null;
  private paletteVersion = -1;
  private readonly texts: string[] = [];
  private textsVersion = -1;

  refresh(stops: GradientStop[], palette: PaletteState): this {
    const fixed = this.stops === stops && !stops.some((s) => s.color.startsWith("palette"));
    if (this.stops === stops && (fixed || this.paletteVersion === palette.version)) return this;
    this.stops = stops;
    this.paletteVersion = palette.version;
    this.version += 1;
    const labs = new Float32Array(stops.length * 4);
    const rgba = new Float32Array(4);
    const lab = new Float32Array(3);
    stops.forEach((stop, i) => {
      palette.resolve(stop.color, rgba);
      toOklab(rgba[0], rgba[1], rgba[2], lab);
      labs.set(lab, i * 4);
      labs[i * 4 + 3] = rgba[3];
    });
    let s = 0;
    for (let i = 0; i < LUT_SIZE; i += 1) {
      const t = i / (LUT_SIZE - 1);
      while (s < stops.length - 1 && t > stops[s + 1].at) s += 1;
      const a = stops[s];
      const b = stops[Math.min(stops.length - 1, s + 1)];
      const f = b.at > a.at ? Math.max(0, Math.min(1, (t - a.at) / (b.at - a.at))) : t >= b.at ? 1 : 0;
      const p = s * 4;
      const q = Math.min(stops.length - 1, s + 1) * 4;
      fromOklab(labs[p] + (labs[q] - labs[p]) * f, labs[p + 1] + (labs[q + 1] - labs[p + 1]) * f, labs[p + 2] + (labs[q + 2] - labs[p + 2]) * f, lab);
      this.data[i * 4] = lab[0] * 255 + 0.5;
      this.data[i * 4 + 1] = lab[1] * 255 + 0.5;
      this.data[i * 4 + 2] = lab[2] * 255 + 0.5;
      this.data[i * 4 + 3] = (labs[p + 3] + (labs[q + 3] - labs[p + 3]) * f) * 255 + 0.5;
    }
    return this;
  }

  at(t: number, out: Rgba): Rgba {
    const i = Math.max(0, Math.min(LUT_SIZE - 1, Math.round(t * (LUT_SIZE - 1)))) * 4;
    out[0] = this.data[i] / 255;
    out[1] = this.data[i + 1] / 255;
    out[2] = this.data[i + 2] / 255;
    out[3] = this.data[i + 3] / 255;
    return out;
  }

  /** The same for Canvas 2D. Each text is made once, so a loop over many bars allocates nothing. */
  css(t: number): string {
    const { data, texts } = this;
    if (this.textsVersion !== this.version) {
      this.textsVersion = this.version;
      texts.length = 0;
    }
    const i = Math.max(0, Math.min(LUT_SIZE - 1, Math.round(t * (LUT_SIZE - 1))));
    const known = texts[i];
    if (known !== undefined) return known;
    const p = i * 4;
    return (texts[i] = `rgba(${data[p]},${data[p + 1]},${data[p + 2]},${(data[p + 3] / 255).toFixed(3)})`);
  }
}
