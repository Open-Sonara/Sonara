/**
 * Sonara Storage settings: how locations, providers, tests, usage and costs are described on screen.
 * Pure functions, so the wording and the rules behind each badge are tested.
 */
import { formatBytes, formatRelativeTime } from "@/lib/utils/format";
import type {
  CachePolicyKind,
  CachePreference,
  RoutePreference,
  HealthRecord,
  HealthStatus,
  LocationHealth,
  LocationPurpose,
  StorageCapability,
  StorageContentType,
  StorageKind,
  StorageLocation,
  StorageTier,
  StreamingMode,
  TestReport,
  TestStep,
  UsageDay,
} from "./types";

/** The tones of `ToneBadge`. */
export type Tone = "good" | "warning" | "bad" | "neutral";

// --- labels -------------------------------------------------------------------------------------------------------

/** Fallback names for flavors, used where the flavor list from the server isn't at hand. */
const FLAVOR_LABELS: Record<string, string> = {
  aws: "Amazon S3",
  r2: "Cloudflare R2",
  b2: "Backblaze B2",
  wasabi: "Wasabi",
  mega: "MEGA S4",
  minio: "MinIO",
  garage: "Garage",
  gcs: "Google Cloud Storage",
  generic: "S3-compatible",
  disk: "This server",
  smb: "SMB/CIFS share",
  nfs: "NFS share",
};

/** "Cloudflare R2", "SMB/CIFS share", or for a module's adapter its key ("webdav") when nothing better is known. */
export function flavorLabel(kind: StorageKind, flavor: string, known?: readonly { kind: string; flavor: string; label: string }[]): string {
  const match = known?.find((f) => f.kind === kind && f.flavor === flavor);
  if (match) return match.label;
  if (kind === "module") return flavor.includes(":") ? flavor.slice(flavor.lastIndexOf(":") + 1) : flavor;
  return FLAVOR_LABELS[flavor] ?? flavor;
}

export const KIND_LABELS: Record<StorageKind, string> = {
  local: "This server",
  s3: "S3-compatible",
  module: "Module",
};

export const TIER_LABELS: Record<StorageTier, string> = { hot: "Hot", warm: "Warm", cold: "Cold", archive: "Archive" };

export const TIER_DESCRIPTIONS: Record<StorageTier, string> = {
  hot: "Fast storage for music people play often.",
  warm: "Storage for music played now and then.",
  cold: "Cheaper storage for music that’s rarely played.",
  archive: "The cheapest storage. Some archive classes need a restore before files can be played.",
};

export const PURPOSE_LABELS: Record<LocationPurpose, string> = { library: "Music library", general: "General storage" };

export const STREAMING_LABELS: Record<StreamingMode, string> = {
  proxied: "Through Sonara (proxied)",
  direct: "Directly from the provider",
  auto: "Automatic",
  gateway: "Through the cloud gateway",
};

export const STREAMING_DESCRIPTIONS: Record<StreamingMode, string> = {
  proxied: "Sonara reads the file from the provider and streams it to the listener. Works everywhere; the music passes through this server, so the provider charges Sonara’s downloads.",
  direct: "Sonara checks the listener’s permission, then sends the player to a short-lived signed link at the provider. Less traffic through this server, but the browser must be allowed to load media from the provider. Sonara never sees that traffic, so it can only estimate it, and anyone who has a link can use it until it expires. CORS settings aren’t access control.",
  auto: "Direct when the original file plays in the listener’s browser as it is, through Sonara when it needs converting.",
  gateway: "Sonara checks the listener’s permission and allowance, then sends the player to your cloud gateway with a playback link that carries a byte budget. The gateway reads the private bucket and stops at the budget, so transfer limits hold strictly. You deploy and pay for the gateway yourself.",
};

/** Phase 34: a location's routing preference for local or remote clients. */
export const ROUTE_PREFERENCE_LABELS: Record<RoutePreference, string> = {
  prefer: "Prefer: try copies here first",
  allow: "Allow: the usual order",
  avoid: "Avoid: only when nothing else can be read",
};

export const CACHE_PREFERENCE_LABELS: Record<CachePreference, string> = {
  default: "Follow the cache settings",
  always: "Always keep a copy on this server",
  never: "Never cache",
};

export const CACHE_POLICY_LABELS: Record<CachePolicyKind, string> = {
  frequent: "Frequently played",
  favorites: "Favorites",
  playlist: "A playlist",
  artist: "An artist",
  album: "An album",
  recent: "Recently played",
};

