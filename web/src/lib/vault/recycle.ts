/**
 * Sonara Vault (Phase 40), W2: the recycle bin, permanent deletion, deletion records and the privacy explanation
 * (API.md → Vault → "Recycle bin"). Shapes follow the server's `schemas/vault_recycle.py` and the documented purge
 * preview and privacy answers; entries never carry absolute paths (a held file is its library and its path inside
 * it). Query keys live under `vaultKeys.bin`, which the `vault.bin` realtime event refreshes.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import { isApiError } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import { entityNoun } from "./entities";
import { errorReason } from "./protected-action";
import { vaultKeys } from "./realtime";

const enc = encodeURIComponent;

// --- vocabularies ----------------------------------------------------------------------------------------------

export const BIN_STATES = ["trashed", "expired", "restored", "purged"] as const;
export type BinState = (typeof BIN_STATES)[number];

/** The `state` filter of the list: `open` (the default) is `trashed` and `expired`. */
export const BIN_STATE_FILTERS = ["open", "trashed", "expired", "restored", "purged", "all"] as const;
export type BinStateFilter = (typeof BIN_STATE_FILTERS)[number];

export const BIN_STATE_LABELS: Record<BinState, string> = {
  trashed: "In the recycle bin",
  expired: "Expired",
  restored: "Restored",
  purged: "Deleted permanently",
};

export const BIN_STATE_FILTER_LABELS: Record<BinStateFilter, string> = {
  open: "In the bin (including expired)",
  trashed: "In the bin, not expired",
  expired: "Expired",
  restored: "Restored",
  purged: "Deleted permanently",
  all: "Everything",
};

/** Library items: moved to the bin on purpose (`library.manage`), restored with `vault.restore`. */
export const LIBRARY_TYPES = ["track", "album", "artist", "audio_file"] as const;
export type LibraryType = (typeof LIBRARY_TYPES)[number];

export const RESTORE_MODES = ["same_ids", "copy"] as const;
export type RestoreMode = (typeof RESTORE_MODES)[number];

export const DELETION_KINDS = [
  "user",
  "listening_history",
  "listening_selection",
  "insights_data",
  "watch_data",
  "timemachine_data",
  "blend_membership",
  "blend_data",
  "entity_purge",
  "track_purge",
  "file_purge",
] as const;
export type DeletionKind = (typeof DELETION_KINDS)[number];

export const DELETION_KIND_LABELS: Record<DeletionKind, string> = {
  user: "Account deleted",
  listening_history: "Listening history deleted",
  listening_selection: "Chosen plays deleted",
  insights_data: "Insights data deleted",
  watch_data: "Watch data deleted",
  timemachine_data: "Time Machine data deleted",
  blend_membership: "Someone left a Blend",
  blend_data: "Someone changed what they share in a Blend",
  entity_purge: "Deleted permanently from the bin",
  track_purge: "Recording deleted permanently",
  file_purge: "Audio file deleted permanently",
};

/** A held file's state, in words (the entry's own `note` says more when it has one). */
export const MEDIA_STATE_LABELS: Record<string, string> = {
  in_place: "Left in its library",
  moving: "Moving to the recycle bin folder",
  held: "Held in the recycle bin folder",
  trashed_in_place: "Kept where it is, out of the catalog",
  read_only: "Left in place: the library is read-only",
  not_managed: "Left in place: Sonara doesn’t manage this library’s files",
  shared: "Left in place: compilation parts are cut from it",
  not_present: "Wasn’t there to move",
  move_failed: "Couldn’t be moved",
  restored: "Back in its library",
  missing: "Missing",
  deleted: "Deleted",
  left_in_place: "Left in place",
};

export function mediaStateLabel(state: string | null | undefined): string {
  if (!state) return "Unknown";
  return MEDIA_STATE_LABELS[state] ?? state.replace(/_/g, " ");
}

// --- shapes ----------------------------------------------------------------------------------------------------

/** The fields of a Vault job the recycle bin shows (a `trash` or `purge` job; `GET /vault/jobs/{id}` has the rest). */
export interface BinJob {
  id: UUID;
  kind: string;
  status: string;
  step: string | null;
  waiting_for: string | null;
  error: string | null;
}

