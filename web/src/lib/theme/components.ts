import type { ComponentOverrides, SeekBarStyle, ThemeComponentPart, ThemeComponents } from "@/lib/api/types";
import { FONT_STACKS } from "./themes";

/**
 * Phase 26: which built-in variant every part of the interface uses. A theme's `components` arrive resolved (every
 * part, defaults filled in); a person's overrides (`preferences.appearance.overrides`) change single fields on top.
 * The result is painted as data attributes and CSS variables on <html> (see `componentAttributes` and
 * theme-components.css), so switching needs no remount; the parts React draws itself (the seek bar, Now Playing,
 * the player bar layout) read the same object from the appearance store.
 */

/** Sonara's own look: the same values as `GET /themes` → `defaults` (used until, or without, that list). */
export const SONARA_COMPONENTS: ThemeComponents = {
  seek_bar: { style: "plain", bars: 100, gap: 1, rounded: true, component: null, fallback: "plain" },
  player_bar: { layout: "standard", artwork: "rounded", background: "solid" },
  now_playing: { artwork: "rounded", chips: true, background: "none", artwork_component: null, visualizer: null, visualizer_preset: null, visualizer_palette: null, visualizer_transition: null },
  sidebar: { style: "solid", active: "tint", icons: true },
  cards: { artwork_radius: null, artists: "circle", shadow: "none", hover: "lift", titles: "below" },
  buttons: { shape: "rounded", style: "solid" },
  track_rows: { striped: false, artwork: true, numbers: true, hover: "tint" },
  headers: { style: "plain" },
  background: { style: "solid", gradient_angle: 180, component: null },
  typography: { heading_font: null, scale: 1, heading_weight: null, letter_spacing: "normal", uppercase_labels: false },
  effects: { glow: "none", blur: false, motion: "full", borders: "subtle", scrollbars: "default" },
  icons: { stroke: "regular" },
};

export const COMPONENT_PARTS = Object.keys(SONARA_COMPONENTS) as ThemeComponentPart[];

// --- the fields of every part (for validation and the Customize settings) ---------------------------------------

export type FieldSpec =
  | { kind: "choice"; label: string; options: readonly { value: string; label: string }[] }
  | { kind: "number"; label: string; options: readonly { value: number; label: string }[]; min: number; max: number; nullable?: string }
  | { kind: "boolean"; label: string; on: string; off: string }
  | { kind: "font"; label: string }
  | { kind: "component"; label: string; target: "seek_bar" | "artwork" | "visualizer" | "background" };

const o = (...values: [string, string][]) => values.map(([value, label]) => ({ value, label }));
const n = (...values: [number, string][]) => values.map(([value, label]) => ({ value, label }));

export const SEEK_STYLES: readonly { value: Exclude<SeekBarStyle, "module">; label: string }[] = [
  { value: "plain", label: "Plain bar" },
  { value: "thin", label: "Thin line" },
  { value: "waveform", label: "Waveform" },
  { value: "mirrored", label: "Mirrored waveform" },
  { value: "dots", label: "Dots" },
];

export const PART_LABELS: Record<ThemeComponentPart, string> = {
  seek_bar: "Seek bar",
  player_bar: "Player bar",
  now_playing: "Now Playing",
  sidebar: "Sidebar",
  cards: "Cards",
  buttons: "Buttons",
  track_rows: "Track rows",
  headers: "Page headers",
  background: "Page background",
  typography: "Typography",
  effects: "Effects",
  icons: "Icons",
};

