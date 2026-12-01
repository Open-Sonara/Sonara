import type {
  InboxCandidate,
  InboxItem,
  InboxMode,
  InboxOperation,
  InboxRule,
  InboxRuleField,
  InboxRun,
  InboxTemplateKind,
  InboxUsage,
  InboxUsageDestination,
  InboxWatch,
  LibraryRoot,
} from "@/lib/api/types";
import { formatBytes } from "@/lib/utils/format";
import { typeName } from "@/lib/versions/versions";

/** Why a file went to quarantine (or would, in a preview), in plain words. */
export const INBOX_REASONS: Record<string, { label: string; description: string }> = {
  unknown_recording: { label: "Unknown recording", description: "The tags don’t say what it is, and recognition couldn’t tell either." },
  corrupt: { label: "Unreadable file", description: "The file couldn’t be read; it may be damaged or incomplete." },
  unsupported: { label: "Unsupported format", description: "Sonara can’t catalog this kind of file (or it’s a music video while music videos are turned off)." },
  uncertain_metadata: {
    label: "Uncertain details",
    description: "Recognition found possible matches, but none was certain enough to file it automatically. Pick the right one, or enter the details.",
  },
  duplicate: { label: "Already in your library", description: "The same file or recording is already in a library." },
  conflict: { label: "Destination taken", description: "Another file already has its destination, or another file in this run claimed it." },
  permissions: { label: "No write access", description: "Sonara can’t write to the destination library." },
  no_library: {
    label: "No library to import into",
    description: "No library that can receive files was left (missing, disabled, read-only or not managed). The file waits in the inbox and is tried again.",
  },
};

/** Reasons a file in quarantine can have: “no library” files wait in the inbox instead (they’re failed, not quarantined). */
export const QUARANTINE_REASONS: string[] = Object.keys(INBOX_REASONS).filter((r) => r !== "no_library");

export function inboxReasonLabel(reason: string | null | undefined): string {
  if (!reason) return "";
  return INBOX_REASONS[reason]?.label ?? reason.replace(/_/g, " ");
}

export const ITEM_STATUS_LABELS: Record<string, string> = {
  planned: "Planned",
  importing: "Importing",
  imported: "Imported",
  quarantined: "Quarantined",
  skipped: "Skipped",
  failed: "Failed",
  restored: "Back in the inbox",
  deleted: "Deleted",
  rolled_back: "Rolled back",
};

export function itemStatusLabel(status: string): string {
  return ITEM_STATUS_LABELS[status] ?? status.replace(/_/g, " ");
}

export type ReportGroup = "imported" | "quarantined" | "skipped" | "failed" | "other";

/** Where an item belongs in a report. In a preview, a planned item with a reason is one that would be quarantined. */
export function reportGroup(item: Pick<InboxItem, "status" | "reason">): ReportGroup {
  switch (item.status) {
    case "imported":
    case "importing":
      return "imported";
    case "planned":
      return item.reason ? "quarantined" : "imported";
    case "quarantined":
      return "quarantined";
    case "skipped":
      return "skipped";
    case "failed":
      return "failed";
    default:
      return "other";
  }
}

export const REPORT_GROUPS: ReportGroup[] = ["imported", "quarantined", "skipped", "failed", "other"];

export function reportGroupLabel(group: ReportGroup, preview: boolean): string {
  switch (group) {
    case "imported":
      return preview ? "Would be imported" : "Imported";
    case "quarantined":
      return preview ? "Would go to quarantine" : "Quarantined";
    case "skipped":
      return preview ? "Would be skipped" : "Skipped";
    case "failed":
      return "Failed";
    default:
      return "Undone or removed since";
  }
}

export function groupItems<T extends Pick<InboxItem, "status" | "reason">>(items: T[]): Record<ReportGroup, T[]> {
  const out: Record<ReportGroup, T[]> = { imported: [], quarantined: [], skipped: [], failed: [], other: [] };
  for (const item of items) out[reportGroup(item)].push(item);
  return out;
}

export const RUN_STATUS_LABELS: Record<string, string> = {
  queued: "Queued",
  running: "Running",
  completed: "Completed",
  failed: "Failed",
  rolled_back: "Rolled back",
};

export function runActive(run: Pick<InboxRun, "status"> | null | undefined): boolean {
  return run?.status === "queued" || run?.status === "running";
}