export const CACHE_POLICY_DESCRIPTIONS: Record<CachePolicyKind, string> = {
  frequent: "Keeps the most played recordings on this server.",
  favorites: "Keeps liked songs on this server.",
  playlist: "Keeps every song of one playlist on this server.",
  artist: "Keeps one artist’s music on this server.",
  album: "Keeps one album on this server.",
  recent: "Keeps recently played music on this server.",
};

export const CONTENT_TYPE_LABELS: Record<StorageContentType, string> = {
  audio: "Audio files",
  lossless: "Lossless recordings",
  archived: "Archived recordings",
  video: "Music videos",
  album_artwork: "Album artwork",
  artist_artwork: "Artist artwork",
  backups: "Backups",
  lyrics: "Lyrics files",
  analysis: "Audio analysis data",
  waveform: "Waveform data",
  acquisition_temp: "Temporary acquisitions",
  transcode_cache: "Transcoding cache",
  module_assets: "Module assets",
  audio_backups: "Backups of replaced audio",
};

const CAPABILITY_LABELS: Record<StorageCapability, string> = {
  list: "List files",
  head: "Read file details",
  read: "Read files",
  range_read: "Read parts of files (seeking)",
  write: "Write files",
  multipart_upload: "Upload large files in parts",
  server_side_copy: "Copy without downloading",
  delete: "Delete files",
  checksum_sha256: "SHA-256 checksums",
  content_md5: "MD5 upload checks",
  presigned_urls: "Signed links (direct playback)",
  cors_config: "CORS configuration",
  versioning: "Object versioning",
  storage_classes: "Storage classes",
  archive_restore: "Archive restore",
  usage_report: "Usage reports",
  event_notifications: "Event notifications",
  conditional_write: "Safe writes (no overwrite)",
};

export function capabilityLabel(capability: string): string {
  return CAPABILITY_LABELS[capability as StorageCapability] ?? capability.replace(/_/g, " ");
}

/** Capabilities in a stable reading order: the ones the adapter supports first, then the rest. */
export function capabilityRows(capabilities: Partial<Record<string, boolean>>): { key: string; label: string; supported: boolean }[] {
  const order = Object.keys(CAPABILITY_LABELS);
  return Object.entries(capabilities)
    .filter((entry): entry is [string, boolean] => typeof entry[1] === "boolean")
    .map(([key, supported]) => ({ key, label: capabilityLabel(key), supported }))
    .sort((a, b) => Number(b.supported) - Number(a.supported) || indexOr(order, a.key) - indexOr(order, b.key));
}

function indexOr(list: string[], key: string): number {
  const i = list.indexOf(key);
  return i === -1 ? list.length : i;
}

// --- health -------------------------------------------------------------------------------------------------------

export const HEALTH_LABELS: Record<HealthStatus, string> = {
  healthy: "Healthy",
  degraded: "Degraded",
  unavailable: "Unavailable",
  unknown: "Not checked yet",
};

export function healthTone(status: HealthStatus): Tone {
  return status === "healthy" ? "good" : status === "degraded" ? "warning" : status === "unavailable" ? "bad" : "neutral";
}

/** The badge text and the line under it: "Unavailable" + "Became unavailable 3 hours ago: Connection refused". */
export function healthSummary(health: LocationHealth, now: Date = new Date()): { label: string; tone: Tone; detail: string | null } {
  const label = HEALTH_LABELS[health.status] ?? health.status;
  const tone = healthTone(health.status);
  const parts: string[] = [];
  if (health.status === "unavailable" && health.unavailable_since) parts.push(`Became unavailable ${formatRelativeTime(health.unavailable_since, now)}`);
  if (health.error && health.status !== "healthy") parts.push(health.error);
  if (parts.length === 0 && health.checked_at) return { label, tone, detail: `Checked ${formatRelativeTime(health.checked_at, now)}` };
  return { label, tone, detail: parts.length ? parts.join(": ") : null };
}

export interface HealthBucket {
  key: string;
  label: string;
  longLabel: string;
  /** Median response time of the successful checks, in ms (null: none succeeded or none ran). */
  value: number | null;
  checks: number;
  failures: number;
  note: string | null;
  flagged: boolean;
}

/**
 * Health checks grouped for the history chart: six-hour periods for a week or less, days for longer. Each period
 * has the median response time of its successful checks, and is flagged when a check failed.
 */
