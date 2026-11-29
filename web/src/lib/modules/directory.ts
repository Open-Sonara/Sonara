import type { DirectoryEntry, ModuleDirectory, SecurityReview } from "@/lib/api/types";
import type { Tone } from "./modules";

export const MODULE_DIRECTORIES_DOCS = "https://github.com/Open-Sonara/Sonara-Docs/blob/main/MODULES.md#module-directories";
export const PROJECT_DIRECTORIES = {
  official: "https://raw.githubusercontent.com/Open-Sonara/Sonara-Modules/main/registry.json",
  community: "https://raw.githubusercontent.com/Open-Sonara/Sonara-Registry/main/registry.json",
} as const;
export const DIRECTORY_SETTINGS = { registry: "SONARA_REGISTRY_URL", official: "SONARA_OFFICIAL_MODULES_URL", community: "SONARA_COMMUNITY_MODULES_URL" } as const;

/** Phase 25: the Sonara registry (modules, themes and templates in one signed index), and the project's values. */
export const PROJECT_REGISTRY = {
  url: "https://raw.githubusercontent.com/Open-Sonara/Sonara-Registry/main/registry.json",
  publicKey: "On9oem6eztY1RJrXERwLe7Vvu5dPBvmMs+63A0OsP9g=",
  settings: ["SONARA_REGISTRY_URL", "SONARA_REGISTRY_PUBLIC_KEY", "SONARA_OFFICIAL_PUBLIC_KEY"],
} as const;

export const DIRECTORY_TITLES = { registry: "Sonara registry", official: "Official directory", community: "Community directory" } as const;

/** The directory a module install (or preview) names: the entry's own (the Sonara registry, or an older directory). */
export function installDirectory(directory: string): "registry" | "official" | "community" | undefined {
  return directory === "registry" || directory === "official" || directory === "community" ? directory : undefined;
}

/** Where an entry comes from: Official only when the official directory's signature was verified. */
export function sourceBadge(entry: Pick<DirectoryEntry, "official" | "directory">): { label: string; tone: Tone } {
  if (entry.official) return { label: "Official", tone: "good" };
  if (entry.directory === "official") return { label: "From the official directory (unverified)", tone: "warning" };
  return { label: "Community", tone: "neutral" };
}

export function reviewBadge(review: SecurityReview | null | undefined): { label: string; tone: Tone } {
  switch (review?.status) {
    case "reviewed":
      return { label: "Security reviewed", tone: "good" };
    case "flagged":
      return { label: "Flagged in review", tone: "bad" };
    default:
      return { label: "Not reviewed", tone: "neutral" };
  }
}

/** library_scanner → "Library scanner". */
export function humanizeCategory(slug: string): string {
  const words = slug.replace(/[_-]+/g, " ").trim();
  return words ? words[0].toUpperCase() + words.slice(1) : slug;
}

/** Why an entry can't be installed here (from its newest release), or null when it can. */
export function compatibilityText(entry: Pick<DirectoryEntry, "compatible" | "releases">): string | null {
  if (entry.compatible) return null;
  const problems = entry.releases[0]?.problems ?? [];
  return `Not compatible with this server${problems.length ? `: ${problems.join(" ")}` : "."}`;
}

export interface DirectoryStatus {
  title: string;
  /** Not set up, Signed, or Unverified… */
  state: string;
  tone: Tone;
  /** A warning to show (download error, with the copy it falls back to). */
  warning: string | null;
}

/** The status line for one directory. `formatDate` turns `fetched_at` into words. */
export function directoryStatus(dir: ModuleDirectory, formatDate: (iso: string) => string = (iso) => iso): DirectoryStatus {
  const title = DIRECTORY_TITLES[dir.kind] ?? dir.kind;
  if (!dir.configured) return { title, state: `Not set up (${DIRECTORY_SETTINGS[dir.kind]})`, tone: "neutral", warning: null };
  const state = dir.verified
    ? "Signed"
    : `Unverified: no signing key is configured${dir.kind === "official" ? ", so its modules aren’t marked Official" : dir.kind === "registry" ? ", so its entries aren’t marked Official" : ""}`;
  let warning: string | null = null;
  if (dir.error) warning = dir.module_count > 0 && dir.fetched_at ? `${dir.error} Showing the copy from ${formatDate(dir.fetched_at)}.` : dir.error;
  return { title, state, tone: dir.verified ? "good" : "warning", warning };
}

export type SourceFilter = "all" | "official" | "community";

/** Official modules first, then by name; filtered by text, category and source. */
export function visibleEntries(entries: DirectoryEntry[], filter: { q: string; category: string; source: SourceFilter }): DirectoryEntry[] {
  const q = filter.q.trim().toLowerCase();
  return entries
    .filter((e) => !q || [e.name, e.id, e.author, e.description].some((v) => v?.toLowerCase().includes(q)))
    .filter((e) => !filter.category || e.categories.includes(filter.category))
    .filter((e) => filter.source === "all" || (filter.source === "official" ? e.official || e.directory === "official" : !e.official && e.directory !== "official"))
    .sort((a, b) => Number(b.official) - Number(a.official) || Number(b.directory === "official") - Number(a.directory === "official") || a.name.localeCompare(b.name));
}

export function categoriesOf(entries: DirectoryEntry[]): string[] {
  return [...new Set(entries.flatMap((e) => e.categories))].sort();
}

/** https links only (opened in a new tab). */
export function safeLink(url: string | null | undefined): string | null {
  return url && /^https:\/\/\S+$/i.test(url) ? url : null;
}

/** "Sonara 1.0.0 to 1.4.0", "Sonara 1.0.0 and newer", "API 1". */
export function supportedText(r: { sonara_api_version: string; minimum_sonara_version: string | null; maximum_sonara_version: string | null }): string {
  const range = r.minimum_sonara_version && r.maximum_sonara_version ? `Sonara ${r.minimum_sonara_version} to ${r.maximum_sonara_version}` : r.minimum_sonara_version ? `Sonara ${r.minimum_sonara_version} and newer` : r.maximum_sonara_version ? `Sonara up to ${r.maximum_sonara_version}` : "Any Sonara version";
  return `${range} · module API ${r.sonara_api_version}`;
}
