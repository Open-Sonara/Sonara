import type { ApiTrack, TrackVersionType, VersionPreferences, VersionType } from "@/lib/api/types";
import { formatDuration } from "@/lib/utils/format";

/** Confirmed types first, then suggestions; within each, by category then name. Rejected ones are never shown. */
export function orderedBadges(types: TrackVersionType[], catalog: VersionType[] = []): TrackVersionType[] {
  const order = ["original", "performance", "arrangement", "edit", "derivative", "release", "other"];
  const cat = (slug: string) => {
    const c = catalog.find((t) => t.slug === slug)?.category ?? "other";
    const i = order.indexOf(c);
    return i === -1 ? order.length : i;
  };
  const rank = (s: string) => (s === "confirmed" ? 0 : s === "suggested" ? 1 : 2);
  return types
    .filter((t) => t.status !== "rejected")
    .slice()
    .sort((a, b) => rank(a.status) - rank(b.status) || cat(a.slug) - cat(b.slug) || a.slug.localeCompare(b.slug));
}

export function typeName(slug: string, catalog: VersionType[] = []): string {
  return catalog.find((t) => t.slug === slug)?.name ?? slug.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());
}

/** The evidence behind a suggested link, in plain words. */
export function evidenceWords(evidence: unknown, method?: string | null): string[] {
  const out: string[] = [];
  const e = evidence && typeof evidence === "object" && !Array.isArray(evidence) ? (evidence as Record<string, unknown>) : {};
  if (e.same_artist) out.push("Same artist");
  if (Array.isArray(e.original_artist_named) && e.original_artist_named.length > 0) out.push(`The title names the original artist (${(e.original_artist_named as string[]).join(", ")})`);
  if (e.tempo && typeof e.tempo === "object") {
    const t = e.tempo as { kind?: string; bpm_ratio?: number };
    const pct = typeof t.bpm_ratio === "number" ? Math.round((t.bpm_ratio - 1) * 100) : null;
    // Nightcore and daycore move the pitch with the tempo; sped up and slowed edits keep it.
    const what = t.kind === "nightcore" || t.kind === "daycore" ? "Tempo and pitch changed together" : "The tempo changed";
    out.push(`${what}${pct !== null ? ` (${pct > 0 ? "+" : ""}${pct}%)` : ""}, like a ${(t.kind ?? "speed").replace(/_/g, " ")} edit`);
  }
  if (typeof e.fingerprint === "number") out.push(`The audio fingerprints match (${Math.round(e.fingerprint * 100)}%)`);
  if (e.musicbrainz || e.musicbrainz_work_id || method === "musicbrainz") out.push("MusicBrainz links them");
  // Phase 33: links made when an original (or another version) arrived, or was found in the library.
  if (method === "acquired_original") out.push("Acquired as its original");
  else if (method === "library_original") out.push("Found in the library as its original");
  else if (method === "acquired_version") out.push("Acquired as another version of it");
  if (out.length === 0 && (method === "title" || e.title)) out.push("Only the title matches");
  else if (e.title && typeof e.title === "string") out.unshift(`Same song title (“${e.title}”)`);
  if (out.length === 0 && method === "user") out.push("Linked by a person");
  return out;
}

export function confidenceText(confidence: number | null | undefined): string {
  return typeof confidence === "number" ? `${Math.round(confidence * 100)}% confident` : "";
}

export const CREDIT_ROLES: { value: string; label: string }[] = [
  { value: "original_artist", label: "Original artist" },
  { value: "performer", label: "Performer" },
  { value: "cover_artist", label: "Cover artist" },
  { value: "remixer", label: "Remixer" },
  { value: "editor", label: "Editor" },
  { value: "producer", label: "Producer" },
  { value: "featured", label: "Featured" },
  { value: "composer", label: "Composer" },
  { value: "songwriter", label: "Songwriter" },
  { value: "arranger", label: "Arranger" },
  { value: "uploader", label: "Uploader" },
  { value: "source_channel", label: "Source channel" },
];

export function roleLabel(role: string): string {
  return CREDIT_ROLES.find((r) => r.value === role)?.label ?? role.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());
}

/** Side-by-side rows for comparing two recordings. */
export function compareRows(a: ApiTrack, b: ApiTrack, catalog: VersionType[] = []): { label: string; a: string; b: string; differs: boolean }[] {
  const types = (t: ApiTrack) => ((t.version_types ?? []).length ? (t.version_types ?? []).map((s) => typeName(s, catalog)).join(", ") : "Original");
  const fmt = (t: ApiTrack) => [t.format?.codec?.toUpperCase(), t.format?.bitrate_kbps ? `${t.format.bitrate_kbps} kbps` : null, t.format?.lossless ? "lossless" : null].filter(Boolean).join(" · ");
  const rows: [string, (t: ApiTrack) => string][] = [
    ["Version", types],
    ["Artists", (t) => t.artists.map((x) => x.name).join(", ") || "—"],
    ["Album", (t) => t.album?.title ?? "—"],
    ["Duration", (t) => formatDuration(t.duration_ms / 1000)],
    ["Year", (t) => (t.year ? String(t.year) : "—")],
    ["Format", (t) => fmt(t) || "—"],
    ["Genres", (t) => (t.genres ?? []).map((g) => g.name).join(", ") || "—"],
  ];
  return rows.map(([label, f]) => ({ label, a: f(a), b: f(b), differs: f(a) !== f(b) }));
}

/**
 * Keeps recordings of the same song apart in a shuffled order: each pick prefers an item whose song was last placed
 * at least `gap` positions ago, else the one placed longest ago. Nothing is dropped; `fixed` leading items stay first.
 */
export function spreadVersions<T>(items: readonly T[], key: (item: T) => string | null | undefined, gap = 8, fixed = 0): T[] {
  const out = items.slice(0, fixed);
  const last = new Map<string, number>();
  out.forEach((item, i) => {
    const k = key(item);
    if (k) last.set(k, i);
  });
  const pending = items.slice(fixed);
  while (pending.length) {
    const pos = out.length;
    let pick = -1;
    let bestDistance = -1;
    for (let i = 0; i < pending.length; i++) {
      const k = key(pending[i]);
      const at = k ? last.get(k) : undefined;
      if (at === undefined || pos - at >= gap) {
        pick = i;
        break;
      }
      if (pos - at > bestDistance) {
        bestDistance = pos - at;
        pick = i;
      }
    }
    const [item] = pending.splice(pick, 1);
    const k = key(item);
    if (k) last.set(k, pos);
    out.push(item);
  }
  return out;
}

/** Client-side checks matching the server's rules. */
export function preferenceProblems(p: VersionPreferences): Record<string, string> {
  const errors: Record<string, string> = {};
  if (p.mode === "prefer_types" && p.preferred_types.length === 0) errors.preferred_types = "Choose at least one type to prefer.";
  const both = p.preferred_types.filter((t) => p.excluded_types.includes(t));
  if (both.length > 0) errors.excluded_types = "A type can’t be both preferred and excluded.";
  return errors;
}

// The separate-versions preference, read by the player's shuffle (outside React).
let separate = false;
export function setSeparateVersions(on: boolean): void {
  separate = on;
}
export function separateVersionsOn(): boolean {
  return separate;
}
