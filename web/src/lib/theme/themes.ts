import type { ThemeColors } from "@/lib/api/types";
import { foregroundForAccent, isHexColor, relativeLuminance } from "./color";

export type ColorMode = "dark" | "light";

// --- tokens → CSS variables ---------------------------------------------------------------------------------------

/** Theme color tokens → the app's CSS variables (globals.css). Shared by installed themes and module themes. */
export const THEME_VARIABLES: Record<string, string[]> = {
  background: ["--background", "--sidebar"],
  surface: ["--surface", "--card", "--popover"],
  surface_alt: ["--surface-raised", "--muted", "--secondary", "--accent", "--sidebar-accent"],
  text: ["--foreground", "--card-foreground", "--popover-foreground", "--secondary-foreground", "--accent-foreground", "--sidebar-foreground", "--sidebar-accent-foreground"],
  text_muted: ["--muted-foreground"],
  accent: ["--brand"],
  accent_text: ["--brand-foreground"],
  border: ["--border", "--input", "--sidebar-border"],
  danger: ["--destructive"],
  success: ["--success"],
  warning: ["--warning"],
  focus: ["--ring"],
  // Phase 26, optional: they win over the variables the twelve set (applied after them).
  sidebar: ["--sidebar"],
  player: ["--player-bg"],
  panel: ["--panel-bg"],
  glow: ["--glow"],
  // A theme's waveform tones color the plain and thin bars too (which otherwise use the text color on a muted track).
  waveform_played: ["--waveform-played", "--seek-played"],
  waveform_rest: ["--waveform-rest", "--seek-rest"],
};

/** The optional tokens (Phase 26): areas' own backgrounds, the glow color and the waveform seek bar's tones. */
export const OPTIONAL_TOKENS = ["sidebar", "player", "panel", "glow", "waveform_played", "waveform_rest"] as const;
export type OptionalToken = (typeof OPTIONAL_TOKENS)[number];

/** CSS variables for a theme's colors (only valid #rrggbb values; unknown names are ignored). */
export function themeVariables(colors: Partial<Record<string, string | null>>): Record<string, string> {
  const out: Record<string, string> = {};
  const optional = (name: string) => (OPTIONAL_TOKENS as readonly string[]).includes(name);
  const entries = Object.entries(colors).sort(([a], [b]) => Number(optional(a)) - Number(optional(b)));
  for (const [name, color] of entries) {
    if (!isHexColor(color)) continue;
    for (const v of THEME_VARIABLES[name] ?? []) out[v] = color.toLowerCase();
  }
  return out;
}

export const ALL_THEME_VARIABLES = [...new Set(Object.values(THEME_VARIABLES).flat())];

/** Everything an applied theme may set on <html>, so switching themes clears what the last one set. */
export const MANAGED_VARIABLES = [...new Set([...ALL_THEME_VARIABLES, "--brand", "--brand-foreground"])];

// --- radius and font ----------------------------------------------------------------------------------------------

/** A theme's corner radius (0–24 px) as the `--radius` value. */
export function radiusValue(radius: number | null | undefined): string | null {
  if (typeof radius !== "number" || !Number.isFinite(radius)) return null;
  return `${Math.min(24, Math.max(0, Math.round(radius)))}px`;
}

/** Font stacks for the theme fonts: no downloads, only what the app bundles (Geist) or the system offers. */
export const FONT_STACKS: Record<string, string | null> = {
  system: null,
  serif: 'ui-serif, "Iowan Old Style", "Palatino Linotype", Palatino, Georgia, Cambria, "Times New Roman", serif',
  mono: 'var(--font-geist-mono), ui-monospace, "SFMono-Regular", Menlo, Consolas, "Liberation Mono", monospace',
  rounded: 'ui-rounded, "SF Pro Rounded", "Hiragino Maru Gothic ProN", Quicksand, Nunito, "Varela Round", var(--font-geist-sans), system-ui, sans-serif',
};

/** The font-family for a theme font, or null for the app's own UI font (`system`, or anything unknown). */
export function fontStack(font: string | null | undefined): string | null {
  return (font && FONT_STACKS[font]) || null;
}

// --- Sonara's own colors (globals.css), for swatches and contrast checks -------------------------------------------

