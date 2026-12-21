import type { ConfigFieldSpec, EventTypeInfo, ModuleAssets, ModuleExtensions, ModulePermission, ModuleSummary, ModuleTheme, UiBlock, UiInnerBlock } from "@/lib/api/types";

// --- blocks -------------------------------------------------------------------------------------------------------

export const INNER_BLOCK_TYPES = [
  "heading",
  "text",
  "stats",
  "list",
  "table",
  "tracks",
  "badge",
  "link",
  "button",
  "divider",
  // Phase 26
  "chips",
  "properties",
  "progress",
  "callout",
  "albums",
  "artists",
  "input",
] as const;
export const BLOCK_TYPES = [...INNER_BLOCK_TYPES, "columns"] as const;

function typed(b: unknown, types: readonly string[]): boolean {
  return Boolean(b) && typeof b === "object" && types.includes(String((b as { type?: unknown }).type));
}

/** Blocks allowed inside `columns`: every known block except columns themselves. */
export function knownInnerBlocks(blocks: unknown): UiInnerBlock[] {
  if (!Array.isArray(blocks)) return [];
  return blocks.filter((b): b is UiInnerBlock => typed(b, INNER_BLOCK_TYPES));
}

/**
 * The blocks Sonara knows how to draw. Anything else (a newer protocol, a typo) is skipped, never shown raw.
 * `columns` keep two or three lists of inner blocks (no columns inside columns); other shapes are skipped.
 */
export function knownBlocks(blocks: unknown): UiBlock[] {
  if (!Array.isArray(blocks)) return [];
  const out: UiBlock[] = [];
  for (const b of blocks) {
    if (!typed(b, BLOCK_TYPES)) continue;
    if ((b as { type: string }).type !== "columns") {
      out.push(b as UiBlock);
      continue;
    }
    const columns = (b as { columns?: unknown }).columns;
    if (!Array.isArray(columns) || columns.length < 2 || columns.length > 3) continue;
    out.push({ type: "columns", columns: columns.map((c) => knownInnerBlocks(c)) });
  }
  return out;
}

/** Every block, with the inner blocks of columns in reading order (left column first). */
export function flatBlocks(blocks: UiBlock[]): UiInnerBlock[] {
  return blocks.flatMap((b) => (b.type === "columns" ? b.columns.flat() : [b]));
}

/** Album or artist ids a page shows as cards, in order and without repeats. */
export function blockEntityIds(blocks: UiBlock[], kind: "albums" | "artists"): string[] {
  const out: string[] = [];
  for (const b of flatBlocks(blocks)) {
    if (kind === "albums" && b.type === "albums") out.push(...b.album_ids);
    if (kind === "artists" && b.type === "artists") out.push(...b.artist_ids);
  }
  // GET /albums?ids= and GET /artists?ids= take up to 50.
  return [...new Set(out)].slice(0, 50);
}

/** A progress block's share as a whole percentage (0–100), for the bar and its accessible value. */
export function progressPercent(value: number, max: number): number {
  if (!Number.isFinite(value) || !Number.isFinite(max) || max <= 0) return 0;
  return Math.round(Math.min(1, Math.max(0, value / max)) * 100);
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
  for (const b of flatBlocks(blocks)) {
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

// --- custom components and static modules (Phase 26) -----------------------------------------------------------------

/** What granting `ui:custom_code` means, in plain words, wherever an administrator decides on it. */
export const CUSTOM_CODE_EXPLANATION =
  "Its own code runs in people’s browsers in a sandbox without network access, from the files listed in its manifest. It can’t reach Sonara’s pages, anyone’s account or the internet; it only gets what each component’s capabilities allow.";

/** A plain-words explanation for permissions that need more than their one-line description. */
export function permissionExplanation(id: string): string | null {
  return id === "ui:custom_code" ? CUSTOM_CODE_EXPLANATION : null;
}

/** Interface-only modules: no service, no entrypoint, no connection details. */
export function isStaticModule(module: { runtime?: string | null }): boolean {
  return module.runtime === "static";
}

export const COMPONENT_TARGET_LABELS: Record<string, string> = {
  embed: "Embedded in pages, cards, panels and slots",
  seek_bar: "Seek bar",
  visualizer: "Visualizer (Now Playing and full screen)",
  artwork: "Now Playing artwork",
  background: "Page background",
};

export const COMPONENT_CAPABILITY_LABELS: Record<string, string> = {
  "playback.state": "what’s playing",
  "track.waveform": "the playing track’s waveform",
  "audio.spectrum": "frequency bands of the music",
  "audio.analysis": "levels, frequency bands, waveform and beats of the music (never the sound itself)",
  "playback.control": "play, pause, skip and seek",
  navigate: "open Sonara pages",
  "module.actions": "run its actions",
  storage: "keep small values per person",
};

/** Whether a module's files (custom components, presets for the Visualizer) are here, for administrators; null when it declares none. */
export function assetsState(module: { status: string; assets?: ModuleAssets }): { text: string; tone: Tone } | null {
  const a = module.assets;
  if (!a || a.declared === 0) return null;
  const files = `${a.declared} file${a.declared === 1 ? "" : "s"}`;
  if (!a.allowed) return { text: "Not downloaded: the permission for them (ui:custom_code, or visualizer:extend for presets) isn’t granted.", tone: "neutral" };
  if (a.error) return { text: "The files couldn’t be downloaded; its components stay off, and its presets as they were, until a reload works.", tone: "bad" };
  if (a.stored >= a.declared) return { text: `All ${files} are here and checked.`, tone: "good" };
  if (module.status !== "enabled") return { text: `The ${files} are downloaded and checked when the module is enabled.`, tone: "neutral" };
  return { text: `${a.stored} of ${files} are here; its components stay off, and its presets as they were, until all of them are.`, tone: "warning" };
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

// The token → CSS variable mapping is shared with installed themes (Phase 25).
export { ALL_THEME_VARIABLES, THEME_VARIABLES, themeVariables } from "@/lib/theme/themes";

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

/** Phase 27: a module secret an administrator enters (the one the module was started with), checked like the server. */
export function secretProblem(value: string): string | null {
  const v = value.trim();
  if (!v) return null;
  if (v.length < 32) return "Use at least 32 characters (for example from `openssl rand -base64 32`).";
  if (v.length > 200) return "Use at most 200 characters.";
  if (!/^[A-Za-z0-9_\-+/=.~]+$/.test(v)) return "Use letters, digits and - _ + / = . ~ only.";
  return null;
}

/** Phase 27: the manifest's network field in a few words ("Needs network access"), or null when the server didn't say. */
export function networkLabel(network: { required: boolean } | null | undefined, runtime?: string | null): string | null {
  if (!network) return null;
  if (runtime === "static") return "No service, so no network access";
  return network.required ? "Needs network access" : "Says it doesn’t need network access";
}