/** Every field people can override, in the order the settings show them. `seek_bar.style`/`component` are one choice. */
export const PART_FIELDS: { [P in ThemeComponentPart]: { [F in keyof ThemeComponents[P]]?: FieldSpec } } = {
  seek_bar: {
    style: { kind: "choice", label: "Style", options: SEEK_STYLES },
    bars: { kind: "number", label: "Bars", min: 40, max: 160, options: n([40, "40"], [60, "60"], [80, "80"], [100, "100"], [120, "120"], [160, "160"]) },
    gap: { kind: "number", label: "Gap between bars", min: 0, max: 4, options: n([0, "None"], [1, "1 px"], [2, "2 px"], [3, "3 px"], [4, "4 px"]) },
    rounded: { kind: "boolean", label: "Rounded bars", on: "Rounded", off: "Square" },
    fallback: { kind: "choice", label: "Without a waveform", options: SEEK_STYLES },
  },
  player_bar: {
    layout: { kind: "choice", label: "Layout", options: o(["standard", "Standard"], ["centered", "Centered"], ["compact", "Compact"], ["floating", "Floating"]) },
    artwork: { kind: "choice", label: "Artwork", options: o(["square", "Square"], ["rounded", "Rounded"], ["circle", "Circle"], ["hidden", "Hidden"]) },
    background: { kind: "choice", label: "Background", options: o(["solid", "Solid"], ["blur", "Frosted"], ["transparent", "Transparent"]) },
  },
  now_playing: {
    artwork: { kind: "choice", label: "Artwork", options: o(["square", "Square"], ["rounded", "Rounded"], ["circle", "Circle"], ["vinyl", "Vinyl"]) },
    chips: { kind: "boolean", label: "Format and genre chips", on: "Shown", off: "Hidden" },
    background: { kind: "choice", label: "Background", options: o(["none", "None"], ["artwork_blur", "Blurred artwork"], ["glow", "Glow"]) },
    artwork_component: { kind: "component", label: "Artwork component", target: "artwork" },
    visualizer: { kind: "component", label: "Visualizer", target: "visualizer" },
  },
  sidebar: {
    style: { kind: "choice", label: "Style", options: o(["solid", "Solid"], ["transparent", "Transparent"], ["glass", "Glass"]) },
    active: { kind: "choice", label: "Current page", options: o(["pill", "Pill"], ["bar", "Bar"], ["tint", "Tint"]) },
    icons: { kind: "boolean", label: "Icons", on: "Shown", off: "Hidden" },
  },
  cards: {
    artwork_radius: { kind: "number", label: "Artwork corners", min: 0, max: 48, nullable: "The theme’s radius", options: n([0, "Square"], [4, "4 px"], [8, "8 px"], [12, "12 px"], [16, "16 px"], [24, "24 px"], [32, "32 px"], [48, "48 px"]) },
    artists: { kind: "choice", label: "Artist pictures", options: o(["circle", "Circle"], ["rounded", "Rounded"], ["square", "Square"]) },
    shadow: { kind: "choice", label: "Shadow", options: o(["none", "None"], ["soft", "Soft"], ["glow", "Glow"]) },
    hover: { kind: "choice", label: "On hover", options: o(["none", "Nothing"], ["lift", "Lift"], ["glow", "Glow"], ["zoom", "Zoom"]) },
    titles: { kind: "choice", label: "Titles", options: o(["below", "Below the artwork"], ["overlay", "Over the artwork"]) },
  },
  buttons: {
    shape: { kind: "choice", label: "Shape", options: o(["pill", "Pill"], ["rounded", "Rounded"], ["square", "Square"]) },
    style: { kind: "choice", label: "Style", options: o(["solid", "Solid"], ["soft", "Soft"], ["outline", "Outline"]) },
  },
  track_rows: {
    striped: { kind: "boolean", label: "Stripes", on: "Striped", off: "Plain" },
    artwork: { kind: "boolean", label: "Artwork", on: "Shown", off: "Hidden" },
    numbers: { kind: "boolean", label: "Numbers", on: "Shown", off: "Hidden" },
    hover: { kind: "choice", label: "On hover", options: o(["tint", "Tint"], ["outline", "Outline"]) },
  },
  headers: {
    style: { kind: "choice", label: "Style", options: o(["plain", "Plain"], ["gradient", "Gradient"], ["artwork_blur", "Blurred artwork"], ["glow", "Glow"]) },
  },
  background: {
    style: { kind: "choice", label: "Style", options: o(["solid", "Solid"], ["gradient", "Gradient"], ["glow", "Glow"], ["image", "The theme’s image"]) },
    gradient_angle: { kind: "number", label: "Gradient angle", min: 0, max: 360, options: n([0, "0°"], [45, "45°"], [90, "90°"], [135, "135°"], [180, "180°"], [225, "225°"], [270, "270°"], [315, "315°"]) },
    component: { kind: "component", label: "Animated background", target: "background" },
  },
  typography: {
    heading_font: { kind: "font", label: "Heading font" },
    scale: { kind: "number", label: "Text size", min: 0.85, max: 1.25, options: n([0.85, "85%"], [0.9, "90%"], [1, "100%"], [1.1, "110%"], [1.25, "125%"]) },
    heading_weight: { kind: "number", label: "Heading weight", min: 400, max: 800, nullable: "Sonara’s own", options: n([400, "Regular"], [500, "Medium"], [600, "Semibold"], [700, "Bold"], [800, "Extra bold"]) },
    letter_spacing: { kind: "choice", label: "Letter spacing", options: o(["tight", "Tight"], ["normal", "Normal"], ["wide", "Wide"]) },
    uppercase_labels: { kind: "boolean", label: "Labels", on: "Uppercase", off: "As written" },
  },
  effects: {
    glow: { kind: "choice", label: "Glow", options: o(["none", "None"], ["soft", "Soft"], ["strong", "Strong"]) },
    blur: { kind: "boolean", label: "Frosted panels and menus", on: "On", off: "Off" },
    motion: { kind: "choice", label: "Motion", options: o(["full", "Full"], ["reduced", "Reduced"], ["none", "None"]) },
    borders: { kind: "choice", label: "Borders", options: o(["none", "None"], ["subtle", "Subtle"], ["strong", "Strong"]) },
    scrollbars: { kind: "choice", label: "Scrollbars", options: o(["thin", "Thin"], ["default", "Default"], ["hidden", "Hidden"]) },
  },
  icons: {
    stroke: { kind: "choice", label: "Icon lines", options: o(["thin", "Thin"], ["regular", "Regular"], ["bold", "Bold"]) },
  },
};