export const RUN_TRIGGER_LABELS: Record<string, string> = { schedule: "Automatic", manual: "Process now", preview: "Preview" };

/** "3 imported · 1 quarantined" (or "would be" for previews); counts at zero are left out. */
export function runCountsText(run: Pick<InboxRun, "counts" | "dry_run">): string {
  const c = run.counts;
  const parts: string[] = [];
  const add = (n: number | undefined, text: string) => {
    if (n) parts.push(`${n.toLocaleString()} ${text}`);
  };
  if (run.dry_run) add(c.planned, "planned");
  else add(c.imported, "imported");
  add(c.quarantined, run.dry_run ? "to quarantine" : "quarantined");
  add(c.skipped, "skipped");
  add(c.failed, "failed");
  add(c.waiting, "still arriving");
  return parts.length > 0 ? parts.join(" · ") : "Nothing to do";
}

/** Rolling back is offered for finished runs that changed something; previews never touch files. */
export function canRollBack(run: Pick<InboxRun, "dry_run" | "status">): boolean {
  return !run.dry_run && (run.status === "completed" || run.status === "failed");
}

export const MODES: { value: InboxMode; label: string; description: string }[] = [
  {
    value: "continuous",
    label: "Continuously",
    description: "Reacts to changes as they happen (filesystem events), with a check every minute as a safety net. On network shares, where events don’t arrive, it’s checked every minute instead.",
  },
  { value: "every_5_minutes", label: "Every 5 minutes", description: "Checks the inbox every five minutes." },
  { value: "hourly", label: "Hourly", description: "Checks the inbox once an hour." },
  { value: "daily", label: "Daily", description: "Checks the inbox once a day." },
  { value: "manual", label: "Only when I ask", description: "Nothing happens until someone presses “Process now”." },
];

export function modeLabel(mode: string): string {
  return MODES.find((m) => m.value === mode)?.label ?? mode;
}

export const OPERATIONS: { value: InboxOperation; label: string; description: string }[] = [
  {
    value: "move",
    label: "Move",
    description: "The file leaves the inbox. On the same disk it’s an instant rename; across disks Sonara copies, verifies size and checksum, and only then removes the original.",
  },
  { value: "copy", label: "Copy", description: "The original stays in the inbox and a verified copy goes into the library. Uses twice the space." },
  { value: "hardlink", label: "Hard link", description: "The library and the inbox share the same file on disk: no extra space. Same disk only; otherwise a verified copy is made." },
  {
    value: "reflink",
    label: "Reflink (copy-on-write)",
    description:
      "A copy that shares its data until either side changes. Linux only: Btrfs, XFS with reflink, bcachefs, ZFS with block cloning. Elsewhere, or where the filesystem can’t, a verified copy is made.",
  },
];

export const SOURCE_LABELS: Record<string, string> = {
  tags: "From the file’s tags",
  recognition: "Recognized by sound",
  review: "A match picked by a person",
  person: "Entered by a person",
};

export function sourceLabel(source: string | null | undefined): string | null {
  if (!source) return null;
  return SOURCE_LABELS[source] ?? source;
}

/** Phase 33: a file that sounds like a library track but says it is another version of it (a remaster, a clean edit…). */
export function relatedVersionText(related: { versions: string[]; library_versions: string[] }): string {
  const names = (slugs: string[]) => (slugs.length ? slugs.map((s) => typeName(s)).join(", ") : "the original");
  return `It sounds like a track in your library but is another version of it (${names(related.versions)} here, ${names(related.library_versions)} in the library), so it isn’t treated as a duplicate.`;
}

/** A metadata value from `details.changes`, for display. */
export function changeValue(value: unknown): string {
  if (value === null || value === undefined || value === "") return "—";
  if (Array.isArray(value)) return value.length > 0 ? value.map(changeValue).join(", ") : "—";
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

export const FIELD_LABELS: Record<string, string> = {
  title: "Title",
  artist: "Artist",
  artists: "Artists",
  album: "Album",
  album_artist: "Album artist",
  album_artists: "Album artists",
  track: "Track",
  track_number: "Track",
  disc: "Disc",
  disc_number: "Disc",
  year: "Year",
  genre: "Genre",
  genres: "Genres",
  album_type: "Album type",
  recording_id: "MusicBrainz recording",
  musicbrainz_recording_id: "MusicBrainz recording",
};

export function fieldLabel(field: string): string {
  return FIELD_LABELS[field] ?? field.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());
}