export const SONARA_COLORS: Record<ColorMode, ThemeColors> = {
  dark: {
    background: "#0b0d10",
    surface: "#12151a",
    surface_alt: "#181c22",
    text: "#e8ecf1",
    text_muted: "#959eab",
    accent: "#ff7a45",
    accent_text: "#1a0b04",
    border: "#242a32",
    danger: "#f2666b",
    success: "#43d195",
    warning: "#f2b84b",
    focus: "#ff7a45",
  },
  light: {
    background: "#f6f7f9",
    surface: "#ffffff",
    surface_alt: "#eceef2",
    text: "#0f1217",
    text_muted: "#525d6c",
    accent: "#ff7a45",
    accent_text: "#1a0b04",
    border: "#dde1e7",
    danger: "#c42b31",
    success: "#17804f",
    warning: "#8f5b00",
    focus: "#ff7a45",
  },
};

/** Sonara's own values for the optional tokens (globals.css: the sidebar, player bar and panel share `--sidebar`). */
export const SONARA_OPTIONAL: Record<ColorMode, Record<OptionalToken, string>> = {
  dark: { sidebar: "#0e1014", player: "#0e1014", panel: "#0e1014", glow: "#ff7a45", waveform_played: "#ff7a45", waveform_rest: "#3e434b" },
  light: { sidebar: "#eff1f4", player: "#eff1f4", panel: "#eff1f4", glow: "#ff7a45", waveform_played: "#ff7a45", waveform_rest: "#bec3cb" },
};

/** `a` mixed into `b` by `t` (0–1), as #rrggbb. */
export function mixHex(a: string, b: string, t: number): string {
  const pa = Number.parseInt(a.slice(1), 16);
  const pb = Number.parseInt(b.slice(1), 16);
  const ch = (p: number, s: number) => (p >> s) & 255;
  return toHex([16, 8, 0].map((s) => ch(pa, s) * t + ch(pb, s) * (1 - t)));
}

/**
 * Every token for the active look, under the theme token names: the twelve plus the optional ones. A theme's own
 * values first; missing optional tokens fall back to what's painted for them (sidebar, player and panel →
 * background, glow and waveform_played → accent, waveform_rest → muted text faded into the background); without a theme
 * (or for tokens a module theme leaves out) Sonara's own values. `accent`/`accentText` are what's painted (a
 * person's custom accent when it's applied).
 */
export function themeTokens(colors: Partial<ThemeColors> | null | undefined, mode: ColorMode, painted: { accent?: string | null; accentText?: string | null } = {}): Record<string, string> {
  const own = SONARA_COLORS[mode];
  const out: Record<string, string> = {};
  for (const key of Object.keys(own) as (keyof ThemeColors)[]) {
    const value = colors?.[key];
    out[key] = isHexColor(value) ? value.toLowerCase() : (own[key] as string);
  }
  if (isHexColor(painted.accent)) out.accent = painted.accent.toLowerCase();
  if (isHexColor(painted.accentText)) out.accent_text = painted.accentText.toLowerCase();
  const themed = Boolean(colors && isHexColor(colors.background));
  const fallback: Record<OptionalToken, string> = themed
    ? {
        sidebar: out.background,
        player: out.background,
        panel: out.background,
        glow: out.accent,
        waveform_played: out.accent,
        waveform_rest: mixHex(out.text_muted, out.background, 0.35),
      }
    : { ...SONARA_OPTIONAL[mode], glow: out.accent, waveform_played: out.accent };
  for (const key of OPTIONAL_TOKENS) {
    const value = (colors as Record<string, unknown> | null | undefined)?.[key];
    out[key] = isHexColor(value) ? value.toLowerCase() : fallback[key];
  }
  return out;
}

// --- contrast ------------------------------------------------------------------------------------------------------

/** WCAG contrast ratio rounded to two decimals, exactly like the server (`services/themes.py` → `contrast`). */
export function wcagContrast(a: string, b: string): number {
  const [hi, lo] = [relativeLuminance(a), relativeLuminance(b)].sort((x, y) => y - x);
  return Math.round(((hi + 0.05) / (lo + 0.05)) * 100) / 100;
}

export type AccentLevel = "ok" | "warn" | "refuse";

/** A custom accent against the background: below 3:1 refused, below 4.5:1 a warning (fine for controls, not small text). */
export function accentCheck(accent: string, background: string): { ratio: number; level: AccentLevel } {
  const ratio = wcagContrast(accent, background);
  return { ratio, level: ratio < 3 ? "refuse" : ratio < 4.5 ? "warn" : "ok" };
}

function toHex(rgb: number[]): string {
  return `#${rgb.map((c) => Math.round(Math.min(255, Math.max(0, c))).toString(16).padStart(2, "0")).join("")}`;
}

/**
 * A readable shade of an accent (4.5:1 against the background): lighter in dark mode, darker in light mode, mixed in
 * small steps towards white or black. Null when even white (or black) isn't readable on that background.
 */
