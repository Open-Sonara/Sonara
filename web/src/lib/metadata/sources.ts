import type { ChangeEntry, ChangeSet, MetadataField, UndoConflict } from "@/lib/api/types";

export type SourceTone = "edited" | "tags" | "inferred" | "provider";

const SOURCE_NAMES: Record<string, { badge: string; name: string; tone: SourceTone }> = {
  user: { badge: "Edited", name: "Your edits", tone: "edited" },
  embedded: { badge: "From tags", name: "File tags", tone: "tags" },
  filename: { badge: "From filename", name: "File name", tone: "inferred" },
  inferred: { badge: "Guessed", name: "Guesses", tone: "inferred" },
  musicbrainz: { badge: "From MusicBrainz", name: "MusicBrainz", tone: "provider" },
  lastfm: { badge: "From Last.fm tags", name: "Last.fm tags", tone: "provider" },
  coverartarchive: { badge: "From Cover Art Archive", name: "Cover Art Archive", tone: "provider" },
  analysis: { badge: "From analysis", name: "Audio analysis", tone: "inferred" },
  rules: { badge: "Inferred", name: "Rules", tone: "inferred" },
  title: { badge: "From the title", name: "The title", tone: "inferred" },
};

/** The small badge next to a field: where its current value came from. Null when the field has no value or source. */
export function sourceBadge(field: Pick<MetadataField, "source"> | undefined): { label: string; tone: SourceTone } | null {
  const source = field?.source;
  if (!source) return null;
  const known = SOURCE_NAMES[source];
  return known ? { label: known.badge, tone: known.tone } : { label: `From ${source.replace(/_/g, " ")}`, tone: "provider" };
}

export function sourceName(source: string): string {
  return SOURCE_NAMES[source]?.name ?? source.replace(/_/g, " ");
}

/** Accessible description of a lock toggle. */
export function lockDescription(locked: boolean, willLock = false): string {
  if (willLock) return "Will be locked when you save: scans won’t change it.";
  return locked ? "Locked: scans and enrichment won’t change it. Unlock to follow the files again." : "Not locked: follows your files and other sources.";
}

export const FIELD_LABELS: Record<string, string> = {
  title: "Title",
  artists: "Artists",
  featured_artists: "Featured artists",
  album: "Album",
  album_artist: "Album artist",
  track_number: "Track number",
  disc_number: "Disc number",
  year: "Year",
  explicit: "Explicit",
  isrc: "ISRC",
  composer: "Composer",
  genres: "Genres",
  release_year: "Release year",
  release_date: "Release date",
  original_year: "Original year",
  label: "Label",
  album_type: "Type",
  compilation: "Compilation",
  artwork: "Artwork",
  name: "Name",
  sort_name: "Sort name",
  moods: "Moods",
  activities: "Activities",
  languages: "Languages",
};

export function fieldLabel(field: string): string {
  if (FIELD_LABELS[field]) return FIELD_LABELS[field];
  const words = field.replace(/_/g, " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

export const CHANGE_ACTION_LABELS: Record<string, string> = {
  edit: "Edit",
  bulk_edit: "Bulk edit",
  merge: "Merge",
  undo: "Undo",
  enrich: "MusicBrainz",
};

export function changeActionLabel(action: string): string {
  return CHANGE_ACTION_LABELS[action] ?? action.replace(/_/g, " ");
}

/** Why a change set can't be undone (or null when it can). */
export function undoBlockedReason(cs: Pick<ChangeSet, "action" | "undoable" | "undone_at">): string | null {
  if (cs.undone_at) return "Already undone";
  if (cs.action === "merge") return "Merges can’t be undone";
  if (cs.action === "enrich") return "Lock or edit fields, or reject the match";
  if (!cs.undoable) return "Can’t be undone";
  return null;
}

const named = (x: unknown): string | null => {
  if (x === null || x === undefined) return null;
  if (typeof x === "string" || typeof x === "number") return String(x);
  if (typeof x === "boolean") return x ? "Yes" : "No";
  if (typeof x === "object") {
    const o = x as Record<string, unknown>;
    if (Array.isArray(o.names)) return (o.names as unknown[]).map(String).filter(Boolean).join(", ");
    if (typeof o.title === "string") return o.album_artist ? `${o.title} (${String(o.album_artist)})` : o.title;
    if (typeof o.name === "string") return o.name;
  }
  return null;
};

/** A history value in plain words ("—" for empty). Genre ids are named with `genreName` when given. */
export function formatChangeValue(field: string, value: unknown, genreName?: (id: string) => string | undefined): string {
  if (value === null || value === undefined || value === "") return "—";
  if (field === "genres" && Array.isArray(value) && genreName) {
    const names = value.map((v) => (typeof v === "string" ? (genreName(v) ?? "a removed genre") : (named(v) ?? JSON.stringify(v))));
    return names.length ? names.join(", ") : "—";
  }
  if (field === "explicit" && typeof value === "boolean") return value ? "Explicit" : "Clean";
  if (field === "artwork") return value ? "Custom image" : "From files";
  if (Array.isArray(value)) {
    const parts = value.map((v) => named(v) ?? JSON.stringify(v));
    return parts.length ? parts.join(", ") : "—";
  }
  return named(value) ?? JSON.stringify(value);
}

/** "Lock added" / "Lock removed" / null when the lock didn't change. */
export function lockChange(entry: Pick<ChangeEntry, "old_locked" | "new_locked">): string | null {
  if (entry.old_locked === entry.new_locked || entry.new_locked === null || entry.old_locked === null) return null;
  return entry.new_locked ? "Locked" : "Unlocked";
}

export function conflictMessage(conflict: UndoConflict): string {
  return `${fieldLabel(conflict.field)} (${conflict.entity_type}): ${conflict.reason}`;
}