/** `details.changes` as rows. */
export function changeRows(changes: Record<string, [unknown, unknown]> | undefined): { field: string; before: string; after: string }[] {
  if (!changes) return [];
  return Object.entries(changes).map(([field, pair]) => ({
    field: fieldLabel(field),
    before: changeValue(Array.isArray(pair) ? pair[0] : null),
    after: changeValue(Array.isArray(pair) ? pair[1] : pair),
  }));
}

/** Libraries the inbox may import into: enabled, writable and managed. */
export function inboxDestinations(roots: LibraryRoot[]): LibraryRoot[] {
  return roots.filter((r) => r.enabled && r.managed && !r.read_only);
}

// --- templates ----------------------------------------------------------------------------------------------------

export interface Placeholder {
  token: string;
  label: string;
  example: string;
}

/** The variables a folder template can use (docs/API.md, "Templates"). */
export const PLACEHOLDERS: Placeholder[] = [
  { token: "{album_artist}", label: "Album artist", example: "Nova Lines" },
  { token: "{artist}", label: "Artist", example: "Nova Lines, Ava" },
  { token: "{album}", label: "Album", example: "Night Signals" },
  { token: "{title}", label: "Title", example: "Neon Rain" },
  { token: "{track}", label: "Track", example: "03" },
  { token: "{disc}", label: "Disc", example: "1" },
  { token: "{disc_track}", label: "Disc-track", example: "2-05" },
  { token: "{year}", label: "Year", example: "2021" },
  { token: "{decade}", label: "Decade", example: "2020s" },
  { token: "{genre}", label: "Genre", example: "Synthwave" },
  { token: "{language}", label: "Language", example: "eng" },
  { token: "{codec}", label: "Codec", example: "flac" },
  { token: "{bitrate}", label: "Bitrate", example: "320 kbps" },
  { token: "{source}", label: "Source", example: "inbox" },
  { token: "{date_added}", label: "Date added", example: "2026-11-28" },
  { token: "{recording_id}", label: "Recording id", example: "…" },
  { token: "{version_type}", label: "Version type", example: "Nightcore (empty for originals)" },
  { token: "{original_artist}", label: "Original artist", example: "Nova Lines" },
  { token: "{original_title}", label: "Original title", example: "Neon Rain" },
  { token: "{performing_artist}", label: "Performing artist", example: "Ava" },
  { token: "{remix_artist}", label: "Remix artist", example: "Kilo" },
  { token: "{editor}", label: "Editor", example: "…" },
  { token: "{composition_id}", label: "Song id", example: "…" },
  { token: ".{ext}", label: "Extension", example: ".flac" },
];

/** Every name the server understands, including the aliases. */
const KNOWN = new Set([
  "artist",
  "album_artist",
  "album",
  "title",
  "track",
  "track_number",
  "disc",
  "disc_number",
  "disc_track",
  "year",
  "decade",
  "genre",
  "primary_genre",
  "language",
  "codec",
  "bitrate",
  "source",
  "date_added",
  "recording_id",
  "ext",
  "version_type",
  "original_artist",
  "original_title",
  "performing_artist",
  "remix_artist",
  "editor",
  "composition_id",
]);

/** Inserts `token` at the selection (replacing it) and says where the caret goes. */
export function insertPlaceholder(value: string, start: number | null, end: number | null, token: string): { value: string; caret: number } {
  const from = Math.max(0, Math.min(start ?? value.length, value.length));
  const to = Math.max(from, Math.min(end ?? from, value.length));
  // `.{ext}` only makes sense at the end, replacing any extension already there.
  if (token === ".{ext}") {
    const base = value.replace(/\.\{ext\}$/, "");
    const next = `${base}.{ext}`;
    return { value: next, caret: next.length };
  }
  const next = value.slice(0, from) + token + value.slice(to);
  return { value: next, caret: from + token.length };
}

