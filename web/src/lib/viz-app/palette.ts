/**
 * Sonara Visualizer (Phase 44): the person's palette for the engine's stage. Which colors a picture gets (the preset's,
 * the cover's, the theme's, by genre, by the hour, made for each song, their own) and what "Keep these colors" stores.
 * Pure except `coverColors` and `themeColors`, which read pixels and styles in the browser. Nothing here fetches:
 * the page asks `GET /visualizer/palette` and hands the answer in.
 * Not desktop-synced; no `next/*` imports.
 */
import { fromOklab, normalizeHex, parseHex, toHex, toOklab } from "@/lib/visualizer/scene/color";
import { genreOf } from "@/lib/visualizer/scene/genres";
import { resolvePalette, type PaletteInputs } from "@/lib/visualizer/scene/palette";
import type { PaletteSpec } from "@/lib/visualizer/scene/types";
import type { VizPalette } from "./types";

/** The stored colors of a cover, as `GET /visualizer/palette` and album details give them. */
export interface CoverColors {
  /** `none`: nothing is stored; use the preset's colors, don't invent any. */
  basis?: "artwork" | "covers" | "none" | string;
  primary: string | null;
  vivid: string | null;
  palette: string[];
}

export interface PaletteOptions {
  /** A rule's palette source for this song; it counts unless the person locked theirs. */
  rule?: VizPalette["source"] | null;
  monochrome?: boolean;
  contrast?: "normal" | "high";
}

const BEHAVIORS = ["fixed", "rotate", "beat"] as const;

/**
 * The palette for `stage.setPalette`, made of the person's settings and the preset's own; null = the preset's own
 * as it is. Call it again when the preset, the settings or a rule change.
 * With the source "preset" the preset decides everything, also how its colors move, unless the person wants them to
 * turn or go with the beat. With any other source the person's choice of movement holds ("fixed" stands still).
 */
export function personPalette(settings: VizPalette | null | undefined, preset: PaletteSpec, options: PaletteOptions = {}): PaletteSpec | null {
  const source = settings ? (settings.locked ? settings.source : (options.rule ?? settings.source)) : (options.rule ?? "preset");
  const behavior = settings && BEHAVIORS.includes(settings.behavior) ? settings.behavior : "fixed";
  // The person's look ("palette.look") counts like an option; an option given here (a rule, a page) goes first.
  const monochrome = options.monochrome ?? (settings?.look === "monochrome" ? true : undefined);
  const contrast = options.contrast ?? (settings?.look === "high_contrast" ? "high" : undefined);
  const extra = monochrome !== undefined || contrast !== undefined;
  const look = { monochrome: monochrome ?? preset.monochrome, contrast: contrast ?? preset.contrast };
  if (source === "preset") {
    if (behavior === "fixed" && !extra) return null;
    return { ...preset, ...look, behavior: behavior === "fixed" ? preset.behavior : behavior };
  }
  const spec: PaletteSpec = { ...preset, ...look, source, behavior };
  if (source === "custom") {
    const colors = (settings?.colors ?? []).map((c) => normalizeHex(c)?.slice(0, 7)).filter((c): c is string => !!c).slice(0, 6);
    // Too few of their own: the preset's colors, as the settings page says.
    if (colors.length < 2) return { ...spec, source: "preset" };
    return { ...spec, colors, background: groundOf(colors[0]) };
  }
  return spec;
}

/** A deep shade of a color, as the engine makes for covers: the same ground for colors one keeps. */
export function groundOf(color: string): string {
  const rgb: [number, number, number, number] = [0, 0, 0, 1];
  const lab = [0, 0, 0];
  parseHex(normalizeHex(color) ?? "#000000", rgb);
  toOklab(rgb[0], rgb[1], rgb[2], lab);
  const out = [0, 0, 0];
  fromOklab(0.13, lab[1] * 0.18, lab[2] * 0.18, out);
  return toHex(out);
}

