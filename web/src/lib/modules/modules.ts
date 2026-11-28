import type { ConfigFieldSpec, EventTypeInfo, ModuleExtensions, ModulePermission, ModuleSummary, ModuleTheme, UiBlock } from "@/lib/api/types";

// --- blocks -------------------------------------------------------------------------------------------------------

export const BLOCK_TYPES = ["heading", "text", "stats", "list", "table", "tracks", "badge", "link", "button", "divider"] as const;

/** The blocks Sonara knows how to draw. Anything else (a newer protocol, a typo) is skipped, never shown raw. */
export function knownBlocks(blocks: unknown): UiBlock[] {
  if (!Array.isArray(blocks)) return [];
  return blocks.filter((b): b is UiBlock => Boolean(b) && typeof b === "object" && (BLOCK_TYPES as readonly string[]).includes(String((b as { type?: unknown }).type)));
}

export type LinkTarget = { kind: "external" | "internal"; href: string };

/** Where a module link goes: https opens in a new tab, a Sonara path routes inside the app, anything else isn't a link. */
export function linkTarget(href: string | null | undefined): LinkTarget | null {
  if (!href) return null;
  if (/^https:\/\/[^\s"'<>]+$/i.test(href)) return { kind: "external", href };
  if (href.startsWith("/") && !href.startsWith("//") && /^\/[A-Za-z0-9/_\-?=&.%]*$/.test(href)) return { kind: "internal", href };
  return null;
}

/** Track ids a page needs, in order and without repeats (tracks blocks and list items that point at a track). */
export function blockTrackIds(blocks: UiBlock[]): string[] {
  const out: string[] = [];
  for (const b of blocks) {
    if (b.type === "tracks") out.push(...b.track_ids);
    if (b.type === "list") for (const i of b.items) if (i.track_id) out.push(i.track_id);
  }
  return [...new Set(out)].slice(0, 200);
}

// --- module routes ------------------------------------------------------------------------------------------------

/** `module:<module id>:<item id>` → the app route for that sidebar destination. */
export function moduleKeyHref(key: string | null | undefined): string | null {
  const m = key?.match(/^module:([a-z0-9._-]+):([a-z0-9._-]+)$/);
  return m ? `/modules/${encodeURIComponent(m[1])}/${encodeURIComponent(m[2])}` : null;
}

// --- status ---------------------------------------------------------------------------------------------------------

export type Tone = "good" | "warning" | "bad" | "neutral";

export const STATUS_LABELS: Record<string, string> = { registered: "Registered", enabled: "Enabled", disabled: "Disabled", incompatible: "Incompatible" };
export const HEALTH_LABELS: Record<string, string> = { unknown: "Health unknown", healthy: "Healthy", degraded: "Degraded", unhealthy: "Unhealthy" };

export function statusTone(status: string): Tone {
  return status === "enabled" ? "good" : status === "incompatible" ? "bad" : status === "disabled" ? "warning" : "neutral";
}

export function healthTone(health: string): Tone {
  return health === "healthy" ? "good" : health === "degraded" ? "warning" : health === "unhealthy" ? "bad" : "neutral";
}

/** Log entries and hook deliveries. */
export function outcomeTone(status: string): Tone {
  if (["ok", "delivered", "healthy", "success"].includes(status)) return "good";
  if (["pending", "retrying", "degraded", "skipped"].includes(status)) return status === "skipped" ? "neutral" : "warning";
  if (["error", "failed", "unhealthy", "timeout"].includes(status)) return "bad";
  return "neutral";
}

// --- permissions ----------------------------------------------------------------------------------------------------

export function undecidedPermissions(permissions: ModulePermission[]): string[] {
  return permissions.filter((p) => p.status === "requested").map((p) => p.id);
}

/** Whether "Enable" can be pressed, and why not. */
export function enableState(module: Pick<ModuleSummary, "status" | "permissions" | "problems">): { can: boolean; reason: string | null } {
  if (module.status === "enabled") return { can: false, reason: "It’s already enabled." };
  if (module.status === "incompatible") return { can: false, reason: module.problems[0] ?? "It can’t run on this server." };
  const left = undecidedPermissions(module.permissions);
  if (left.length > 0) return { can: false, reason: `Grant or deny every requested permission first (${left.length} left).` };
  return { can: true, reason: null };
}

// --- settings form --------------------------------------------------------------------------------------------------

export const SECRET_MASK = "••••••";

export interface ConfigControl {
  key: string;
  title: string;
  description: string | null;
  kind: "text" | "password" | "integer" | "number" | "boolean" | "select";
  required: boolean;
  min: number | null;
  max: number | null;
  maxLength: number | null;
  options: { value: string; label: string }[];
}

/** One form control per setting, in the manifest's order. */
export function configControls(schema: Record<string, ConfigFieldSpec>): ConfigControl[] {
  return Object.entries(schema).map(([key, s]) => ({
    key,
    title: s.title,
    description: s.description ?? null,
    kind: s.enum && s.enum.length > 0 ? "select" : s.type === "boolean" ? "boolean" : s.type === "integer" ? "integer" : s.type === "number" ? "number" : s.secret ? "password" : "text",
    required: Boolean(s.required),
    min: s.minimum ?? null,
    max: s.maximum ?? null,
    maxLength: s.max_length ?? null,
    options: (s.enum ?? []).map((e) => ({ value: String(e), label: String(e) })),
  }));
}

export type ConfigDraft = Record<string, string | boolean>;

/** Form values from the stored settings (secrets stay masked; numbers become text while editing). */
export function configDraft(schema: Record<string, ConfigFieldSpec>, config: Record<string, unknown>): ConfigDraft {
  const out: ConfigDraft = {};
  for (const [key, s] of Object.entries(schema)) {
    const value = config[key] ?? s.default ?? null;
    out[key] = s.type === "boolean" ? value === true : value === null || value === undefined ? "" : String(value);
  }
  return out;
}

/** Typed values for PUT /modules/{id}/config, or the problems (checked like the server does). */
export function configBody(schema: Record<string, ConfigFieldSpec>, draft: ConfigDraft): { values: Record<string, unknown>; errors: Record<string, string> } {
  const values: Record<string, unknown> = {};
  const errors: Record<string, string> = {};
  for (const [key, s] of Object.entries(schema)) {
    const raw = draft[key];
    if (s.type === "boolean") {
      values[key] = raw === true;
      continue;
    }
    const text = typeof raw === "string" ? raw.trim() : "";
    if (text === "") {
      if (s.required) errors[key] = "Required.";
      values[key] = null;
      continue;
    }
    if (s.secret && text === SECRET_MASK) {
      values[key] = SECRET_MASK; // unchanged: the server keeps the stored secret
      continue;
    }
    let value: string | number = text;
    if (s.type === "integer" || s.type === "number") {
      const n = Number(text);
      if (!Number.isFinite(n) || (s.type === "integer" && !Number.isInteger(n))) {
        errors[key] = s.type === "integer" ? "Use a whole number." : "Use a number.";
        continue;
      }
      if (s.minimum !== null && s.minimum !== undefined && n < s.minimum) errors[key] = `At least ${s.minimum}.`;
      else if (s.maximum !== null && s.maximum !== undefined && n > s.maximum) errors[key] = `At most ${s.maximum}.`;
      value = n;
    } else {
      if (s.max_length && text.length > s.max_length) errors[key] = `At most ${s.max_length} characters.`;
      if (s.pattern && !errors[key]) {
        try {
          if (!new RegExp(`^(?:${s.pattern})$`).test(text)) errors[key] = "Doesn’t have the expected format.";
        } catch {
          // A pattern the browser can't read is left to the server.
        }
      }
    }
    if (s.enum && s.enum.length > 0) {
      const match = s.enum.find((e) => String(e) === String(value));
      if (match === undefined) errors[key] = `Choose one of ${s.enum.join(", ")}.`;
      else value = match;
    }
    if (!errors[key]) values[key] = value;
  }
  return { values, errors };
}

// --- themes -----------------------------------------------------------------------------------------------------------

/** Theme color names → the CSS variables they set. */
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
};

/** CSS variables for a theme's colors (only valid #rrggbb values; unknown names are ignored). */
export function themeVariables(colors: Record<string, string>): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [name, color] of Object.entries(colors)) {
    if (!/^#[0-9a-f]{6}$/i.test(color)) continue;
    for (const v of THEME_VARIABLES[name] ?? []) out[v] = color.toLowerCase();
  }
  return out;
}