/** A quick check while typing, with the server's rules (it has the final word and answers 422 otherwise). */
export function templateProblem(template: string): string | null {
  const value = template.trim();
  if (!value) return "Enter a template.";
  if (value.length > 300) return "Keep it under 300 characters.";
  if (/^[/\\]/.test(value) || /^[A-Za-z]:/.test(value)) return "Use a path inside the library: no leading “/” or drive letter.";
  if (value.split(/[/\\]/).some((seg) => ["", ".", ".."].includes(seg.trim()))) return "Folder names can’t be empty, “.” or “..”.";
  const names = [...value.matchAll(/\{([^{}]*)\}/g)].map((m) => m[1]);
  const unknown = names.filter((n) => !KNOWN.has(n));
  if (unknown.length > 0) return `Unknown placeholder${unknown.length === 1 ? "" : "s"}: ${unknown.map((n) => `{${n}}`).join(", ")}.`;
  if (!names.includes("title")) return "Every template needs {title}.";
  if (names.includes("ext") && !value.endsWith(".{ext}")) return "{ext} can only end the template, as .{ext}.";
  if (/[{}]/.test(value.replace(/\{[^{}]*\}/g, ""))) return "A brace is missing its partner.";
  return null;
}

export const TEMPLATE_KINDS: { kind: InboxTemplateKind; label: string; description: string }[] = [
  { kind: "default", label: "Default", description: "Used when none of the templates below applies (or they’re empty)." },
  { kind: "unidentified", label: "Unidentified", description: "Music that couldn’t be identified, when unidentified files are imported." },
  { kind: "soundtrack", label: "Soundtrack", description: "Soundtrack albums (by album type or genre)." },
  { kind: "various_artists", label: "Various artists", description: "Albums credited to “Various Artists”." },
  { kind: "compilation", label: "Compilation", description: "Compilations, including various-artists albums when that template is empty." },
  { kind: "multi_disc", label: "Multi-disc", description: "Albums with more than one disc." },
  { kind: "single", label: "Single", description: "Singles and loose tracks without an album." },
  { kind: "album", label: "Album", description: "Tracks of an album that none of the templates above caught." },
];

/** Music videos always use their own template, inside the music videos folder. */
export const MUSIC_VIDEO_TEMPLATE = { kind: "music_video" as const, label: "Music video", description: "Files with a video stream, placed in the music videos folder." };

// --- routing rules ------------------------------------------------------------------------------------------------

export const RULE_FIELDS: { value: InboxRuleField; label: string; hint: string }[] = [
  { value: "codec", label: "Codec", hint: "e.g. flac, mp3, opus" },
  { value: "lossless", label: "Lossless", hint: "true or false" },
  { value: "genre", label: "Genre", hint: "e.g. Classical. With “is” and “is one of”, any spelling counts and sub-genres match their parent genre (Hip-hop catches Trap)." },
  { value: "language", label: "Language", hint: "e.g. jpn" },
  {
    value: "album_type",
    label: "Album type",
    hint: "album, single, ep, compilation, soundtrack, live, remix… From the release type tags (MusicBrainz Picard writes them) or a MusicBrainz lookup; without either, single or album.",
  },
  { value: "artist", label: "Artist", hint: "an artist’s name" },
  { value: "album_artist", label: "Album artist", hint: "an artist’s name" },
  { value: "compilation", label: "Compilation", hint: "true or false" },
  { value: "soundtrack", label: "Soundtrack", hint: "true or false" },
  { value: "version_type", label: "Version type", hint: "e.g. nightcore, live, cover, original" },
];

export const RULE_OPERATORS: { value: InboxRule["operator"]; label: string }[] = [
  { value: "equals", label: "is" },
  { value: "contains", label: "contains" },
  { value: "in", label: "is one of (comma-separated)" },
];

/** Rules in the order they're tried: priority, then name. */
export function sortRules(rules: InboxRule[]): InboxRule[] {
  return [...rules].sort((a, b) => a.priority - b.priority || a.name.localeCompare(b.name));
}

/** Moves a rule up or down and renumbers priorities 10, 20, 30… so the order is what you see. */
export function moveRule(rules: InboxRule[], index: number, delta: -1 | 1): InboxRule[] {
  const sorted = sortRules(rules);
  const target = index + delta;
  if (index < 0 || index >= sorted.length || target < 0 || target >= sorted.length) return sorted;
  [sorted[index], sorted[target]] = [sorted[target], sorted[index]];
  return sorted.map((r, i) => ({ ...r, priority: (i + 1) * 10 }));
}