export const FONT_OPTIONS: readonly { value: string; label: string }[] = o(["system", "System"], ["serif", "Serif"], ["mono", "Monospace"], ["rounded", "Rounded"]);

/** "<module id>:<component id>". */
export const COMPONENT_REF = /^[a-z0-9][a-z0-9-]*(\.[a-z0-9][a-z0-9-]*)+:[a-z0-9][a-z0-9_.-]{0,39}$/;

export function parseComponentRef(ref: string | null | undefined): { moduleId: string; componentId: string } | null {
  if (typeof ref !== "string" || !COMPONENT_REF.test(ref)) return null;
  const at = ref.lastIndexOf(":");
  return { moduleId: ref.slice(0, at), componentId: ref.slice(at + 1) };
}

/** Whether `value` is allowed for a field (component references: a valid "<module>:<component>" or null). */
export function validFieldValue(part: ThemeComponentPart, field: string, value: unknown): boolean {
  if (part === "seek_bar" && field === "style") return value === "module" || SEEK_STYLES.some((s) => s.value === value);
  if (part === "seek_bar" && field === "component") return value === null || (typeof value === "string" && COMPONENT_REF.test(value));
  const spec = (PART_FIELDS[part] as Record<string, FieldSpec | undefined>)[field];
  if (!spec) return false;
  switch (spec.kind) {
    case "choice":
      return typeof value === "string" && spec.options.some((x) => x.value === value);
    case "number":
      return (value === null && Boolean(spec.nullable)) || (typeof value === "number" && Number.isFinite(value) && value >= spec.min && value <= spec.max);
    case "boolean":
      return typeof value === "boolean";
    case "font":
      return value === null || (typeof value === "string" && value in FONT_STACKS);
    case "component":
      return value === null || (typeof value === "string" && COMPONENT_REF.test(value));
  }
}