export interface BinEntry {
  id: UUID;
  entity_type: string;
  entity_id: string;
  label: string;
  owner_id: UUID | null;
  owner: string | null;
  /** Someone's own thing (a playlist, a collection…); false for library items. */
  personal: boolean;
  deleted_by_id: UUID | null;
  deleted_by: string | null;
  reason: string | null;
  operation_id: UUID | null;
  state: BinState;
  restorable: boolean;
  /** Why it can't come back, when it can't. */
  blocker: string | null;
  deleted_at: string;
  expires_at: string | null;
  restored_at: string | null;
  purged_at: string | null;
  /** The album or artist entry this recording belongs to. */
  group_id: UUID | null;
  /** An album's or artist's recordings by state. */
  children: Record<string, number>;
  has_snapshot: boolean;
  copy_possible: boolean;
  files: number;
  held_files: number;
}

export interface BinEntryPage {
  items: BinEntry[];
  next_cursor: string | null;
}

/** One file of an entry, its path relative to its library. */
export interface BinMedia {
  audio_file_id: string | null;
  root_id: string | null;
  root: string | null;
  relative_path: string | null;
  size: number | null;
  sha256: string | null;
  state: string | null;
  note: string | null;
  trash_path: string | null;
  restored_path: string | null;
}

export interface BinEntryDetail extends BinEntry {
  relationships: Record<string, unknown>;
  media: BinMedia[];
  entries: BinEntry[];
}

export interface TrashRequest {
  entity_type: LibraryType;
  ids: string[];
  reason?: string | null;
  remove_files?: boolean;
}

export interface TrashResult {
  entries: BinEntry[];
  /** Files on a storage location, or more than 20, move in a `trash` job. */
  job: BinJob | null;
}

export interface RestoreResult {
  entry_id: UUID;
  state: BinState;
  restored_as: string;
  notes: string[];
}

export interface BulkRestoreResult {
  results: { entry_id: UUID; ok: boolean; state: BinState | null; restored_as: string | null; notes: string[]; error: string | null; reason: string | null }[];
}

/** Recovery points made before a deletion that still hold the data (`deletions.points_summary`). */
export interface PointsSummary {
  count: number;
  oldest_at: string | null;
  newest_at: string | null;
  /** The latest retention expiry, when every point has one; null when some are pinned or open-ended. */
  expires_by: string | null;
  open_ended: number;
  pinned: number;
  protected_until: string | null;
  /** The latest provider lock on a stored copy: nothing can remove it earlier. */
  locked_until: string | null;
  destinations: { id: string; name: string; locked_until: string | null }[];
}

export interface PurgePreview {
  entry_id: UUID;
  entity_type: string;
  label: string;
  /** What `confirm` must be. */
  count: number;
  items: { entry_id: UUID; entity_type: string; entity_id: string; label: string }[];
  entities: { recordings: number; audio_files: number; other: number };
  files: { delete: number; delete_bytes: number; left_in_place: number };
  /** Library items only (empty for other things). */
  shared: {
    playlist_slots?: number;
    playlists?: number;
    favorites?: number;
    collection_requirements?: number;
    plays?: number;
    compilation_parts?: { track_id: string; title: string | null; in_recycle_bin: boolean }[];
  };
  recovery_points: PointsSummary;
  media_backups: { files: number; points: number; destinations: { name: string; immutable_days: number | null }[] } | null;
  protection: { kind: string; requirement: string } | null;
  blockers: string[];
  consequence: string;
}

export interface PurgeResult {
  purged: number;
  job: BinJob | null;
}

export interface BulkPurgeResult {
  results: { entry_id: UUID; ok: boolean; purged: number | null; job_id: UUID | null; error: string | null }[];
}

export interface DeletionRecord {
  id: UUID;
  kind: DeletionKind | string;
  subject: Record<string, unknown>;
  actor_id: UUID | null;
  reason: string | null;
  created_at: string;
  mirrored_at: string | null;
}

export interface DeletionRecordPage {
  items: DeletionRecord[];
  next_cursor: string | null;
}

export interface PrivacyDeletion {
  id: UUID;
  kind: string;
  created_at: string;
  scope: string | null;
  since: string | null;
  points: PointsSummary;
  text: string;
}