const isList = (value: CoverColors | readonly string[]): value is readonly string[] => Array.isArray(value);

/** A cover's colors, most important first; none when nothing is stored. */
export function colorsOf(cover: CoverColors | readonly string[] | null | undefined): string[] {
  if (!cover) return [];
  const list = isList(cover) ? cover : cover.basis === "none" ? [] : [cover.primary, cover.vivid, ...cover.palette];
  const seen = new Set<string>();
  for (const color of list) {
    const hex = normalizeHex(color)?.slice(0, 7);
    if (hex) seen.add(hex);
  }
  return [...seen].slice(0, 6);
}

export interface PaletteFacts {
  /** The song now; its id makes the colors "made for each song" and its genres those "by genre". */
  track?: { id: string; genres?: readonly (string | null | undefined)[] | null } | null;
  /** The song's cover colors from the server. */
  colors?: CoverColors | null;
  /** When the server had none: `coverColors(image)` of the cover on screen. */
  pixels?: readonly string[] | null;
  /** The playlist's, collection's or Blend's cover colors, while one of them plays. */
  playlist?: CoverColors | readonly string[] | null;
  /** `themeColors()`. */
  theme?: PaletteInputs["theme"];
  now?: Date;
}

/** What `stage.setPaletteInputs` wants, from what the page knows. */
export function paletteInputs(facts: PaletteFacts): PaletteInputs {
  const stored = colorsOf(facts.colors);
  const artwork = stored.length || facts.colors?.basis === "none" ? stored : colorsOf(facts.pixels ?? null);
  const playlist = colorsOf(facts.playlist);
  const genre = genreOf(facts.track?.genres ?? []);
  const now = facts.now ?? new Date();
  return {
    artwork: artwork.length ? artwork : null,
    playlist: playlist.length ? playlist : null,
    genre: genre ? [...genre.colors] : null,
    theme: facts.theme ?? null,
    seed: facts.track?.id ?? null,
    hour: now.getHours() + now.getMinutes() / 60,
  };
}

/** "Keep these colors": the colors on screen now as the person's own, locked. */
export function lockPalette(spec: PaletteSpec, inputs: PaletteInputs): VizPalette {
  const { colors } = resolvePalette(spec, inputs);
  const behavior = BEHAVIORS.find((b) => b === spec.behavior) ?? "fixed";
  const look = spec.monochrome ? "monochrome" : spec.contrast === "high" ? "high_contrast" : "normal";
  return { source: "custom", colors, behavior, locked: true, look };
}

// --- from pixels --------------------------------------------------------------------------------------------------------

/**
 * Up to five colors of an image's RGBA bytes, most important first: the most common, then the most colorful ones that
 * differ from those before. Transparent pixels don't count; plain black and white borders count little.
 */
export function colorsOfPixels(pixels: ArrayLike<number>): string[] {
  const count = new Float64Array(4096);
  const sums = new Float64Array(4096 * 3);
  for (let i = 0; i + 3 < pixels.length; i += 4) {
    if (pixels[i + 3] < 128) continue;
    const r = pixels[i];
    const g = pixels[i + 1];
    const b = pixels[i + 2];
    const bin = ((r >> 4) << 8) | ((g >> 4) << 4) | (b >> 4);
    count[bin] += 1;
    sums[bin * 3] += r;
    sums[bin * 3 + 1] += g;
    sums[bin * 3 + 2] += b;
  }
  const lab = [0, 0, 0];
  const bins: { L: number; a: number; b: number; weight: number; score: number; hex: string }[] = [];
  let total = 0;
  for (let bin = 0; bin < 4096; bin += 1) total += count[bin];
  for (let bin = 0; bin < 4096; bin += 1) {
    const n = count[bin];
    if (!n) continue;
    const rgb = [sums[bin * 3] / n / 255, sums[bin * 3 + 1] / n / 255, sums[bin * 3 + 2] / n / 255];
    toOklab(rgb[0], rgb[1], rgb[2], lab);
    const chroma = Math.hypot(lab[1], lab[2]);
    // Near black and near white say little about a cover.
    const plain = lab[0] < 0.12 || (lab[0] > 0.96 && chroma < 0.02) ? 0.15 : 1;
    bins.push({ L: lab[0], a: lab[1], b: lab[2], weight: (n / Math.max(1, total)) * plain * (0.35 + chroma * 6), score: 0, hex: toHex(rgb) });
  }
  // Neighboring bins are one color: each bin takes in the weight of those close to it.
  for (const one of bins) {
    let near = 0;
    for (const other of bins) if (other !== one && Math.hypot(one.L - other.L, one.a - other.a, one.b - other.b) < 0.06) near += other.weight;
    one.score = one.weight + near * 0.6;
  }
  bins.sort((x, y) => y.score - x.score);
  const out: typeof bins = [];
  for (const bin of bins) {
    if (out.length >= 5) break;
    if (out.some((o) => Math.hypot(o.L - bin.L, o.a - bin.a, o.b - bin.b) < 0.12)) continue;
    out.push(bin);
  }
  return out.map((o) => o.hex);
}

