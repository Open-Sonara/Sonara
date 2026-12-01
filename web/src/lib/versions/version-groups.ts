/**
 * Phase 33: the track page's Other Versions in groups (§48.13): originals, covers, remixes, nightcore and sped up,
 * acoustic, live, instrumental, and everything else. A recording goes to the first group one of its types names.
 */
import type { VersionType } from "@/lib/api/types";

export type VersionGroupKey = "originals" | "covers" | "remixes" | "speed" | "acoustic" | "live" | "instrumental" | "other";

export const VERSION_GROUPS: { key: VersionGroupKey; label: string; types: string[] }[] = [
  { key: "originals", label: "Original recordings", types: [] },
  { key: "covers", label: "Covers", types: ["cover", "translation"] },
  { key: "remixes", label: "Remixes", types: ["remix", "mashup", "medley", "extended_mix"] },
  { key: "speed", label: "Nightcore and speed edits", types: ["nightcore", "sped_up", "daycore", "slowed", "slowed_reverb", "8d_audio"] },
  { key: "acoustic", label: "Acoustic versions", types: ["acoustic", "piano", "unplugged"] },
  { key: "live", label: "Live performances", types: ["live"] },
  { key: "instrumental", label: "Instrumental arrangements", types: ["instrumental", "karaoke", "orchestral", "music_box", "chiptune", "lofi", "vocal_arrangement"] },
  { key: "other", label: "Other related recordings", types: [] },
];

const PLAIN = new Set(["original", "remastered", "explicit", "clean", "radio_edit"]);

/** Which group a recording belongs to, from its relation and version types (and the catalog's categories). */
export function versionGroup(entry: { relation: string; types: string[] }, catalog: Pick<VersionType, "slug" | "category">[] = []): VersionGroupKey {
  const kinds = entry.types.filter((t) => !PLAIN.has(t));
  if (entry.relation === "original" || kinds.length === 0) return "originals";
  for (const group of VERSION_GROUPS) {
    if (group.types.some((t) => kinds.includes(t))) return group.key;
  }
  // Types from administrators and modules: by their category.
  const categories = new Set(kinds.map((t) => catalog.find((c) => c.slug === t)?.category));
  if (categories.has("edit")) return "speed";
  if (categories.has("derivative")) return "remixes";
  if (categories.has("arrangement")) return "instrumental";
  return "other";
}

/** The groups that have recordings, in order, each with its entries (input order kept). */
export function groupVersions<T extends { relation: string; types: string[] }>(entries: T[], catalog: Pick<VersionType, "slug" | "category">[] = []): { key: VersionGroupKey; label: string; items: T[] }[] {
  const buckets = new Map<VersionGroupKey, T[]>();
  for (const entry of entries) {
    const key = versionGroup(entry, catalog);
    buckets.set(key, [...(buckets.get(key) ?? []), entry]);
  }
  return VERSION_GROUPS.filter((g) => buckets.has(g.key)).map((g) => ({ key: g.key, label: g.label, items: buckets.get(g.key)! }));
}
