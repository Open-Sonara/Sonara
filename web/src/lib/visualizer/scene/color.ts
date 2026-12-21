/**
 * Colors. A picture is mixed in sRGB (as CSS and Canvas 2D do, so both backends look the same); palettes and gradients
 * are interpolated in OKLab, where the way from blue to yellow doesn't pass through grey. A color in numbers is an
 * array of four: red, green, blue, alpha, each 0–1, not premultiplied.
 */
export type Rgba = Float32Array | [number, number, number, number];

export const HEX_COLOR = /^#(?:[0-9a-f]{6}|[0-9a-f]{8})$/;
/** What a color parameter may say: a color of its own, or a place in the palette. */
export const COLOR_REF = /^(?:#[0-9a-f]{6}(?:[0-9a-f]{2})?|transparent|palette:(?:[0-5]|bg|text))$/;

/** "#RGB", "#RRGGBB", "#RRGGBBAA" in any case → lower case with six or eight digits, or null. */
export function normalizeHex(value: unknown): string | null {
  if (typeof value !== "string" || value.length > 9) return null;
  const text = value.trim().toLowerCase();
  if (/^#[0-9a-f]{3}$/.test(text)) return `#${text[1]}${text[1]}${text[2]}${text[2]}${text[3]}${text[3]}`;
  if (!HEX_COLOR.test(text)) return null;
  return text.length === 9 && text.endsWith("ff") ? text.slice(0, 7) : text;
}

export function parseHex(hex: string, out: Rgba): Rgba {
  const n = Number.parseInt(hex.slice(1, 7), 16);
  out[0] = ((n >> 16) & 255) / 255;
  out[1] = ((n >> 8) & 255) / 255;
  out[2] = (n & 255) / 255;
  out[3] = hex.length === 9 ? Number.parseInt(hex.slice(7), 16) / 255 : 1;
  return out;
}

const two = (x: number) =>
  Math.round(Math.max(0, Math.min(1, x)) * 255)
    .toString(16)
    .padStart(2, "0");

export function toHex(c: ArrayLike<number>): string {
  const alpha = c.length > 3 ? c[3] : 1;
  return `#${two(c[0])}${two(c[1])}${two(c[2])}${alpha < 0.9985 ? two(alpha) : ""}`;
}

/** For Canvas 2D and CSS. */
export function toCss(c: ArrayLike<number>, alpha = 1): string {
  const b = (x: number) => Math.round(Math.max(0, Math.min(1, x)) * 255);
  return `rgba(${b(c[0])}, ${b(c[1])}, ${b(c[2])}, ${Math.round(Math.max(0, Math.min(1, (c[3] ?? 1) * alpha)) * 1000) / 1000})`;
}

export function toLinear(c: number): number {
  return c <= 0.04045 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
}

export function toSrgb(c: number): number {
  return c <= 0.0031308 ? c * 12.92 : 1.055 * Math.pow(c, 1 / 2.4) - 0.055;
}

/** Relative luminance (WCAG) of an sRGB color. */
export function luminance(c: ArrayLike<number>): number {
  return 0.2126 * toLinear(c[0]) + 0.7152 * toLinear(c[1]) + 0.0722 * toLinear(c[2]);
}

export function contrast(a: ArrayLike<number>, b: ArrayLike<number>): number {
  const la = luminance(a);
  const lb = luminance(b);
  return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05);
}

/** sRGB → OKLab (Björn Ottosson's matrices), into three numbers from `at`. */
export function toOklab(r: number, g: number, b: number, out: Float32Array | number[], at = 0): void {
  const lr = toLinear(r);
  const lg = toLinear(g);
  const lb = toLinear(b);
  const l = Math.cbrt(0.4122214708 * lr + 0.5363325363 * lg + 0.0514459929 * lb);
  const m = Math.cbrt(0.2119034982 * lr + 0.6806995451 * lg + 0.1073969566 * lb);
  const s = Math.cbrt(0.0883024619 * lr + 0.2817188376 * lg + 0.6299787005 * lb);
  out[at] = 0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s;
  out[at + 1] = 1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s;
  out[at + 2] = 0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s;
}

/** OKLab → sRGB, clipped to what a screen shows, into three numbers from `at`. */
export function fromOklab(L: number, a: number, b: number, out: Float32Array | number[], at = 0): void {
  const l = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3;
  const m = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3;
  const s = (L - 0.0894841775 * a - 1.291485548 * b) ** 3;
  out[at] = clampSrgb(4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s);
  out[at + 1] = clampSrgb(-1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s);
  out[at + 2] = clampSrgb(-0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s);
}

function clampSrgb(linear: number): number {
  return linear <= 0 ? 0 : linear >= 1 ? 1 : toSrgb(linear);
}

/** Lightness 0–1, chroma 0–0.4, hue in degrees → "#rrggbb". */
export function oklch(L: number, chroma: number, hue: number): string {
  const h = (hue * Math.PI) / 180;
  const out = [0, 0, 0];
  fromOklab(L, chroma * Math.cos(h), chroma * Math.sin(h), out);
  return toHex(out);
}

/**
 * `color` with its lightness moved until it reads on `background` (contrast at least `ratio`), as near to the original
 * as possible. Hue stays.
 */
export function readableOn(color: ArrayLike<number>, background: ArrayLike<number>, ratio = 4.5): [number, number, number] {
  const out: [number, number, number] = [color[0], color[1], color[2]];
  if (contrast(out, background) >= ratio) return out;
  const lab = [0, 0, 0];
  toOklab(color[0], color[1], color[2], lab);
  const lighter = luminance(background) < 0.18;
  for (let i = 1; i <= 25; i += 1) {
    const L = lighter ? lab[0] + ((1 - lab[0]) * i) / 25 : lab[0] * (1 - i / 25);
    const fade = 1 - (i / 25) ** 2;
    fromOklab(L, lab[1] * fade, lab[2] * fade, out);
    if (contrast(out, background) >= ratio) return out;
  }
  return lighter ? [1, 1, 1] : [0, 0, 0];
}