export function healthBuckets(records: Pick<HealthRecord, "checked_at" | "ok" | "latency_ms">[], days: number, now: Date = new Date()): HealthBucket[] {
  const hours = days <= 7 ? 6 : 24;
  const size = hours * 3_600_000;
  const count = Math.ceil((days * 24) / hours);
  // Align periods to local midnight so the labels read naturally.
  const end = new Date(now);
  end.setMinutes(0, 0, 0);
  end.setHours(Math.floor(end.getHours() / hours) * hours + hours);
  const start = end.getTime() - count * size;
  const groups = Array.from({ length: count }, () => ({ latencies: [] as number[], checks: 0, failures: 0 }));
  for (const r of records) {
    const t = new Date(r.checked_at).getTime();
    if (!Number.isFinite(t) || t < start || t >= end.getTime()) continue;
    const g = groups[Math.floor((t - start) / size)];
    g.checks += 1;
    if (!r.ok) g.failures += 1;
    else if (r.latency_ms != null) g.latencies.push(r.latency_ms);
  }
  const day = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric" });
  const hour = new Intl.DateTimeFormat("en-US", { hour: "numeric" });
  return groups.map((g, i) => {
    const from = new Date(start + i * size);
    const to = new Date(start + (i + 1) * size);
    const sorted = [...g.latencies].sort((a, b) => a - b);
    const median = sorted.length ? sorted[Math.floor((sorted.length - 1) / 2)] : null;
    const note = g.checks === 0 ? "No checks" : `${g.checks} check${g.checks === 1 ? "" : "s"}${g.failures ? `, ${g.failures} failed` : ", all passed"}`;
    return {
      key: from.toISOString(),
      label: day.format(from),
      longLabel: hours === 24 ? day.format(from) : `${day.format(from)}, ${hour.format(from)} – ${hour.format(to)}`,
      value: median,
      checks: g.checks,
      failures: g.failures,
      note,
      flagged: g.failures > 0,
    };
  });
}

// --- usage, quota and alerts --------------------------------------------------------------------------------------

/** Used space against the quota: the bar's fraction (null without a quota) and its text. */
export function quotaUsage(used: number | null, quota: number | null): { fraction: number | null; over: boolean; text: string } {
  if (used == null) return { fraction: null, over: false, text: quota ? `Not measured yet · quota ${formatBytes(quota)}` : "Not measured yet" };
  if (!quota || quota <= 0) return { fraction: null, over: false, text: `${formatBytes(used)} used · no quota` };
  const fraction = used / quota;
  return { fraction: Math.min(1, fraction), over: used >= quota, text: `${formatBytes(used)} of ${formatBytes(quota)}` };
}

export type StorageAlertKind = "unavailable" | "quota" | "restricted";

export interface StorageAlert {
  kind: StorageAlertKind;
  location: Pick<StorageLocation, "id" | "name">;
  message: string;
}

/** What the overview's alert strip shows: unavailable locations, exceeded quotas and restricted background work. */
export function storageAlerts(
  locations: Pick<StorageLocation, "id" | "name" | "enabled" | "health" | "used_bytes" | "quota_bytes" | "background_restricted" | "restricted_reason">[],
  now: Date = new Date(),
): StorageAlert[] {
  const alerts: StorageAlert[] = [];
  for (const l of locations) {
    if (l.enabled && l.health.status === "unavailable") {
      const since = l.health.unavailable_since ? ` ${formatRelativeTime(l.health.unavailable_since, now)}` : "";
      alerts.push({
        kind: "unavailable",
        location: l,
        message: `${l.name} ${since ? `became unavailable${since}` : "is unavailable"}${l.health.error ? `: ${asSentence(l.health.error)}` : "."} Its files can’t be played until it’s back, except copies cached on this server. Nothing is removed from the library.`,
      });
    }
    if (l.quota_bytes && l.used_bytes != null && l.used_bytes >= l.quota_bytes) {
      alerts.push({ kind: "quota", location: l, message: `${l.name} is over its quota (${formatBytes(l.used_bytes)} of ${formatBytes(l.quota_bytes)}). Sonara stops placing new files there.` });
    }
    if (l.background_restricted) {
      alerts.push({
        kind: "restricted",
        location: l,
        message: `Background work on ${l.name} is paused${l.restricted_reason ? `: ${asSentence(l.restricted_reason)}` : "."} Playback still works.`,
      });
    }
  }
  return alerts;
}

/** Cache hits out of every lookup, or null when nothing was looked up. */
export function hitRatio(hits: number, misses: number): number | null {
  const total = hits + misses;
  return total > 0 ? hits / total : null;
}

