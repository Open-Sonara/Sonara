import type { RegistryThemeInstall, RegistryThemePreview, ThemeComponentPart, ThemeComponents, ThemeRequirement } from "@/lib/api/types";

type Tone = "good" | "warning" | "bad" | "neutral";

export const PART_LABELS: Record<ThemeComponentPart, string> = {
  seek_bar: "Seek bar",
  player_bar: "Player bar",
  now_playing: "Now Playing",
  sidebar: "Sidebar",
  cards: "Cards",
  buttons: "Buttons",
  track_rows: "Track rows",
  headers: "Headers",
  background: "Background",
  typography: "Typography",
  effects: "Effects",
  icons: "Icons",
};

/** Phase 44: what a theme gives the visualizer is said in a sentence of its own (`components/visualizer/theme`). */
const OWN_LINE = new Set(["visualizer_preset", "visualizer_palette", "visualizer_transition"]);
/** Fields whose value says it all ("mirrored", "pill"); the rest are shown as "field value". */
const PRIMARY = new Set(["style", "shape", "layout"]);
const FIELD_LABELS: Record<string, string> = {
  artwork_component: "artwork component",
  artwork_radius: "artwork radius",
  gradient_angle: "angle",
  heading_font: "heading font",
  heading_weight: "heading weight",
  letter_spacing: "letter spacing",
  uppercase_labels: "uppercase labels",
};
const UNITS: Record<string, (n: number) => string> = {
  gap: (n) => `${n} px`,
  artwork_radius: (n) => `${n} px`,
  gradient_angle: (n) => `${n}°`,
  scale: (n) => `×${n}`,
  bars: (n) => String(n),
};

function valueText(field: string, value: unknown): string {
  if (value === null || value === undefined) return field === "heading_font" || field === "artwork_radius" ? "the theme’s" : "none";
  if (typeof value === "boolean") return value ? "on" : "off";
  if (typeof value === "number") return UNITS[field]?.(value) ?? String(value);
  return String(value).replace(/_/g, " ");
}

function fieldText(field: string, value: unknown): string {
  if (PRIMARY.has(field)) return valueText(field, value);
  if (field === "bars" && typeof value === "number") return `${value} bars`;
  return `${FIELD_LABELS[field] ?? field.replace(/_/g, " ")} ${valueText(field, value)}`;
}

/**
 * The parts a theme changes from Sonara's own look, readably: "Seek bar: mirrored, 120 bars" · "Buttons: pill".
 * Without `defaults` (an older server), nothing can be compared and the list is empty.
 */
export function componentsSummary(components: Partial<ThemeComponents> | undefined, defaults: ThemeComponents | undefined): { part: ThemeComponentPart; label: string; text: string }[] {
  if (!components || !defaults) return [];
  const out: { part: ThemeComponentPart; label: string; text: string }[] = [];
  for (const part of Object.keys(PART_LABELS) as ThemeComponentPart[]) {
    const mine = (components[part] ?? {}) as Record<string, unknown>;
    const base = (defaults[part] ?? {}) as Record<string, unknown>;
    const changed = Object.keys(mine).filter((k) => !OWN_LINE.has(k) && JSON.stringify(mine[k]) !== JSON.stringify(base[k]));
    if (changed.length === 0) continue;
    // The main choice first (style, shape or layout), then the rest in the theme's order.
    changed.sort((a, b) => Number(PRIMARY.has(b)) - Number(PRIMARY.has(a)));
    out.push({ part, label: PART_LABELS[part], text: changed.map((k) => fieldText(k, mine[k])).join(", ") });
  }
  return out;
}

/** A required module's status, for the badge. */
export function requirementBadge(req: Pick<ThemeRequirement, "status" | "minimum_version">): { label: string; tone: Tone } {
  switch (req.status) {
    case "enabled":
      return { label: "Enabled", tone: "good" };
    case "installed":
      return { label: "Installed, not enabled", tone: "warning" };
    case "outdated":
      return { label: req.minimum_version ? `Needs ${req.minimum_version} or newer` : "Too old", tone: "warning" };
    default:
      return { label: "Not installed", tone: "bad" };
  }
}

/** Where to go for a required module: its page when it's here, the module directory when it isn't. */
export function requirementHref(req: Pick<ThemeRequirement, "id" | "status">): string {
  const id = encodeURIComponent(req.id);
  return req.status === "missing" ? `/settings/modules?tab=directory&module=${id}` : `/settings/modules/${id}`;
}

/** The required modules that aren't enabled (their parts fall back to the built-in look meanwhile). */
export function unmetRequirements<T extends Pick<ThemeRequirement, "status">>(requires: T[] | undefined): T[] {
  return (requires ?? []).filter((r) => r.status !== "enabled");
}

/** Whether "Also install the required modules" can do anything: one is missing or too old, and the registry has it. */
export function canInstallRequirements(preview: Pick<RegistryThemePreview, "requires">): boolean {
  return preview.requires.some((r) => (r.status === "missing" || r.status === "outdated") && r.in_registry);
}

/** What happened to a required module when the theme was installed with its requirements. */
export function moduleResultText(m: NonNullable<RegistryThemeInstall["modules"]>[number]): { text: string; tone: Tone } {
  switch (m.action) {
    case "installed":
      return { text: `Installed${m.version ? ` ${m.version}` : ""}, switched off`, tone: "good" };
    case "updated":
      return { text: `Updated${m.version ? ` to ${m.version}` : ""}`, tone: "good" };
    case "already_installed":
      return { text: m.status === "enabled" ? "Already installed and enabled" : "Already installed, not enabled", tone: m.status === "enabled" ? "good" : "warning" };
    default:
      return { text: "Not in the registry: install it yourself", tone: "bad" };
  }
}