/** The overrides kept from stored JSON: known parts and fields with allowed values only. */
export function cleanOverrides(raw: unknown): ComponentOverrides {
  const out: Record<string, Record<string, unknown>> = {};
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return out as ComponentOverrides;
  for (const part of COMPONENT_PARTS) {
    const fields = (raw as Record<string, unknown>)[part];
    if (!fields || typeof fields !== "object" || Array.isArray(fields)) continue;
    for (const [field, value] of Object.entries(fields as Record<string, unknown>)) {
      if (!(field in SONARA_COMPONENTS[part]) || !validFieldValue(part, field, value)) continue;
      (out[part] ??= {})[field] = value;
    }
  }
  // A seek bar component goes with style "module" and vice versa; a half pair is dropped.
  const seek = out.seek_bar;
  if (seek && (seek.style === "module") !== (typeof seek.component === "string")) {
    if (seek.style === "module" || "component" in seek) {
      delete seek.style;
      delete seek.component;
    }
    if (Object.keys(seek).length === 0) delete out.seek_bar;
  }
  return out as ComponentOverrides;
}

/** A theme's components (or Sonara's) with a person's overrides on top. Unknown values never get through. */
export function mergeComponents(base: ThemeComponents | null | undefined, overrides: ComponentOverrides | null | undefined): ThemeComponents {
  const from = base ?? SONARA_COMPONENTS;
  const clean = cleanOverrides(overrides);
  const out = {} as Record<ThemeComponentPart, Record<string, unknown>>;
  for (const part of COMPONENT_PARTS) {
    const theme = { ...(SONARA_COMPONENTS[part] as unknown as Record<string, unknown>), ...((from[part] ?? {}) as unknown as Record<string, unknown>) };
    out[part] = { ...theme, ...((clean[part] ?? {}) as Record<string, unknown>) };
  }
  return out as unknown as ThemeComponents;
}

// --- the person's appearance preferences ------------------------------------------------------------------------

export const APPEARANCE_KEY = "appearance";
/** Phase 25's switch; when it's off and no seek bar style is chosen, the seek bar is plain. */
export const LEGACY_WAVEFORM_KEY = "waveform_seek";

export interface AppearancePrefs {
  overrides: ComponentOverrides;
  /** "Custom components from modules" (on unless switched off). */
  customComponents: boolean;
}

/** The appearance part of the preferences JSON, with Phase 25's waveform switch read as a seek bar override. */
export function readAppearancePrefs(prefs: Record<string, unknown> | null | undefined): AppearancePrefs {
  const raw = prefs?.[APPEARANCE_KEY];
  const value = raw && typeof raw === "object" && !Array.isArray(raw) ? (raw as Record<string, unknown>) : {};
  const overrides = cleanOverrides(value.overrides);
  if (prefs?.[LEGACY_WAVEFORM_KEY] === false && !overrides.seek_bar?.style) overrides.seek_bar = { ...overrides.seek_bar, style: "plain" };
  return { overrides, customComponents: value.custom_components !== false };
}

/**
 * The preferences JSON with one field overridden (`value` undefined: back to the theme's default). Empty parts are
 * removed, and Phase 25's waveform switch is folded in so it can't contradict the seek bar choice.
 */
export function withOverride(prefs: Record<string, unknown>, part: ThemeComponentPart, field: string, value: unknown): Record<string, unknown> {
  return withOverrides(prefs, part, { [field]: value });
}