export function formatPercent(ratio: number | null | undefined, digits = 0): string {
  if (ratio == null || !Number.isFinite(ratio)) return "—";
  return `${(ratio * 100).toFixed(digits)}%`;
}

export function formatCount(n: number | null | undefined): string {
  if (n == null || !Number.isFinite(n)) return "—";
  return n.toLocaleString("en-US");
}

/** The latest stored size in a usage series (snapshots are taken once a day; recent days can be empty). */
export function latestStored(days: Pick<UsageDay, "stored_bytes">[]): number | null {
  for (let i = days.length - 1; i >= 0; i -= 1) {
    const v = days[i].stored_bytes;
    if (v != null) return v;
  }
  return null;
}

// --- costs --------------------------------------------------------------------------------------------------------

/**
 * An estimated amount: "$1.24", "€0.0042" for small amounts, "< $0.0001" for tiny ones. Without a currency the
 * number alone ("1.24"). Callers label it as an estimate.
 */
export function formatCost(amount: number | null | undefined, currency: string | null | undefined): string {
  if (amount == null || !Number.isFinite(amount)) return "—";
  const abs = Math.abs(amount);
  const digits = abs > 0 && abs < 1 ? 4 : 2;
  const format = (value: number) => {
    if (currency && /^[A-Za-z]{3}$/.test(currency)) {
      try {
        return new Intl.NumberFormat("en-US", { style: "currency", currency: currency.toUpperCase(), minimumFractionDigits: 2, maximumFractionDigits: digits }).format(value);
      } catch {
        // An unknown code: the number and the code.
      }
      return `${value.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: digits })} ${currency.toUpperCase()}`;
    }
    return value.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: digits });
  };
  if (abs > 0 && abs < 0.0001) return `< ${format(0.0001)}`;
  return format(amount);
}

// --- connection tests ---------------------------------------------------------------------------------------------

export function formatDurationMs(ms: number | null | undefined): string {
  if (ms == null || !Number.isFinite(ms)) return "—";
  if (ms < 1000) return `${Math.round(ms)} ms`;
  return `${(ms / 1000).toFixed(ms < 10_000 ? 1 : 0)} s`;
}

export type StepStatus = "passed" | "failed" | "skipped";

export function stepStatus(step: Pick<TestStep, "ok" | "skipped">): StepStatus {
  return step.skipped ? "skipped" : step.ok ? "passed" : "failed";
}

export const STEP_STATUS_LABELS: Record<StepStatus, string> = { passed: "Passed", failed: "Failed", skipped: "Skipped" };

/** The step that failed, if any (the test stops at the first failure that makes the rest meaningless). */
export function failedStep(report: Pick<TestReport, "steps">): TestStep | null {
  return report.steps.find((s) => !s.skipped && !s.ok) ?? null;
}

/** One sentence for the whole test: "All 8 checks passed in 840 ms." or "Failed at “Write a test file”: The secret key is wrong (AccessDenied)." */
export function testReportSummary(report: TestReport): string {
  const failed = failedStep(report);
  if (!report.ok || failed) {
    if (failed) return `Failed at “${failed.label}”${failed.detail ? `: ${failed.detail}` : "."}`;
    return report.problems[0] ? `The test failed: ${report.problems[0]}` : "The test failed.";
  }
  const ran = report.steps.filter((s) => !s.skipped).length;
  const time = report.latency_ms != null ? ` in ${formatDurationMs(report.latency_ms)}` : "";
  return `All ${ran} check${ran === 1 ? "" : "s"} passed${time}.`;
}

// --- deleting -----------------------------------------------------------------------------------------------------

export interface LocationReferences {
  library_root?: { id: string; name: string } | string | boolean | number | null;
  copies?: number;
  cache_entries?: number;
  rules?: number;
  jobs?: number;
  vault_destinations?: number;
  vault_objects?: number;
}

