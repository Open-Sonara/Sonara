/**
 * Sonara Quality (Phase 36), QS: the playback modes (Settings → Playback), Storage Optimization (`/quality/storage`)
 * and a recording's storage and playback (its part of the track Quality section). The player's own quality labels are
 * in `lib/player/sound.ts`, which Sonara Desktop shares; this file isn't desktop-synced and has no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { PlaybackQualityMode, UUID } from "@/lib/api/types";
import { formatBytes } from "@/lib/utils/format";
import type { QualityPageKey } from "./nav";
import { qualityKeys, qualityQuery } from "./api";
import type { QualityJob, QualityJobAccepted } from "./types";

const enc = encodeURIComponent;

// --- playback modes -----------------------------------------------------------------------------------------------

export interface PlaybackModeChoice {
  value: PlaybackQualityMode;
  label: string;
  description: string;
}

/**
 * The modes, in the spec's order (§52.25), with what each streams. They map onto the qualities the server already
 * has, from the next track: local and remote are the server's networks (Settings → Storage → Streaming), and
 * "metered" is what the browser reports (cellular or Data Saver).
 */
export const PLAYBACK_MODES: readonly PlaybackModeChoice[] = [
  {
    value: "original",
    label: "Original quality only",
    description: "Lossless stays lossless on every connection (sent as FLAC when your player can’t play the file’s format); lossy files play as they are. Never reduced, and never another version of a track.",
  },
  {
    value: "highest_compatible",
    label: "Highest compatible quality",
    description: "The original file whenever your player can play it; otherwise the best transcode it can play.",
  },
  { value: "balanced", label: "Balanced", description: "High quality on your local network, Standard on remote connections." },
  { value: "data_saver", label: "Data saver", description: "The lowest bitrate everywhere." },
  {
    value: "automatic",
    label: "Automatic",
    description: "The original on your local network, Standard on remote connections, and Data saver when your device reports a metered connection (mobile data or Data Saver on).",
  },
  { value: "custom", label: "Custom", description: "The qualities you choose under Streaming quality." },
];

export const PLAYBACK_MODE_LABELS: Record<PlaybackQualityMode, string> = Object.fromEntries(PLAYBACK_MODES.map((m) => [m.value, m.label])) as Record<
  PlaybackQualityMode,
  string
>;

const MODES = new Set<string>(PLAYBACK_MODES.map((m) => m.value));

export interface PlaybackModeDraft {
  mode: PlaybackQualityMode;
  /** Play another version of a recording when every copy of its preferred file can't be reached. */
  alternate_assets: boolean;
}

export const DEFAULT_PLAYBACK_MODE: PlaybackModeDraft = { mode: "custom", alternate_assets: true };

function playbackOf(prefs: Record<string, unknown> | null | undefined): Record<string, unknown> {
  const raw = prefs?.playback;
  return raw && typeof raw === "object" && !Array.isArray(raw) ? (raw as Record<string, unknown>) : {};
}

/** `preferences.playback.quality_mode` and `alternate_assets`, with the defaults for anything missing or unknown. */
export function readPlaybackMode(prefs: Record<string, unknown> | null | undefined): PlaybackModeDraft {
  const playback = playbackOf(prefs);
  const mode = typeof playback.quality_mode === "string" && MODES.has(playback.quality_mode) ? (playback.quality_mode as PlaybackQualityMode) : DEFAULT_PLAYBACK_MODE.mode;
  return { mode, alternate_assets: playback.alternate_assets !== false };
}

/** The preferences with the mode set, every other key (the sound settings among them) kept. */
export function withPlaybackMode(prefs: Record<string, unknown> | null | undefined, draft: PlaybackModeDraft): Record<string, unknown> {
  return { ...(prefs ?? {}), playback: { ...playbackOf(prefs), quality_mode: draft.mode, alternate_assets: draft.alternate_assets } };
}

/** Whether another version may play: "Original quality only" never plays one, whatever the switch says. */
export function alternatesApply(draft: PlaybackModeDraft): boolean {
  return draft.mode !== "original" && draft.alternate_assets;
}

// --- Storage Optimization -----------------------------------------------------------------------------------------

export const OPTIMIZATION_KINDS = [
  "obsolete_variants",
  "oversized_variants",
  "duplicate_encodings",
  "suspected_lossy_sources",
  "redundant_copies",
  "archival",
  "temporary_files",
  // Phase 43; the report leaves out those this person may not see
  "popular_not_remote",
  "idle_copies",
  "idle_videos",
  "busy_locations",
  "nearly_full",
] as const;
export type OptimizationKind = (typeof OPTIMIZATION_KINDS)[number];
export type OptimizationAction = "remove_obsolete_variants" | "remove_oversized_variants";