export const ALL_THEME_VARIABLES = [...new Set(Object.values(THEME_VARIABLES).flat())];

/** `<module_id>:<theme_id>` from preferences, or null. */
export function parseThemeKey(value: unknown): { moduleId: string; themeId: string } | null {
  if (typeof value !== "string") return null;
  const i = value.indexOf(":");
  if (i <= 0 || i === value.length - 1) return null;
  return { moduleId: value.slice(0, i), themeId: value.slice(i + 1) };
}

/** The chosen theme if its module is still enabled and still offers it; otherwise null (the default look). */
export function findTheme(extensions: ModuleExtensions[] | undefined, key: unknown): { theme: ModuleTheme; module: ModuleExtensions["module"] } | null {
  const parsed = parseThemeKey(key);
  if (!parsed || !extensions) return null;
  const entry = extensions.find((e) => e.module.id === parsed.moduleId);
  const theme = entry?.themes.find((t) => t.id === parsed.themeId);
  return entry && theme ? { theme, module: entry.module } : null;
}

// --- events -----------------------------------------------------------------------------------------------------------

export const EVENT_LABELS: Record<string, string> = {
  "track.discovered": "A new track is found",
  "track.imported": "A track is imported",
  "track.identification_requested": "A track needs identifying",
  "track.metadata_updated": "Track details change",
  "track.analysis_completed": "Audio analysis finishes",
  "track.duplicate_detected": "A duplicate is found",
  "library.scan_requested": "A library scan starts",
  "library.scan_completed": "A library scan finishes",
  "download.requested": "A download is requested",
  "download.completed": "A download finishes",
  "playlist.created": "You create a playlist",
  "playlist.updated": "Your playlist changes",
  "playlist.sync_completed": "A synced playlist updates",
  "playback.started": "You start playing a track",
  "playback.completed": "You finish or skip a track",
  "discovery.requested": "Your mixes are built",
  "rewind.generated": "Your Rewind is ready",
  "user.created": "A user account is created",
  "system.started": "Sonara starts",
};

export function eventLabel(type: string): string {
  return EVENT_LABELS[type] ?? type;
}

/** "Your activity" (scope user) and "Library and system" (everything else), each in the server's order. */
export function groupEvents(items: EventTypeInfo[]): { user: string[]; system: string[] } {
  return { user: items.filter((i) => i.scope === "user").map((i) => i.type), system: items.filter((i) => i.scope !== "user").map((i) => i.type) };
}