/** A new rule after the last one. */
export function newRule(rules: InboxRule[], rootId: string): InboxRule {
  const last = sortRules(rules).at(-1);
  return { name: `Rule ${rules.length + 1}`, priority: Math.min(1000, (last?.priority ?? 0) + 10), field: "codec", operator: "equals", value: "", root_id: rootId };
}

// --- watching and folders -----------------------------------------------------------------------------------------

export const WATCH_LABELS: Record<string, string> = {
  off: "",
  events: "Watching for changes",
  polling: "Checked every minute",
  inactive: "Not watched right now",
};

/** A short label for how a folder is watched (empty when it isn't in the continuous mode). */
export function watchLabel(watch: Pick<InboxWatch, "state"> | null | undefined): string {
  if (!watch) return "";
  return WATCH_LABELS[watch.state] ?? watch.state;
}

/** A quick check of a watched folder's path while typing (the server checks where it may be). */
export function folderPathProblem(path: string): string | null {
  const value = path.trim();
  if (!value) return "Enter the folder’s path.";
  if (value.length > 4096) return "That path is too long.";
  if (!/^(\/|[A-Za-z]:[\\/])/.test(value)) return "Use an absolute path, as the server sees it (for example /data/downloads/music).";
  if (value.split(/[\\/]/).some((seg) => seg === "..")) return "The path can’t contain “..”.";
  return null;
}

// --- quarantine review --------------------------------------------------------------------------------------------

/** Candidates a person can pick from: recognition's suggestions for unknown or uncertain files that have a key. */
export function pickableCandidates(item: Pick<InboxItem, "reason" | "details">): (InboxCandidate & { key: string })[] {
  if (item.reason !== "uncertain_metadata" && item.reason !== "unknown_recording") return [];
  return (item.details?.candidates ?? []).filter((c): c is InboxCandidate & { key: string } => typeof c.key === "string" && c.key.length > 0);
}

/** “Real Song · Real Artist · Real Album”. */
export function candidateLabel(c: InboxCandidate): string {
  return [c.title ?? "Unknown title", c.artist, c.album].filter(Boolean).join(" · ");
}

// --- disk usage ---------------------------------------------------------------------------------------------------

export interface UsageWarning {
  key: string;
  level: "no" | "maybe";
  text: string;
}

/** Destinations of a run's usage, libraries first (older runs only had per-library free space). */
export function usageDestinations(usage: InboxUsage | null | undefined): InboxUsageDestination[] {
  return usage?.destinations ?? [];
}

/** Warnings for destinations whose filesystem lacks the space a run needs (or may need, for reflinks). */
export function usageWarnings(usage: InboxUsage | null | undefined): UsageWarning[] {
  const out: UsageWarning[] = [];
  for (const d of usageDestinations(usage)) {
    const needed = d.filesystem_needed_bytes ?? d.additional_bytes + d.maybe_bytes;
    const free = d.free_bytes === null ? "an unknown amount" : formatBytes(d.free_bytes);
    if (d.fits === "no") out.push({ key: d.key, level: "no", text: `Not enough space for ${d.name}: ${formatBytes(needed)} needed on its disk, ${free} free.` });
    else if (d.fits === "maybe")
      out.push({
        key: d.key,
        level: "maybe",
        text: `${d.name} may run out of space: up to ${formatBytes(needed)} needed on its disk if the filesystem can’t make reflinks, ${free} free.`,
      });
  }
  return out;
}

/** How a destination's space is described in the report. */
export function usageNote(d: Pick<InboxUsageDestination, "same_device" | "additional_bytes" | "maybe_bytes" | "kind">): string {
  if (d.additional_bytes === 0 && d.maybe_bytes === 0) return d.same_device ? "Same disk: renames and links take no extra space." : "No extra space.";
  const parts: string[] = [];
  if (d.additional_bytes > 0) parts.push(`${formatBytes(d.additional_bytes)} more`);
  if (d.maybe_bytes > 0) parts.push(`up to ${formatBytes(d.maybe_bytes)} more if reflinks aren’t possible`);
  const where = d.same_device === false ? " (another disk: moves and links become verified copies)" : "";
  return `${parts.join(", ")}${where}.`;
}