export function readableShade(accent: string, background: string, mode: ColorMode, target = 4.5): string | null {
  if (!isHexColor(accent) || !isHexColor(background)) return null;
  if (wcagContrast(accent, background) >= target) return accent.toLowerCase();
  const n = Number.parseInt(accent.slice(1), 16);
  const rgb = [(n >> 16) & 255, (n >> 8) & 255, n & 255];
  const goal = mode === "dark" ? 255 : 0;
  for (let step = 1; step <= 100; step++) {
    const t = step / 100;
    const shade = toHex(rgb.map((c) => c + (goal - c) * t));
    if (wcagContrast(shade, background) >= target) return shade;
  }
  return null;
}

// --- applying a theme ----------------------------------------------------------------------------------------------

/** What the app paints: an installed theme, or a module theme (one mode, possibly only some tokens). */
export interface ActiveTheme {
  modes: Partial<Record<ColorMode, Partial<ThemeColors>>>;
  radius?: number | null;
  font?: string | null;
}

export interface Appearance {
  vars: Record<string, string>;
  /** `--radius`, or null for Sonara's own. */
  radius: string | null;
  /** font-family for <html>, or null for the app's UI font. */
  font: string | null;
  /** Whether a custom accent was set aside because it isn't readable on the theme's background. */
  accentSetAside: boolean;
}

/**
 * The CSS variables for a theme in a mode, with the person's custom accent on top when it passes the contrast check
 * (3:1 against the theme's background). A theme without that mode leaves Sonara's own colors for it (radius and
 * font still apply).
 */
export function computeAppearance(theme: ActiveTheme | null, mode: ColorMode, accent: string | null): Appearance {
  const colors = theme?.modes[mode];
  const vars = colors ? themeVariables(colors as Record<string, string>) : {};
  // A theme with its own sidebar color keeps the player bar and panel on its background unless it colors them too.
  if (vars["--background"]) {
    vars["--player-bg"] ??= vars["--background"];
    vars["--panel-bg"] ??= vars["--background"];
  }
  let accentSetAside = false;
  if (accent && isHexColor(accent)) {
    const background = colors?.background && isHexColor(colors.background) ? colors.background : null;
    if (!background || wcagContrast(accent, background) >= 3) {
      vars["--brand"] = accent.toLowerCase();
      vars["--brand-foreground"] = foregroundForAccent(accent);
    } else {
      accentSetAside = true;
    }
  }
  // A module theme may give an accent without the text color for it.
  if (vars["--brand"] && !vars["--brand-foreground"]) vars["--brand-foreground"] = foregroundForAccent(vars["--brand"]);
  return { vars, radius: radiusValue(theme?.radius), font: fontStack(theme?.font), accentSetAside };
}

// --- the cache the inline script applies before first paint --------------------------------------------------------

/** Phase 26: v2 adds the components' attributes and variables and the background images. */
export const THEME_CACHE_VERSION = 2;

export interface CachedBackground {
  url: string;
  fit: string;
  opacity: number;
}

export interface ThemeCache {
  v: number;
  modes: Partial<Record<ColorMode, Record<string, string>>>;
  radius: number | null;
  font: string | null;
  /** Data attributes for <html> (`data-buttons-shape`: "pill"…), from the components. */
  attrs?: Record<string, string>;
  /** CSS variables from the components (`--ui-scale`…). */
  cvars?: Record<string, string>;
  /** Background images per area (the sign-in page reads `login`). */
  backgrounds?: Partial<Record<string, CachedBackground>>;
}

/**
 * What to cache for the inline script: each mode's variables (accent rule applied), the radius, the font key and,
 * since Phase 26, the components' attributes and variables and the background images. `theme` null: Sonara's own
 * colors with someone's component overrides.
 */
export function buildThemeCache(
  theme: ActiveTheme | null,
  accent: string | null,
  extras: { attrs?: Record<string, string>; cvars?: Record<string, string>; backgrounds?: ThemeCache["backgrounds"] } = {},
): ThemeCache {
  const modes: ThemeCache["modes"] = {};
  for (const mode of ["dark", "light"] as const) {
    if (theme?.modes[mode]) modes[mode] = computeAppearance(theme, mode, accent).vars;
  }
  return {
    v: THEME_CACHE_VERSION,
    modes,
    radius: typeof theme?.radius === "number" ? theme.radius : null,
    font: theme?.font && FONT_STACKS[theme.font] ? theme.font : null,
    ...(extras.attrs ? { attrs: extras.attrs } : {}),
    ...(extras.cvars ? { cvars: extras.cvars } : {}),
    ...(extras.backgrounds && Object.keys(extras.backgrounds).length > 0 ? { backgrounds: extras.backgrounds } : {}),
  };
}