/** `GET /vault/privacy`: what recovery points still hold of someone's deleted data, and what deleting more would leave. */
export interface PrivacyExplanation {
  user_id: UUID;
  points: PointsSummary;
  deletions: PrivacyDeletion[];
  history_deletion: string;
  /** Phase 43: deleting chosen plays, and what Insights keeps about them (`DELETE /insights/data`). */
  selection_deletion: string;
  insights_deletion: string;
  /** What no deletion reaches: files that were downloaded or sent. */
  downloaded_files: string;
  watch_deletion: string;
  /** Phase 41: deleting all Time Machine data (`DELETE /timemachine/data`). */
  timemachine_deletion: string;
  /** Phase 42: leaving a Blend. */
  blend_deletion: string;
  account_deletion: string;
  /** Restores apply these deletions again. */
  reapplied: boolean;
}

/** `GET /vault/recycle-bin/retention`. */
export interface BinRetention {
  days: number;
  purge_files: boolean;
}

export interface BinFilters {
  entity_type?: string;
  state?: BinStateFilter;
  q?: string;
  owner_id?: string;
  deleted_by_id?: string;
  group_id?: string;
  limit?: number;
}

// --- client ----------------------------------------------------------------------------------------------------

const BIN = "/vault/recycle-bin";

export const recycleApi = {
  list: (filters: BinFilters, cursor?: string | null) =>
    api.get<BinEntryPage>(BIN, { query: { ...filters, state: filters.state === "open" ? undefined : filters.state, cursor: cursor ?? undefined } }),
  entry: (id: UUID) => api.get<BinEntryDetail>(`${BIN}/${enc(id)}`),
  retention: () => api.get<BinRetention>(`${BIN}/retention`),
  trash: (body: TrashRequest) => api.post<TrashResult>(`${BIN}/trash`, body),
  restore: (id: UUID, mode: RestoreMode = "same_ids", options: { waitForProtection?: boolean } = {}) => api.post<RestoreResult>(`${BIN}/${enc(id)}/restore`, { mode }, options),
  restoreMany: (ids: UUID[], mode: RestoreMode = "same_ids") => api.post<BulkRestoreResult>(`${BIN}/restore`, { ids, mode }),
  purgePreview: (id: UUID) => api.post<PurgePreview>(`${BIN}/${enc(id)}/purge/preview`),
  purge: (id: UUID, confirm: number, options: { waitForProtection?: boolean } = {}) => api.post<PurgeResult>(`${BIN}/${enc(id)}/purge`, { confirm }, options),
  purgeMany: (ids: UUID[], confirm: number, options: { waitForProtection?: boolean } = {}) => api.post<BulkPurgeResult>(`${BIN}/purge`, { ids, confirm }, options),
  deletionRecords: (kind: string | null, cursor?: string | null) =>
    api.get<DeletionRecordPage>("/vault/deletion-records", { query: { kind: kind ?? undefined, cursor: cursor ?? undefined } }),
  privacy: (userId?: UUID | null) => api.get<PrivacyExplanation>("/vault/privacy", { query: { user_id: userId ?? undefined } }),
};

export const recycleKeys = {
  all: vaultKeys.bin,
  lists: [...vaultKeys.bin, "list"] as const,
  list: (filters: BinFilters) => [...vaultKeys.bin, "list", filters] as const,
  entry: (id: UUID) => [...vaultKeys.bin, "entry", id] as const,
  preview: (id: UUID) => [...vaultKeys.bin, "purge-preview", id] as const,
  retention: [...vaultKeys.bin, "retention"] as const,
  records: (kind: string | null) => [...vaultKeys.bin, "deletion-records", kind ?? "all"] as const,
  privacy: (userId: UUID | null) => [...vaultKeys.bin, "privacy", userId ?? "me"] as const,
};

// --- who may do what -------------------------------------------------------------------------------------------

export interface BinViewer {
  id: UUID;
  use: boolean;
  restore: boolean;
  manage: boolean;
}

export function isLibraryItem(entityType: string): boolean {
  return (LIBRARY_TYPES as readonly string[]).includes(entityType);
}

export function isOpen(entry: Pick<BinEntry, "state">): boolean {
  return entry.state === "trashed" || entry.state === "expired";
}