export interface OptimizationCosts {
  estimated: true;
  notice: string;
  locations: { location_id: UUID; name: string; currency: string | null; storage_per_month: number }[];
  totals: { currency: string | null; storage_per_month: number }[];
  not_priced: string[];
}

/** One number an item rests on. `name`: the place it's about. */
export interface OptimizationEvidence {
  label: string;
  value: number | string;
  unit: "count" | "percent" | "bytes" | "days" | "date";
  name: string | null;
}

export interface OptimizationItem {
  kind: OptimizationKind;
  label: string;
  count: number;
  bytes: number;
  /** Null: removing these isn't a saving (a move, a quality decision, a cache that trims itself). */
  savings_bytes: number | null;
  available: boolean;
  unavailable_reason: string | null;
  /** `preview`: a preview of the removal, confirmed afterwards; `link`: the page of Sonara where it's handled. */
  action: { type: "preview"; action: OptimizationAction; href?: null } | { type: "link"; href: string; action?: null } | null;
  /** Duplicate groups (duplicated encodings). */
  groups?: number;
  /** The estimated monthly cost of redundant copies (only for people who manage storage). */
  costs?: OptimizationCosts;
  evidence?: OptimizationEvidence[];
}

/** `GET /quality/optimization`: estimates, always labelled so. */
export interface OptimizationReport {
  estimated: true;
  notice: string;
  savings_bytes: number;
  items: OptimizationItem[];
  computed_at: string;
}

/** What a preview job holds once it's `ready` (`result`), and what a confirmed run reports. */
export interface OptimizationPreviewResult {
  action: OptimizationAction;
  count: number;
  bytes: number;
  more: boolean;
  notice: string;
}

export interface OptimizationRunResult {
  removed: number;
  kept: number;
  freed_bytes: number;
}

// --- a recording's storage and playback ---------------------------------------------------------------------------

export interface AssetCopy {
  role: string;
  state: string;
  kind: "library" | "local" | "remote";
  /** The location's name, only for people who manage storage. */
  location: string | null;
  tier: string | null;
  playback_allowed: boolean;
  protected: boolean;
}

export interface AssetVariant {
  profile_key: string;
  label: string | null;
  codec: string;
  bitrate_kbps: number;
  state: string;
  current: boolean;
  origin: string;
  size_bytes: number | null;
  stored: "server" | "location" | "none";
  remote_copies: number;
}

export interface StorageAsset {
  audio_file_id: UUID;
  status: "present" | "missing" | "unreadable" | "retired";
  preferred: boolean;
  codec: string;
  lossless: boolean;
  bitrate_kbps: number | null;
  sample_rate_hz: number | null;
  bit_depth: number | null;
  size_bytes: number | null;
  copies: AssetCopy[];
  variants: AssetVariant[];
}

/** `GET /tracks/{id}/quality/storage`. */
export interface TrackQualityStorage {
  track_id: UUID;
  mode: PlaybackQualityMode;
  alternate_assets: boolean;
  variants_enabled: boolean;
  assets: StorageAsset[];
  /** What a stream would play now from inside and outside the local network (null: nothing readable). */
  plays: { local: UUID | null; remote: UUID | null; local_fallback: boolean; remote_fallback: boolean };
}

// --- client -------------------------------------------------------------------------------------------------------

export const streamingKeys = {
  optimization: ["quality", "optimization"] as const,
  trackStorage: (trackId: UUID) => [...qualityKeys.track(trackId), "storage"] as const,
};

export const qualityStreamingApi = {
  optimization: (kinds?: OptimizationKind[]) => api.get<OptimizationReport>(`/quality/optimization${qualityQuery({ kinds })}`),
  /** Starts (or finds) the preview of one action: a job that becomes `ready` with what would be removed. */
  preview: (action: OptimizationAction) => api.post<QualityJobAccepted>("/quality/optimization/preview", { action }),
  trackStorage: (trackId: UUID) => api.get<TrackQualityStorage>(`/tracks/${enc(trackId)}/quality/storage`),
};

// --- presentation -------------------------------------------------------------------------------------------------

/** "About 1.2 GB" for an estimate; "Nothing to save" for none. */
export function savingsText(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined) return "No savings counted";
  return bytes > 0 ? `About ${formatBytes(bytes)}` : "Nothing to save";
}