const ATTR_NAME = /^data-[a-z-]+$/;
const ATTR_VALUE = /^[a-z0-9_.-]{1,24}$/;

/** A cache read back from storage, or null when it's missing or not in the expected shape (older versions too). */
export function parseThemeCache(raw: string | null): ThemeCache | null {
  if (!raw) return null;
  try {
    const value = JSON.parse(raw) as ThemeCache;
    if (!value || value.v !== THEME_CACHE_VERSION || typeof value.modes !== "object" || value.modes === null) return null;
    return value;
  } catch {
    return null;
  }
}

/** The cached data attributes that look like ours (anything else is ignored). */
export function cachedAttributes(cache: ThemeCache | null): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [k, v] of Object.entries(cache?.attrs ?? {})) if (ATTR_NAME.test(k) && typeof v === "string" && ATTR_VALUE.test(v)) out[k] = v;
  return out;
}

/** A cached background for an area, when it's one of Sonara's own artwork addresses. */
export function cachedBackground(cache: ThemeCache | null, area: string): CachedBackground | null {
  const b = cache?.backgrounds?.[area];
  if (!b || typeof b.url !== "string" || !b.url.startsWith("/api/v1/artwork/")) return null;
  const opacity = typeof b.opacity === "number" && b.opacity >= 0.05 && b.opacity <= 1 ? b.opacity : 1;
  const fit = ["cover", "top", "tile", "contain"].includes(b.fit) ? b.fit : "top";
  return { url: b.url, fit, opacity };
}

/** The appearance a cache gives in a mode (used until the themes list has loaded). */
export function appearanceFromCache(cache: ThemeCache, mode: ColorMode): Appearance {
  const vars: Record<string, string> = {};
  for (const [k, v] of Object.entries(cache.modes[mode] ?? {})) if (MANAGED_VARIABLES.includes(k) && isHexColor(v)) vars[k] = v;
  return { vars, radius: radiusValue(cache.radius), font: fontStack(cache.font), accentSetAside: false };
}

// --- wording ------------------------------------------------------------------------------------------------------

/** "Dark and light", "Dark only", "Light only". */
export function themeModesLabel(modes: Partial<Record<ColorMode, unknown>>): string {
  const dark = Boolean(modes.dark);
  const light = Boolean(modes.light);
  return dark && light ? "Dark and light" : dark ? "Dark only" : light ? "Light only" : "No colors";
}

/** The colors to draw a theme's swatch with: the active mode when it has it, otherwise the one it has. */
export function swatchColors(modes: Partial<Record<ColorMode, ThemeColors>>, mode: ColorMode): ThemeColors | null {
  return modes[mode] ?? modes[mode === "dark" ? "light" : "dark"] ?? null;
}

export const TOKEN_LABELS: Record<string, string> = {
  background: "Background",
  surface: "Surface",
  surface_alt: "Raised surface",
  text: "Text",
  text_muted: "Muted text",
  accent: "Accent",
  accent_text: "Text on accent",
  border: "Border",
  danger: "Danger",
  success: "Success",
  warning: "Warning",
  focus: "Focus ring",
};

/** "Muted text on Background: 2.8:1 (needs 3:1)". */
export function checkText(check: { foreground: string; background: string; ratio: number; minimum: number }): string {
  const fg = TOKEN_LABELS[check.foreground] ?? check.foreground;
  const bg = TOKEN_LABELS[check.background] ?? check.background;
  return `${fg} on ${bg}: ${check.ratio}:1 (needs ${check.minimum}:1)`;
}

/**
 * The server's 422 field messages for a theme (`theme.modes.dark`: ["text_muted on background is 2.1:1 (needs 3:1)"]),
 * labelled for people: "Dark colors", "Light colors · accent", "Version", "The theme".
 */
export function themeProblems(fields: Record<string, string[]>): { field: string; label: string; messages: string[] }[] {
  const label = (field: string): string => {
    const parts = field.replace(/^theme\.?/, "").split(".").filter(Boolean);
    if (parts.length === 0) return "The theme";
    if (parts[0] === "modes" && (parts[1] === "dark" || parts[1] === "light")) {
      const mode = parts[1] === "dark" ? "Dark colors" : "Light colors";
      return parts[2] ? `${mode} · ${TOKEN_LABELS[parts[2]] ?? parts[2]}` : mode;
    }
    const words = parts.join(" ").replace(/_/g, " ");
    return words.charAt(0).toUpperCase() + words.slice(1);
  };
  return Object.entries(fields).map(([field, messages]) => ({ field, label: label(field), messages }));
}