/** What still uses a location, from DELETE's 409 `details.references`, as sentences. */
export function referenceLines(references: LocationReferences | null | undefined): string[] {
  if (!references) return [];
  const lines: string[] = [];
  const root = references.library_root;
  if (root) {
    const name = typeof root === "object" && "name" in root ? `“${root.name}”` : null;
    lines.push(`It backs the library folder ${name ?? ""}`.trimEnd() + ". Remove the folder from Library folders first (no files are deleted).");
  }
  const count = (n: number | undefined, one: string, many: string, then: string) => {
    if (n && n > 0) lines.push(`${n.toLocaleString("en-US")} ${n === 1 ? one : many}. ${then}`);
  };
  count(references.copies, "copy of a file is stored there", "copies of files are stored there", "Remove the copies or move them first.");
  count(references.cache_entries, "cached file came from there", "cached files came from there", "Evict them from the cache first.");
  count(references.rules, "routing rule uses it", "routing rules use it", "Change or delete the rules first.");
  count(references.jobs, "migration or replication job uses it", "migration or replication jobs use it", "Wait for them to finish or cancel them.");
  count(references.vault_destinations, "Sonara Vault backup destination uses it", "Sonara Vault backup destinations use it", "Remove them in Vault → Destinations first.");
  count(references.vault_objects, "Sonara Vault backup object is stored there", "Sonara Vault backup objects are stored there", "Removing the destination with “Forget” frees the location; nothing stored there is deleted.");
  return lines;
}

// --- direct playback check ----------------------------------------------------------------------------------------

export type ProbeResult = "ok" | "csp" | "error" | "timeout";

/**
 * The outcome of loading the test file in hidden audio elements: once plainly (what the page's Content Security Policy
 * allows) and once with `crossOrigin` (what the bucket's CORS allows, needed because the player sends sound through the
 * browser's audio processing for the equalizer and crossfades).
 */
export function directCheckVerdict(plain: ProbeResult, cors: ProbeResult | null): { ok: boolean; csp: boolean; corsProblem: boolean; text: string } {
  if (plain === "csp") {
    return { ok: false, csp: true, corsProblem: false, text: "The browser blocked the provider’s address: this page’s Content Security Policy doesn’t allow media from it yet." };
  }
  if (plain === "timeout") return { ok: false, csp: false, corsProblem: false, text: "The test file didn’t load within 15 seconds." };
  if (plain === "error") {
    return { ok: false, csp: false, corsProblem: false, text: "The browser couldn’t load the test file from the provider. The address may be unreachable from this browser, or the link may have expired." };
  }
  if (cors && cors !== "ok") {
    return {
      ok: false,
      csp: cors === "csp",
      corsProblem: cors !== "csp",
      text: "The file loads, but the provider doesn’t allow this site to read it (CORS). The player processes sound in the browser, so direct playback would be silent or fall back to playing through Sonara.",
    };
  }
  return { ok: true, csp: false, corsProblem: false, text: "Direct playback works in this browser." };
}

/** The value for SONARA_CSP_MEDIA_ORIGINS: the origins, space-separated (added to the pages' media-src). */
export function cspMediaOriginsValue(origins: string[]): string {
  return Array.from(new Set(origins.map((o) => o.trim()).filter(Boolean))).join(" ");
}

/** At most this many addresses go in the bucket's CORS rule (the API's limit). */
export const MAX_CORS_ORIGINS = 10;

/**
 * Addresses typed for the bucket's CORS rule (spaces, commas or new lines between them) as origins, such as
 * `https://music.example.com` or `http://192.168.1.5:8080`; anything with a path, or not http(s), is invalid.
 */
export function parseWebOrigins(text: string): { origins: string[]; invalid: string[] } {
  const origins: string[] = [];
  const invalid: string[] = [];
  for (const part of text.split(/[\s,]+/).filter(Boolean)) {
    let url: URL | null = null;
    try {
      url = new URL(part);
    } catch {
      url = null;
    }
    const plain = url && (url.protocol === "http:" || url.protocol === "https:") && url.pathname === "/" && !url.search && !url.hash && !url.username && !url.password;
    if (url && plain) origins.push(url.origin);
    else invalid.push(part);
  }
  return { origins: Array.from(new Set(origins)), invalid };
}

/** Why typed CORS addresses can't be sent, or null when they can. */
export function corsOriginsError(text: string): string | null {
  const { origins, invalid } = parseWebOrigins(text);
  if (invalid.length > 0) return `“${invalid[0]}” isn’t an address like https://music.example.com (no path after it).`;
  if (origins.length === 0) return "Enter the address you open Sonara from.";
  if (origins.length > MAX_CORS_ORIGINS) return `Up to ${MAX_CORS_ORIGINS} addresses.`;
  return null;
}

// --- cache policies -----------------------------------------------------------------------------------------------

