// How a listener wants lyrics shown (stored in preferences.lyrics; personal, every option theirs to change).

export type LyricsOpenIn = "panel" | "page";
export type LyricsBackground = "artwork" | "theme" | "custom";
export type LyricsSize = "s" | "m" | "l" | "xl";
export type LyricsAlign = "left" | "center";

export interface LyricsPrefs {
  /** What the player bar's lyrics button opens: the side panel or the full lyrics view. */
  open_in: LyricsOpenIn;
  /** The full view's background: a colour from the album artwork, the theme's, or the listener's own. */
  background: LyricsBackground;
  /** #rrggbb, for `background: "custom"`. */
  color: string;
  size: LyricsSize;
  align: LyricsAlign;
  /** Lines already sung are dimmed (otherwise they look like upcoming ones). */
  dim_past: boolean;
  /** Keep the current line in view; scrolling by hand pauses it for a few seconds. */
  auto_scroll: boolean;
  /** Light up each word as it's sung, where the lyrics have word timings. */
  word_highlight: boolean;
  /** For lyrics timed by line, sweep across each line at an estimated pace (a guess, not the song's timing). */
  estimate_words: boolean;
}

export const DEFAULT_LYRICS_PREFS: LyricsPrefs = {
  open_in: "panel",
  background: "artwork",
  color: "#5b3a8c",
  size: "l",
  align: "left",
  dim_past: true,
  auto_scroll: true,
  word_highlight: true,
  estimate_words: false,
};

export const LYRICS_SIZES: { value: LyricsSize; label: string; className: string }[] = [
  { value: "s", label: "Small", className: "text-xl md:text-2xl" },
  { value: "m", label: "Medium", className: "text-2xl md:text-3xl" },
  { value: "l", label: "Large", className: "text-3xl md:text-4xl" },
  { value: "xl", label: "Extra large", className: "text-4xl md:text-5xl" },
];

const HEX = /^#[0-9a-f]{6}$/i;

/** Reads `preferences.lyrics`, falling back to defaults for anything missing or invalid. */
export function readLyricsPrefs(prefs: Record<string, unknown> | null | undefined): LyricsPrefs {
  const raw = (prefs?.lyrics ?? {}) as Partial<Record<keyof LyricsPrefs, unknown>>;
  const pick = <T extends string>(value: unknown, allowed: readonly T[], fallback: T): T =>
    allowed.includes(value as T) ? (value as T) : fallback;
  return {
    open_in: pick(raw.open_in, ["panel", "page"], DEFAULT_LYRICS_PREFS.open_in),
    background: pick(raw.background, ["artwork", "theme", "custom"], DEFAULT_LYRICS_PREFS.background),
    color: typeof raw.color === "string" && HEX.test(raw.color) ? raw.color.toLowerCase() : DEFAULT_LYRICS_PREFS.color,
    size: pick(raw.size, ["s", "m", "l", "xl"], DEFAULT_LYRICS_PREFS.size),
    align: pick(raw.align, ["left", "center"], DEFAULT_LYRICS_PREFS.align),
    dim_past: typeof raw.dim_past === "boolean" ? raw.dim_past : DEFAULT_LYRICS_PREFS.dim_past,
    auto_scroll: typeof raw.auto_scroll === "boolean" ? raw.auto_scroll : DEFAULT_LYRICS_PREFS.auto_scroll,
    word_highlight: typeof raw.word_highlight === "boolean" ? raw.word_highlight : DEFAULT_LYRICS_PREFS.word_highlight,
    estimate_words: typeof raw.estimate_words === "boolean" ? raw.estimate_words : DEFAULT_LYRICS_PREFS.estimate_words,
  };
}

// --- colours ---------------------------------------------------------------------------------------------------

export type Rgb = [number, number, number];

export function hexToRgb(hex: string): Rgb {
  const n = Number.parseInt(hex.slice(1), 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

export function rgbToHex([r, g, b]: Rgb): string {
  return `#${[r, g, b].map((v) => Math.round(Math.min(255, Math.max(0, v))).toString(16).padStart(2, "0")).join("")}`;
}

/** WCAG relative luminance. */
export function luminance([r, g, b]: Rgb): number {
  const channel = (v: number) => {
    const c = v / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b);
}

export function contrast(a: Rgb, b: Rgb): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

const WHITE: Rgb = [255, 255, 255];
const BLACK: Rgb = [0, 0, 0];

/**
 * The text colour for a background (white, or near-black on pale colours) and the background adjusted, if needed,
 * until the current line reaches 4.5:1 against it: light text darkens the background, dark text lightens it.
 */
export function readableColors(background: Rgb): { background: string; text: "light" | "dark" } {
  // Light text unless the colour is pale: a mid colour darkens a little rather than taking black text.
  const light = luminance(background) <= 0.45;
  let bg: Rgb = [...background];
  for (let i = 0; i < 20 && contrast(bg, light ? WHITE : BLACK) < 4.5; i++) {
    bg = light ? (bg.map((v) => v * 0.9) as Rgb) : (bg.map((v) => v + (255 - v) * 0.12) as Rgb);
  }
  return { background: rgbToHex(bg), text: light ? "light" : "dark" };
}

/**
 * A representative colour of an image's pixels (RGBA bytes): the average of its more colourful, mid-bright pixels,
 * so a grey border or a black background doesn't win over the artwork's own colour. Falls back to the plain average.
 */
export function artworkColor(pixels: Uint8ClampedArray | number[]): Rgb {
  let sum: Rgb = [0, 0, 0];
  let weight = 0;
  let plain: Rgb = [0, 0, 0];
  let count = 0;
  for (let i = 0; i + 3 < pixels.length; i += 4) {
    const [r, g, b, a] = [pixels[i], pixels[i + 1], pixels[i + 2], pixels[i + 3]];
    if (a < 128) continue;
    plain = [plain[0] + r, plain[1] + g, plain[2] + b];
    count++;
    const max = Math.max(r, g, b);
    const min = Math.min(r, g, b);
    const saturation = max === 0 ? 0 : (max - min) / max;
    const brightness = max / 255;
    if (brightness < 0.15 || brightness > 0.95) continue;
    const w = saturation * saturation + 0.02;
    sum = [sum[0] + r * w, sum[1] + g * w, sum[2] + b * w];
    weight += w;
  }
  if (weight > 0.5) return [sum[0] / weight, sum[1] / weight, sum[2] / weight];
  return count ? [plain[0] / count, plain[1] / count, plain[2] / count] : [64, 64, 64];
}
