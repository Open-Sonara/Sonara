export const ACCENT_PRESETS = [
  { id: "ember", label: "Ember", hex: "#ff7a45" },
  { id: "teal", label: "Teal", hex: "#26c6b0" },
  { id: "sky", label: "Sky", hex: "#4cb4ff" },
  { id: "violet", label: "Violet", hex: "#a68bff" },
  { id: "rose", label: "Rose", hex: "#ff6b93" },
  { id: "lime", label: "Lime", hex: "#a6e04f" },
  { id: "gold", label: "Gold", hex: "#f5c542" },
] as const;

export const DEFAULT_ACCENT = ACCENT_PRESETS[0].hex;

const DARK_INK = "#0b0d10";
const LIGHT_INK = "#ffffff";

export function isHexColor(value: unknown): value is string {
  return typeof value === "string" && /^#[0-9a-f]{6}$/i.test(value);
}

function channel(value: number): number {
  const c = value / 255;
  return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
}

export function relativeLuminance(hex: string): number {
  const n = Number.parseInt(hex.slice(1), 16);
  const r = (n >> 16) & 255;
  const g = (n >> 8) & 255;
  const b = n & 255;
  return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b);
}

export function contrastRatio(a: string, b: string): number {
  const la = relativeLuminance(a);
  const lb = relativeLuminance(b);
  const [hi, lo] = la > lb ? [la, lb] : [lb, la];
  return (hi + 0.05) / (lo + 0.05);
}

/** Text colour to place on top of an accent background. */
export function foregroundForAccent(hex: string): string {
  if (!isHexColor(hex)) return DARK_INK;
  return contrastRatio(hex, DARK_INK) >= contrastRatio(hex, LIGHT_INK) ? DARK_INK : LIGHT_INK;
}