/** The colors of a decoded cover, read in the browser at 32 × 32 pixels. None when it can't be read (another origin). */
export function coverColors(image: CanvasImageSource): string[] {
  try {
    const canvas = typeof OffscreenCanvas === "function" ? new OffscreenCanvas(32, 32) : Object.assign(document.createElement("canvas"), { width: 32, height: 32 });
    const ctx = canvas.getContext("2d", { willReadFrequently: true }) as CanvasRenderingContext2D | OffscreenCanvasRenderingContext2D | null;
    if (!ctx) return [];
    ctx.drawImage(image, 0, 0, 32, 32);
    return colorsOfPixels(ctx.getImageData(0, 0, 32, 32).data);
  } catch {
    return [];
  }
}

// --- the theme ----------------------------------------------------------------------------------------------------------

/** Variables of the theme (lib/theme/themes.ts) whose colors a picture takes, the most telling first. */
const THEME_COLORS = ["--brand", "--glow", "--waveform-played", "--ring", "--success", "--warning", "--destructive"];

/**
 * The theme's colors on `element` (the page's root), read as the browser shows them. In light mode the picture keeps
 * a deep ground of the theme's own color: most layers add light, which a white ground would swallow.
 */
export function themeColors(element: Element = document.documentElement): NonNullable<PaletteInputs["theme"]> | null {
  const style = getComputedStyle(element);
  const probe = document.createElement("canvas").getContext("2d", { willReadFrequently: true });
  if (!probe) return null;
  const read = (name: string): string | null => {
    const value = style.getPropertyValue(name).trim();
    if (!value) return null;
    probe.clearRect(0, 0, 1, 1);
    probe.fillStyle = "#000000";
    probe.fillStyle = value;
    probe.fillRect(0, 0, 1, 1);
    const [r, g, b, a] = probe.getImageData(0, 0, 1, 1).data;
    return a < 200 ? null : toHex([r / 255, g / 255, b / 255]);
  };
  return themeOf(THEME_COLORS.map(read), read("--background"), read("--foreground"));
}

/** The pure half of `themeColors`. */
export function themeOf(colors: readonly (string | null)[], background: string | null, text: string | null): NonNullable<PaletteInputs["theme"]> | null {
  const list = [...new Set(colors.filter((c): c is string => !!c))];
  if (!list.length) return null;
  if (list.length < 2) list.push(list[0]);
  const ground: [number, number, number, number] = [0, 0, 0, 1];
  parseHex(background ?? "#000000", ground);
  const light = 0.2126 * ground[0] + 0.7152 * ground[1] + 0.0722 * ground[2] > 0.45;
  return { colors: list.slice(0, 6), background: light || !background ? groundOf(list[0]) : background, text: light ? "#f4f5fb" : (text ?? "#f4f5fb") };
}