/** Why an item's bytes aren't a saving, for the items that have none. */
export const NO_SAVINGS_REASONS: Partial<Record<OptimizationKind, string>> = {
  suspected_lossy_sources: "A large file is never assumed unnecessary: check these in Suspected transcodes and decide there.",
  archival: "Moving to archive storage costs less to keep but isn’t a saving of space; a Storage tiering rule moves them.",
  temporary_files: "The transcoding cache trims itself to its limit; nothing to do.",
  popular_not_remote: "Away from home these play from this server. A copy on remote storage takes that off your connection.",
  idle_copies: "They may be the only copy left when a disk fails, so no savings are counted. A replication rule decides which songs get one.",
  idle_videos: "Sonara doesn’t suggest deleting videos; the list of videos shows them.",
  busy_locations: "Fewer scans and checks, or a larger cache, mean fewer requests to the provider.",
  nearly_full: "Nothing more can be saved in a place that is full.",
};

/**
 * Where an item's link goes, or null when that page isn't on this build yet (a Quality page another part of Phase 36
 * delivers): the item then says where it will be handled instead of linking to a page that doesn't exist.
 */
export function itemHref(item: Pick<OptimizationItem, "action">, built: ReadonlySet<QualityPageKey>): string | null {
  if (!item.action || item.action.type !== "link") return null;
  const href = item.action.href;
  if (href === "/quality/suspected-transcodes" && !built.has("suspected-transcodes")) return null;
  return href;
}

/** The link's words for each kind. */
export const LINK_LABELS: Partial<Record<OptimizationKind, string>> = {
  duplicate_encodings: "Review in Duplicates",
  suspected_lossy_sources: "Review in Suspected transcodes",
  redundant_copies: "Change replication rules",
  archival: "Add a tiering rule",
  popular_not_remote: "Add a replication rule",
  idle_copies: "Change replication rules",
  idle_videos: "Open videos",
  busy_locations: "Open cloud usage",
  nearly_full: "Open storage",
};

/** Whether a preview job still runs (so the page keeps asking). */
export function previewRunning(job: Pick<QualityJob, "state"> | null | undefined): boolean {
  return Boolean(job) && ["queued", "running", "pausing", "waiting"].includes(job!.state);
}

/** A ready preview's numbers, or null while it isn't ready. */
export function previewResult(job: Pick<QualityJob, "state" | "result"> | null | undefined): OptimizationPreviewResult | null {
  if (!job || job.state !== "ready") return null;
  const r = job.result as Partial<OptimizationPreviewResult>;
  if (typeof r.count !== "number" || typeof r.bytes !== "number") return null;
  return { action: r.action as OptimizationAction, count: r.count, bytes: r.bytes, more: r.more === true, notice: typeof r.notice === "string" ? r.notice : "" };
}

/** A finished confirmed run's numbers, or null. */
export function runResult(job: Pick<QualityJob, "state" | "result"> | null | undefined): OptimizationRunResult | null {
  if (!job || job.state !== "completed") return null;
  const r = job.result as Partial<OptimizationRunResult>;
  if (typeof r.removed !== "number") return null;
  return { removed: r.removed, kept: typeof r.kept === "number" ? r.kept : 0, freed_bytes: typeof r.freed_bytes === "number" ? r.freed_bytes : 0 };
}

const plural = (n: number, one: string, many = `${one}s`) => `${n.toLocaleString()} ${n === 1 ? one : many}`;

/** What each kind counts, where it isn't files. */
const COUNTED: Partial<Record<OptimizationKind, string>> = {
  obsolete_variants: "stored variant",
  oversized_variants: "stored variant",
  popular_not_remote: "song",
  idle_copies: "copy",
  idle_videos: "video",
  busy_locations: "location",
  nearly_full: "place",
};
const MANY: Record<string, string> = { copy: "copies" };
/** What the bytes are, where it isn't the size of what was counted. */
const BYTES: Partial<Record<OptimizationKind, string>> = { busy_locations: "downloaded", nearly_full: "free" };

/** "12 stored variants · 340 MB", "8 files in 3 groups · 1.2 GB", "1 place · 20 GB free". */
export function itemCountText(item: Pick<OptimizationItem, "kind" | "count" | "bytes" | "groups">): string {
  const one = COUNTED[item.kind] ?? "file";
  const groups = item.groups ? ` in ${plural(item.groups, "group")}` : "";
  const bytes = BYTES[item.kind];
  return `${plural(item.count, one, MANY[one])}${groups} · ${formatBytes(item.bytes)}${bytes ? ` ${bytes}` : ""}`;
}

/** The value of one piece of evidence: "75%", "12,000", "200 MB", "90 days", "18 January 2027". */
export function evidenceValue({ value, unit }: Pick<OptimizationEvidence, "value" | "unit">): string {
  if (unit === "date") return new Date(`${value}T00:00:00Z`).toLocaleDateString(undefined, { dateStyle: "long", timeZone: "UTC" });
  if (typeof value === "string") return value;
  if (unit === "bytes") return formatBytes(value);
  if (unit === "days") return plural(value, "day");
  return unit === "percent" ? `${value.toLocaleString()}%` : value.toLocaleString();
}