/** Which settings each kind of cache policy has. */
export const CACHE_POLICY_PARAMS: Record<CachePolicyKind, ("min_plays" | "days" | "limit")[]> = {
  frequent: ["min_plays", "days", "limit"],
  recent: ["days", "limit"],
  favorites: ["limit"],
  playlist: [],
  artist: [],
  album: [],
};

export const CACHE_POLICY_DEFAULTS: Record<"min_plays" | "days" | "limit", number> = { min_plays: 5, days: 30, limit: 200 };

export function policyNeedsTarget(kind: CachePolicyKind): kind is "playlist" | "artist" | "album" {
  return kind === "playlist" || kind === "artist" || kind === "album";
}

const asCount = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) && v > 0 ? v : null);

/** One sentence for a policy: "Up to 200 recordings played at least 5 times in the last 30 days." */
export function describeCachePolicy(policy: { kind: CachePolicyKind; target: { name: string } | null; params: Record<string, unknown>; location: { name: string } | null }): string {
  const limit = asCount(policy.params.limit);
  const days = asCount(policy.params.days);
  const minPlays = asCount(policy.params.min_plays);
  const upTo = limit ? `Up to ${limit.toLocaleString("en-US")} recordings` : "Recordings";
  let text: string;
  switch (policy.kind) {
    case "frequent":
      text = `${upTo} played at least ${minPlays ?? 1} time${minPlays === 1 ? "" : "s"}${days ? ` in the last ${days} days` : ""}`;
      break;
    case "recent":
      text = `${upTo} played${days ? ` in the last ${days} days` : " recently"}`;
      break;
    case "favorites":
      text = limit ? `Up to ${limit.toLocaleString("en-US")} liked songs` : "Liked songs";
      break;
    default:
      text = policy.target ? `Everything in “${policy.target.name}”` : `${CACHE_POLICY_LABELS[policy.kind]} that no longer exists`;
  }
  return `${text}${policy.location ? `, from ${policy.location.name}` : ""}.`;
}

// --- library folders ----------------------------------------------------------------------------------------------

/** A library folder whose files are on a remote storage location (its path is `storage://<location id>`, not a folder). */
export function isRemoteRoot(root: { path: string; storage?: { remote: boolean } | null }): boolean {
  return Boolean(root.storage?.remote) || root.path.startsWith("storage://");
}

/** Where a library folder's files are, for display: its path, or for a remote folder the location's name and type. */
export function rootPlace(root: { path: string; storage?: { remote: boolean; location_name: string; kind: StorageKind; flavor: string } | null }): string {
  if (root.storage && isRemoteRoot(root)) return `${root.storage.location_name} (${flavorLabel(root.storage.kind, root.storage.flavor)})`;
  return root.path;
}

// --- small text helpers -------------------------------------------------------------------------------------------

/** Ends a message from the server with a full stop when it has none, so the next sentence reads on. */
export function asSentence(text: string): string {
  const t = text.trim();
  return !t || /[.!?…]$/.test(t) ? t : `${t}.`;
}

/** "Backblaze · Backblaze B2", or only the name when the two say the same ("This server"). */
export function providerLine(provider: { name: string; kind: StorageKind; flavor: string }, known?: readonly { kind: string; flavor: string; label: string }[]): string {
  const label = flavorLabel(provider.kind, provider.flavor, known);
  return label.trim().toLowerCase() === provider.name.trim().toLowerCase() ? provider.name : `${provider.name} · ${label}`;
}

/** Why a file is in the cache, in words: "kept when played", "prefetched (favorites)". */
export function cacheReasonLabel(reason: string | null | undefined): string | null {
  if (!reason) return null;
  if (reason === "played") return "kept when played";
  if (reason === "pinned") return "pinned";
  if (reason === "analysis") return "downloaded for analysis";
  if (reason.startsWith("prefetch:")) {
    const kind = reason.slice("prefetch:".length) as CachePolicyKind;
    return CACHE_POLICY_LABELS[kind] ? `prefetched (${CACHE_POLICY_LABELS[kind].toLowerCase()})` : "prefetched";
  }
  return reason.replace(/[_:]/g, " ");
}

/** The name of a cached file: its track, or what kind of file it is ("Album artwork"). */
export function cachedFileName(entry: { asset_type: string; track: { title: string } | null }): string {
  if (entry.track) return entry.track.title;
  if (entry.asset_type === "audio") return "A recording";
  const label = CONTENT_TYPE_LABELS[entry.asset_type as StorageContentType];
  if (label) return label.replace(/s$/, "");
  const text = entry.asset_type.replace(/_/g, " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}