/**
 * What the person may do with an entry, as the server decides it (`recycle.can_restore` / `can_purge`): restore
 * whatever they can see (their own things, library items with `vault.restore`, everything with `vault.manage`) while
 * it's in the bin and restorable; delete permanently their own personal things, and anything with `vault.manage`.
 */
export function entryActions(entry: Pick<BinEntry, "state" | "restorable" | "copy_possible" | "owner_id">, viewer: BinViewer): { restore: boolean; restoreCopy: boolean; purge: boolean } {
  const open = isOpen(entry);
  const own = entry.owner_id !== null && entry.owner_id === viewer.id && viewer.use;
  return {
    restore: open && entry.restorable,
    restoreCopy: open && entry.copy_possible,
    purge: open && (viewer.manage || own),
  };
}

// --- refusals explained --------------------------------------------------------------------------------------------

/** A restore refusal (409) in plain words, with whether "Restore as a copy" would work. */
export function restoreRefusal(error: unknown, noun = "item"): { title: string; text: string; copyPossible: boolean } | null {
  if (!isApiError(error) || error.status !== 409) return null;
  const reason = errorReason(error);
  const message = error.message;
  switch (reason) {
    case "conflict": {
      const copyPossible = error.details?.copy_possible === true;
      return {
        title: `Something else took the ${noun}’s place`,
        text: copyPossible
          ? `Something with the same name or id exists now, so it can’t come back as it was. You can restore it as a copy with new ids, named “… (restored)”.`
          : `Something with the same name or id exists now, so it can’t come back as it was. Rename or remove that one first.`,
        copyPossible,
      };
    }
    case "missing_reference":
      return { title: "It pointed at something that’s gone", text: `${message} Restore what it belonged to first (for example its owner’s account or its folder), or delete it permanently.`, copyPossible: false };
    case "library_unavailable":
      return { title: "Its library isn’t available", text: `${message} Check the library in Settings → Libraries, then try again.`, copyPossible: false };
    case "move_failed":
      return { title: "A file couldn’t be moved back", text: `${message} Nothing was restored; the file is still in the recycle bin folder.`, copyPossible: false };
    case "not_restorable":
      return { title: "It can’t be restored", text: message, copyPossible: false };
    default:
      return { title: "It couldn’t be restored", text: message, copyPossible: false };
  }
}

/** A purge refusal (409) in plain words: compilation parts, a wrong confirmation count. Null for others. */
export function purgeRefusal(error: unknown): { title: string; text: string; count?: number } | null {
  if (!isApiError(error) || error.status !== 409 || error.code !== "conflict") return null;
  const reason = errorReason(error);
  if (reason === "compilation_parts") {
    return { title: "Compilation parts are cut from these recordings", text: "Parts of a compilation play audio from these recordings, so they can’t be deleted permanently. Remove the parts first (Imports → Compilations), then try again." };
  }
  if (reason === "confirm") {
    const count = typeof error.details?.count === "number" ? error.details.count : undefined;
    return { title: "The number didn’t match", text: count !== undefined ? `It now deletes ${count.toLocaleString("en-US")}. Check the preview again and type that number.` : error.message, count };
  }
  return { title: "It couldn’t be deleted permanently", text: error.message };
}

/** The bulk purge confirmation: the sum of the previews' counts (what `POST /vault/recycle-bin/purge` checks). */
export function bulkConfirmCount(previews: readonly Pick<PurgePreview, "count">[]): number {
  return previews.reduce((sum, p) => sum + p.count, 0);
}