/** Several fields of one part at once (a seek bar component is `style: "module"` and `component` together). */
export function withOverrides(prefs: Record<string, unknown>, part: ThemeComponentPart, changes: Record<string, unknown>): Record<string, unknown> {
  const current = readAppearancePrefs(prefs);
  const overrides = { ...current.overrides } as Record<string, Record<string, unknown>>;
  const fields = { ...(overrides[part] ?? {}) };
  for (const [field, value] of Object.entries(changes)) {
    if (value === undefined) delete fields[field];
    else fields[field] = value;
  }
  if (part === "seek_bar" && "style" in changes && changes.style !== "module") delete fields.component;
  if (Object.keys(fields).length > 0) overrides[part] = fields;
  else delete overrides[part];
  return writeAppearance(prefs, { overrides: overrides as ComponentOverrides, customComponents: current.customComponents });
}

/** The preferences JSON with the appearance settings replaced. */
export function writeAppearance(prefs: Record<string, unknown>, appearance: AppearancePrefs): Record<string, unknown> {
  const next: Record<string, unknown> = { ...prefs };
  delete next[LEGACY_WAVEFORM_KEY];
  const value: Record<string, unknown> = {};
  if (Object.keys(appearance.overrides).length > 0) value.overrides = appearance.overrides;
  if (!appearance.customComponents) value.custom_components = false;
  if (Object.keys(value).length > 0) next[APPEARANCE_KEY] = value;
  else delete next[APPEARANCE_KEY];
  return next;
}

export function overrideCount(overrides: ComponentOverrides): number {
  return Object.values(overrides).reduce((sum, fields) => sum + Object.keys(fields ?? {}).length, 0);
}

// --- painting: data attributes and CSS variables on <html> ------------------------------------------------------

/** The data attributes `componentAttributes` sets (all of them, every time, so a switch clears the last one's). */
export const COMPONENT_ATTRIBUTES = [
  "data-player-layout",
  "data-player-artwork",
  "data-player-bg",
  "data-np-artwork",
  "data-np-bg",
  "data-sidebar-style",
  "data-sidebar-active",
  "data-sidebar-icons",
  "data-cards-radius",
  "data-cards-artists",
  "data-cards-shadow",
  "data-cards-hover",
  "data-cards-titles",
  "data-buttons-shape",
  "data-buttons-style",
  "data-rows-striped",
  "data-rows-artwork",
  "data-rows-numbers",
  "data-rows-hover",
  "data-headers",
  "data-bg",
  "data-heading-font",
  "data-heading-weight",
  "data-letter-spacing",
  "data-uppercase-labels",
  "data-ui-scale",
  "data-glow",
  "data-blur",
  "data-motion",
  "data-borders",
  "data-scrollbars",
  "data-icons",
] as const;

export const COMPONENT_VARIABLES = ["--card-art-radius", "--bg-angle", "--ui-scale", "--heading-font", "--heading-weight", "--icon-stroke"] as const;

const onOff = (value: boolean) => (value ? "on" : "off");
export const ICON_STROKES = { thin: "1.5", regular: "2", bold: "2.5" } as const;

/**
 * The data attributes and CSS variables for a set of components. Attributes always carry every part's value (the
 * stylesheet only styles the non-default ones); variables are set only when a value needs one.
 * `hasMainImage`: whether the page has the theme's background image (style "image" without one stays solid).
 */
