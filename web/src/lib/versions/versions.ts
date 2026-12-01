import type { ApiTrack, Similarity, TrackVersionType, VersionEvidence, VersionPreferences, VersionType } from "@/lib/api/types";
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

/** How a speed or pitch change reads: "25% faster", "20% slower", "3 semitones higher". */
export function changeWords(transform: unknown, ratio: unknown, semitones: unknown): string {
  if (transform === "pitch" && typeof semitones === "number" && semitones !== 0) {
    const n = Math.abs(Math.round(semitones * 10) / 10);
    return `${n} semitone${n === 1 ? "" : "s"} ${semitones > 0 ? "higher" : "lower"}`;
  }
  if (typeof ratio !== "number" || ratio <= 0) return "a speed change";
  const pct = Math.round(Math.abs(ratio - 1) * 100);
  const speed = `${pct}% ${ratio > 1 ? "faster" : "slower"}`;
  return transform === "resample" ? `${speed}, pitch moved with it` : transform === "stretch" ? `${speed}, same pitch` : speed;
}

const MB_LINKS: Record<string, string> = { remix: "a remix of", edit: "an edit of", "DJ-mix": "a DJ-mix of", "mashes up": "a mash-up of" };

/** The evidence behind a suggested link, in plain words. */
export function evidenceWords(evidence: unknown, method?: string | null): string[] {
  const out: string[] = [];
  const e = evidence && typeof evidence === "object" && !Array.isArray(evidence) ? (evidence as Record<string, unknown>) : {};
  if (e.found_by === "isrc") out.push("Found by its ISRC or MusicBrainz recording, not its title");
  if (e.found_by === "audio") out.push("Found by sound among the artist’s recordings");
  if (typeof e.isrc === "string") out.push(`Same ISRC (${e.isrc})`);
  if (typeof e.musicbrainz_recording === "string" && !e.musicbrainz_link) out.push("Same MusicBrainz recording");
  if (typeof e.musicbrainz_link === "string") out.push(`MusicBrainz says it’s ${MB_LINKS[e.musicbrainz_link] ?? "made from"} this recording`);
  if (typeof e.musicbrainz_work_id === "string" || typeof e.iswc === "string") out.push(typeof e.iswc === "string" ? `The file’s tags name the work (ISWC ${e.iswc})` : "The file’s tags name the MusicBrainz work");
  if (typeof e.mashup_title === "string") out.push(`The mashup’s title names this song (“${e.mashup_title}”)`);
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
  if (e.audio && typeof e.audio === "object") {
    const a = e.audio as { transform?: string; ratio?: number; semitones?: number; score?: number };
    out.push(`Matches by sound once the change is undone (${changeWords(a.transform, a.ratio, a.semitones)}${typeof a.score === "number" ? `, ${Math.round(a.score * 100)}%` : ""})`);
  }
  if ((e.musicbrainz || method === "musicbrainz") && !e.musicbrainz_link && !e.musicbrainz_work_id) out.push("MusicBrainz links them");
  // Phase 33: links made when an original (or another version) arrived, or was found in the library.
  if (method === "acquired_original") out.push("Acquired as its original");
  else if (method === "library_original") out.push("Found in the library as its original");
  else if (method === "acquired_version") out.push("Acquired as another version of it");
  if (out.length === 0 && (method === "title" || e.title)) out.push("Only the title matches");
  else if (e.title && typeof e.title === "string" && !e.mashup_title) out.unshift(`Same song title (“${e.title}”)`);
  if (e.text_only && out.length > 0) out.push("Only text so far, so it waits for review");
  if (out.length === 0 && method === "user") out.push("Linked by a person");
  return out;
}

/** What Sonara measured between two recordings, in plain words (one line per measurement). */
export function similarityWords(items: Similarity[] | null | undefined): string[] {
  const out: string[] = [];
  for (const s of items ?? []) {
    const d = s.details ?? {};
    const pct = `${Math.round(s.score * 100)}%`;
    if (s.method === "fingerprint") out.push(`Audio fingerprints: ${pct} alike${s.score >= 0.85 ? " (the same recording)" : ""}`);
    else if (s.method === "tempo") {
      const ratio = typeof d.bpm_ratio === "number" ? d.bpm_ratio : null;
      out.push(`Tempo and key: ${ratio ? changeWords(d.kind === "nightcore" || d.kind === "daycore" ? "resample" : "stretch", ratio, 0) : "a speed change"}, like a ${String(d.kind ?? "speed").replace(/_/g, " ")} edit`);
    } else if (s.method === "fp_adjusted") {
      const change = changeWords(d.transform, d.ratio, d.semitones);
      out.push(d.match === true || (d.match === undefined && s.score >= 0.64) ? `Compared by sound after undoing a change (${change}): matches, ${pct}` : `Compared by sound after undoing a change (${change}): no match`);
    }
  }
  return out;
}

const ORIGINS: Record<string, string> = {
  title: "Title",
  source_title: "Source title",
  tags: "Tags",
  musicbrainz: "MusicBrainz",
  provider: "Last.fm tags",
  audio: "The audio",
  module: "A module",
  user: "A person",
};

/** Where a version type came from, in plain words ("Title: (Nightcore) · 80%"). */
export function sourceWords(sources: VersionEvidence[] | null | undefined, moduleNames: Record<string, string> = {}): string[] {
  return (sources ?? []).map((e) => {
    const who = e.origin === "module" && e.module_id ? (moduleNames[e.module_id] ?? e.module_id) : (ORIGINS[e.origin] ?? e.origin);
    // Last.fm evidence already says where it's from ("Last.fm tag: nightcore")
    const what = e.origin === "provider" && e.evidence ? e.evidence : who + (e.evidence ? `: ${e.evidence}` : "");
    return [what, `${Math.round(e.confidence * 100)}%`].join(" · ");
  });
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

/** "vaporwave, phonk remix" → ["vaporwave", "phonk remix"]: a custom version type's keywords (the server checks each). */
export function splitKeywords(text: string): string[] {
  const out: string[] = [];
  for (const part of text.split(",")) {
    const word = part.trim().replace(/\s+/g, " ");
    if (word && !out.some((w) => w.toLowerCase() === word.toLowerCase())) out.push(word);
  }
  return out;
}