/** The evidence by place (null: about all of it), in the order the server gave. */
export function evidenceByPlace(evidence: readonly OptimizationEvidence[]): { name: string | null; entries: OptimizationEvidence[] }[] {
  const places: { name: string | null; entries: OptimizationEvidence[] }[] = [];
  for (const one of evidence) {
    const place = places.find((p) => p.name === one.name);
    if (place) place.entries.push(one);
    else places.push({ name: one.name, entries: [one] });
  }
  return places;
}

/** "Removes 12 variants (about 340 MB). Originals are never touched." */
export function previewText(result: OptimizationPreviewResult): string {
  const more = result.more ? " The first 5,000 are removed now; preview again for the rest." : "";
  return `Removes ${plural(result.count, "stored variant")} (about ${formatBytes(result.bytes)}). Originals are never touched.${more}`;
}

/** "Removed 12 variants and freed 340 MB; 1 was kept (in use again)." */
export function runText(result: OptimizationRunResult): string {
  const kept = result.kept ? `; ${plural(result.kept, "variant")} kept because ${result.kept === 1 ? "it’s" : "they’re"} in use again` : "";
  return `Removed ${plural(result.removed, "stored variant")} and freed ${formatBytes(result.freed_bytes)}${kept}.`;
}

// --- a recording's storage, presented -------------------------------------------------------------------------------

/** "FLAC 24/96", "MP3 320 kbps": an asset in a few words. */
export function assetLabel(asset: Pick<StorageAsset, "codec" | "lossless" | "bit_depth" | "sample_rate_hz" | "bitrate_kbps">): string {
  const name = asset.codec.toUpperCase();
  if (asset.lossless) {
    const khz = asset.sample_rate_hz ? String(Math.round(asset.sample_rate_hz / 100) / 10) : null;
    if (asset.bit_depth && khz) return `${name} ${asset.bit_depth}/${khz}`;
    return khz ? `${name} ${khz} kHz` : name;
  }
  return asset.bitrate_kbps ? `${name} ${asset.bitrate_kbps} kbps` : name;
}

const STATUS_LABELS: Record<StorageAsset["status"], string> = { present: "Present", missing: "Missing", unreadable: "Unreadable", retired: "Retired (replaced)" };

export function assetStatusLabel(status: StorageAsset["status"]): string {
  return STATUS_LABELS[status] ?? status;
}

/** Where a copy is, in words: "Library folder", "Cloud location “B2 backups” · backup-only", "On this server". */
export function copyLabel(copy: AssetCopy): string {
  const where = copy.kind === "library" ? "Library folder" : copy.kind === "local" ? "Folder on this server" : "Cloud location";
  const named = copy.location ? `${where} “${copy.location}”` : where;
  const notes = [
    copy.role !== "primary" && copy.kind !== "library" ? copy.role : null,
    copy.protected ? "protected backup, never streamed" : !copy.playback_allowed ? "backup-only location, never streamed" : null,
    copy.state !== "present" ? copy.state : null,
  ].filter(Boolean);
  return notes.length ? `${named} · ${notes.join(" · ")}` : named;
}

const VARIANT_STATES: Record<string, string> = { pending: "waiting to be made", generating: "being made", failed: "couldn’t be made" };

/** A stored variant in words: "Opus 160 kbps · on this server and 1 cloud copy", "AAC 256 kbps · … · outdated (not streamed)". */
export function variantLabel(variant: AssetVariant): string {
  const base = `${variant.label ?? `${variant.codec.toUpperCase()} ${variant.bitrate_kbps} kbps`}`;
  const where =
    variant.stored === "server"
      ? variant.remote_copies
        ? `on this server and ${plural(variant.remote_copies, "cloud copy", "cloud copies")}`
        : "on this server"
      : variant.stored === "location"
        ? plural(variant.remote_copies, "cloud copy", "cloud copies")
        : "not stored";
  const state = !variant.current || variant.state === "outdated" ? "outdated (not streamed)" : variant.state !== "present" ? (VARIANT_STATES[variant.state] ?? variant.state) : null;
  return [base, where, state].filter(Boolean).join(" · ");
}

/** What plays from inside and outside the local network, in words, against the recording's assets. */
export function playsText(storage: Pick<TrackQualityStorage, "assets" | "plays">, where: "local" | "remote"): string {
  const id = storage.plays[where];
  if (!id) return "Nothing can be read right now";
  const asset = storage.assets.find((a) => a.audio_file_id === id);
  const label = asset ? assetLabel(asset) : "Another version";
  const fallback = storage.plays[`${where}_fallback`];
  return fallback ? `${label} (another version: the preferred one can’t be reached)` : asset?.preferred ? `${label} (the preferred version)` : label;
}