/** Whether a typed confirmation matches `count` (digits only, thousands separators allowed). */
export function confirmMatches(typed: string, count: number): boolean {
  const digits = typed.replace(/[\s,.’']/g, "");
  return /^\d+$/.test(digits) && Number(digits) === count;
}

// --- words -----------------------------------------------------------------------------------------------------

const DAY_MS = 24 * 60 * 60 * 1000;

/**
 * When an entry leaves the bin, in words. Library items only expire (they stay restorable until someone deletes
 * them permanently, or Vault's "delete expired files" setting does); everything else is deleted permanently when
 * its time is up (`recycle_purge.expire`).
 */
export function expiryText(entry: Pick<BinEntry, "state" | "expires_at" | "entity_type">, now: Date = new Date(), format: (iso: string) => string = (iso) => iso.slice(0, 10)): string | null {
  const library = isLibraryItem(entry.entity_type);
  if (entry.state === "expired") return "Expired: still restorable until someone deletes it permanently";
  if (entry.state !== "trashed" || !entry.expires_at) return null;
  const left = new Date(entry.expires_at).getTime() - now.getTime();
  if (!Number.isFinite(left)) return null;
  const when = format(entry.expires_at);
  const verb = library ? "Expires" : "Deleted permanently";
  if (left <= 0) return `${verb} at the next daily cleanup (due ${when})`;
  const days = Math.ceil(left / DAY_MS);
  return days <= 1 ? `${verb} within a day (${when})` : `${verb} in ${days} days (${when})`;
}

/** "Deleted by Sam", "Deleted by you", or nothing known. */
export function deletedByText(entry: Pick<BinEntry, "deleted_by" | "deleted_by_id">, meId: UUID): string {
  if (entry.deleted_by_id && entry.deleted_by_id === meId) return "Deleted by you";
  return entry.deleted_by ? `Deleted by ${entry.deleted_by}` : "Deleted";
}

/** An album's or artist's recordings by state, in words ("12 recordings in the bin, 2 restored"). */
export function childrenText(children: Record<string, number>): string | null {
  const parts: string[] = [];
  const order: BinState[] = ["trashed", "expired", "restored", "purged"];
  const words: Record<BinState, string> = { trashed: "in the bin", expired: "expired", restored: "restored", purged: "deleted permanently" };
  for (const state of order) {
    const n = children[state] ?? 0;
    if (n > 0) parts.push(`${n.toLocaleString("en-US")} ${parts.length === 0 ? (n === 1 ? "recording " : "recordings ") : ""}${words[state]}`);
  }
  return parts.length ? parts.join(", ") : null;
}

/** A deletion record's subject in words: ids, scopes, times and library-relative paths only. */
export function subjectText(record: Pick<DeletionRecord, "kind" | "subject">): string {
  const s = record.subject ?? {};
  const str = (key: string): string | null => (typeof s[key] === "string" && s[key] ? (s[key] as string) : null);
  const short = (id: string | null) => (id ? id.slice(0, 8) : "unknown");
  switch (record.kind) {
    case "user":
      return `Account ${short(str("user_id"))}`;
    case "listening_history":
      return [`Account ${short(str("user_id"))}`, str("since") ? `plays since ${str("since")!.slice(0, 10)}` : "all plays", str("before") ? `before ${str("before")!.slice(0, 10)}` : null].filter(Boolean).join(", ");
    case "watch_data":
      return [`Account ${short(str("user_id"))}`, str("scope") === "history" ? "monitoring history" : str("scope") === "all" ? "all Watch data" : str("scope")].filter(Boolean).join(", ");
    case "listening_selection": // which plays is the person's own business
      return `Account ${short(str("user_id"))}, chosen plays`;
    case "insights_data":
      return [`Account ${short(str("user_id"))}`, s.dashboards === true ? "dashboards and reports too" : null].filter(Boolean).join(", ");
    case "timemachine_data":
      return `Account ${short(str("user_id"))}`;
    case "blend_membership":
    case "blend_data": // the server doesn't say who
      return `Blend ${short(str("blend_id"))}`;
    case "entity_purge":
      return `${entityNoun(str("entity_type") ?? "item")} ${short(str("entity_id"))}`;
    case "track_purge": {
      const files = Array.isArray(s.files) ? s.files.length : 0;
      return `Recording ${short(str("track_id"))}${files ? `, ${files} file${files === 1 ? "" : "s"}` : ""}`;
    }
    case "file_purge":
      return str("relative_path") ?? `Audio file ${short(str("audio_file_id"))}`;
    default:
      return "";
  }
}

/** "Deleted 3 things" for a bulk result line. */
export function resultSummary(ok: number, failed: number, verb: string): string {
  const done = `${ok.toLocaleString("en-US")} ${verb}`;
  return failed ? `${done}, ${failed.toLocaleString("en-US")} couldn’t be` : done;
}