export function componentAttributes(c: ThemeComponents, { hasMainImage = false }: { hasMainImage?: boolean } = {}): { attrs: Record<string, string>; vars: Record<string, string> } {
  const heading = c.typography.heading_font && FONT_STACKS[c.typography.heading_font] !== undefined ? c.typography.heading_font : null;
  const attrs: Record<string, string> = {
    "data-player-layout": c.player_bar.layout,
    "data-player-artwork": c.player_bar.artwork,
    "data-player-bg": c.player_bar.background,
    "data-np-artwork": c.now_playing.artwork,
    "data-np-bg": c.now_playing.background,
    "data-sidebar-style": c.sidebar.style,
    "data-sidebar-active": c.sidebar.active,
    "data-sidebar-icons": onOff(c.sidebar.icons),
    "data-cards-radius": c.cards.artwork_radius === null ? "theme" : "custom",
    "data-cards-artists": c.cards.artists,
    "data-cards-shadow": c.cards.shadow,
    "data-cards-hover": c.cards.hover,
    "data-cards-titles": c.cards.titles,
    "data-buttons-shape": c.buttons.shape,
    "data-buttons-style": c.buttons.style,
    "data-rows-striped": onOff(c.track_rows.striped),
    "data-rows-artwork": onOff(c.track_rows.artwork),
    "data-rows-numbers": onOff(c.track_rows.numbers),
    "data-rows-hover": c.track_rows.hover,
    "data-headers": c.headers.style,
    "data-bg": c.background.style === "image" && !hasMainImage ? "solid" : c.background.style,
    "data-heading-font": heading ?? "theme",
    // null: Sonara's own heading weights (its headings are drawn semibold); a number is a theme's or a person's choice.
    "data-heading-weight": c.typography.heading_weight === null ? "theme" : String(c.typography.heading_weight),
    "data-letter-spacing": c.typography.letter_spacing,
    "data-uppercase-labels": onOff(c.typography.uppercase_labels),
    "data-ui-scale": c.typography.scale === 1 ? "default" : "custom",
    "data-glow": c.effects.glow,
    "data-blur": onOff(c.effects.blur),
    "data-motion": c.effects.motion,
    "data-borders": c.effects.borders,
    "data-scrollbars": c.effects.scrollbars,
    "data-icons": c.icons.stroke,
  };
  const vars: Record<string, string> = {
    "--bg-angle": `${Math.round(Math.min(360, Math.max(0, c.background.gradient_angle)))}deg`,
    "--icon-stroke": ICON_STROKES[c.icons.stroke] ?? "2",
  };
  if (c.cards.artwork_radius !== null) vars["--card-art-radius"] = `${Math.round(Math.min(48, Math.max(0, c.cards.artwork_radius)))}px`;
  if (c.typography.scale !== 1) vars["--ui-scale"] = String(Math.min(1.25, Math.max(0.85, c.typography.scale)));
  if (heading && FONT_STACKS[heading]) vars["--heading-font"] = FONT_STACKS[heading] as string;
  if (heading === "system") vars["--heading-font"] = "var(--font-geist-sans), ui-sans-serif, system-ui, sans-serif";
  if (c.typography.heading_weight !== null) vars["--heading-weight"] = String(c.typography.heading_weight);
  return { attrs, vars };
}

/** Whether the components differ from Sonara's own look (so there's something to cache for the first paint). */
export function differsFromDefaults(c: ThemeComponents): boolean {
  return JSON.stringify(mergeComponents(c, null)) !== JSON.stringify(SONARA_COMPONENTS);
}

// --- the seek bar --------------------------------------------------------------------------------------------------

export type DrawnSeekStyle = Exclude<SeekBarStyle, "module">;

/**
 * What the seek bar draws: the chosen style, or `fallback` when it needs a waveform the track doesn't have or the
 * module component isn't available; a fallback that needs a waveform falls back to plain in turn.
 */
export function resolveSeekStyle(seek: ThemeComponents["seek_bar"], { hasBars, componentAvailable }: { hasBars: boolean; componentAvailable: boolean }): SeekBarStyle {
  const needsBars = (style: SeekBarStyle) => style === "waveform" || style === "mirrored" || style === "dots";
  if (seek.style === "module") {
    if (componentAvailable) return "module";
  } else if (!needsBars(seek.style) || hasBars) return seek.style;
  const fallback = seek.fallback;
  return needsBars(fallback) && !hasBars ? "plain" : fallback;
}

/** Whether a seek bar style draws the track's waveform (so it's worth fetching). */
export function seekWantsBars(seek: ThemeComponents["seek_bar"]): boolean {
  const needs = (s: string) => s === "waveform" || s === "mirrored" || s === "dots";
  return needs(seek.style) || needs(seek.fallback);
}
