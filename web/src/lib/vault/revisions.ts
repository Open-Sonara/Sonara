/**
 * Sonara Vault (Phase 40), W2: revision history (API.md → Vault → "Revisions"). Earlier states of what people
 * configure (playlists, smart playlists, folders, workflows, settings groups, profiles, storage rules, module
 * settings, themes), compared with each other or with the item now and restored through the service that owns the
 * item; Flow graphs as versions (compare, restore into the draft); and the metadata editor's field history, restored
 * one field or one change at a time. Every restore keeps the state it replaces as a revision first
 * (`undo_revision_id`), so restoring that one undoes it.
 *
 * Secrets never reach a revision (the server keeps allowlisted fields only and leaves out values that look secret,
 * naming them in `redacted`); the helpers here still show only "changed" for a redacted or secret-looking field or
 * value, and for Flow fields the server marks secret.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { ChangeSet, ISODateTime, UUID } from "@/lib/api/types";
import { fieldLabel as metadataFieldLabel, formatChangeValue } from "@/lib/metadata/sources";
import { entityNoun, plural } from "./entities";
import { errorReason, isConflict } from "./protected-action";
import { vaultKeys } from "./realtime";

const enc = encodeURIComponent;

// --- revisions -------------------------------------------------------------------------------------------------

/** What made the change a revision was kept before. */
export const REVISION_SOURCES = ["user", "system", "flow", "migration", "restore", "import"] as const;
export type RevisionSource = (typeof REVISION_SOURCES)[number];

export const SOURCE_LABELS: Record<RevisionSource, string> = {
  user: "An edit",
  system: "Sonara",
  flow: "A Flow workflow",
  migration: "A migration",
  restore: "A restore",
  import: "An import",
};

export function sourceLabel(source: string): string {
  return SOURCE_LABELS[source as RevisionSource] ?? source.replace(/_/g, " ");
}

export interface Revision {
  id: UUID;
  entity_type: string;
  entity_id: string;
  /** Counts per item, from 1. */
  number: number;
  name: string;
  /** What was about to change ("Before it was renamed"). */
  summary: string;
  source: string;
  actor_id: UUID | null;
  owner_id: UUID | null;
  operation_id: UUID | null;
  /** Kept on its own, never folded into the changes that followed (replacements, merges, publishing, restores). */
  significant: boolean;
  created_at: ISODateTime;
  /** A summary of the state: a playlist's `entries` and `visibility`, a workflow's `enabled` and `version`, a settings group's `redacted`, a profile's `scope`. */
  details: Record<string, unknown>;
}

export interface RevisionDetail extends Revision {
  state: Record<string, unknown> | null;
}

export interface RevisionPage {
  items: Revision[];
  next_cursor: string | null;
}

export interface RevisionFilters {
  entity_type?: string;
  entity_id?: string;
  /** Only revisions of items you own. */
  mine?: boolean;
  limit?: number;
}

export interface FieldChange {
  field: string;
  before: unknown;
  after: unknown;
}

export interface RevisionEntryRef {
  id: string | null;
  track_id: string | null;
  title: string | null;
  artist: string | null;
}

export interface RevisionMember {
  user_id: string;
  role: string;
  can_remove?: boolean;
  can_reorder?: boolean;
}

export interface RevisionCompare {
  a: Revision;
  /** Null when compared with the item as it is now (`current`). */
  b: Revision | null;
  current: boolean;
  fields: FieldChange[];
  members?: { added: RevisionMember[]; removed: RevisionMember[]; changed: RevisionMember[] };
  entries?: {
    before: number;
    after: number;
    added_count: number;
    removed_count: number;
    /** Entries in both that changed places. */
    moved: number;
    added: RevisionEntryRef[];
    removed: RevisionEntryRef[];
    /** More than 500 were added or removed; only the first 500 of each are listed. */
    truncated: boolean;
  };
}

export const RESTORE_MODES = ["entries", "replace", "duplicate"] as const;
export type RevisionRestoreMode = (typeof RESTORE_MODES)[number];

export interface RevisionRestoreRequest {
  mode?: RevisionRestoreMode | null;
  /** Playlists, mode `entries`: which of the revision's entries to put back (all missing ones when empty). */
  entry_ids?: string[];
}

export const UNAVAILABLE_REASONS = ["missing", "unavailable", "not_matched"] as const;
export type UnavailableReason = (typeof UNAVAILABLE_REASONS)[number];

export interface UnavailableEntry {
  entry_id: string | null;
  track_id: string | null;
  title: string | null;
  artist: string | null;
  external_recording_id: string | null;
  reason: UnavailableReason | (string & {});
}

export interface RevisionRestoreResult {
  revision: Revision;
  mode: RevisionRestoreMode;
  /** The revision holding what was there before: restoring it undoes this restore (null for a duplicate). */
  undo_revision_id: UUID | null;
  entity_type: string;
  entity_id: string;
  notes: string[];
  /** Playlists: the playlist restored, or the new one a duplicate made. */
  playlist_id?: UUID;
  restored?: number;
  already_present?: number;
  removed?: number;
  kept?: number;
  unavailable_count?: number;
  /** At most 200. */
  unavailable?: UnavailableEntry[];
}

// --- Flow versions ---------------------------------------------------------------------------------------------

export interface FlowNodeRef {
  node_id: string;
  type: string;
  label: string;
}

export type FlowConfigChange = { key: string; secret: true } | { key: string; before: unknown; after: unknown; secret?: false };

export interface FlowNodeChange extends FlowNodeRef {
  config: FlowConfigChange[];
  fields: FieldChange[];
  /** Moved on the canvas. */
  moved: boolean;
}

export interface FlowEdgeRef {
  source: string;
  source_port: string | null;
  target: string;
  target_port: string | null;
}

export interface FlowVersionCompare {
  workflow_id: UUID;
  a: number;
  /** Null: compared with the draft. */
  b: number | null;
  draft: boolean;
  nodes: { added: FlowNodeRef[]; removed: FlowNodeRef[]; changed: FlowNodeChange[] };
  edges: { added: FlowEdgeRef[]; removed: FlowEdgeRef[] };
  /** Variable names. */
  variables: { added: string[]; removed: string[]; changed: string[] };
}

export interface FlowReviewItem {
  node_id: string;
  label: string;
  message: string;
}

export interface FlowVersionRestoreReview {
  permissions: string[];
  permissions_missing: string[];
  destructive: FlowReviewItem[];
  external: FlowReviewItem[];
  acquisition: FlowReviewItem[];
  modules_missing: { id: string; version: string }[];
  needs_setup: { node_id: string | null; field: string }[];
  scope: string;
  validation: { errors: { node_id: string | null; field: string | null; message: string }[]; warnings: { node_id: string | null; field: string | null; message: string }[] };
}

export interface FlowVersionRestoreResult {
  workflow_id: UUID;
  version: number;
  draft_revision: number;
  review_required: true;
  /** Holds a step that deletes, sends data out or downloads music. */
  risky: boolean;
  enabled: boolean;
  /** The workflow was on and is now off (a risky graph). */
  turned_off: boolean;
  /** Node id → confirmations of permanent actions that came back off. */
  confirmations_turned_off: Record<string, string[]>;
  review: FlowVersionRestoreReview;
}

// --- metadata field history ------------------------------------------------------------------------------------

export const METADATA_ENTITY_TYPES = ["track", "album", "artist"] as const;
export type MetadataEntityType = (typeof METADATA_ENTITY_TYPES)[number];

/** A change set as the history answers it (Phase 40 adds `operation_id` and `restored_from_id`). */
export interface HistoryChangeSet extends ChangeSet {
  operation_id?: UUID | null;
  restored_from_id?: UUID | null;
}

export interface HistoryEntry {
  id: UUID;
  entity_type: string;
  entity_id: UUID;
  field: string;
  old_value: unknown;
  new_value: unknown;
  old_locked: boolean | null;
  new_locked: boolean | null;
  created_at: ISODateTime;
  /** A field-level restore can put its value back. */
  restorable: boolean;
}

export interface FieldHistoryEntry extends HistoryEntry {
  change_set: HistoryChangeSet;
}

export interface FieldHistoryPage {
  items: FieldHistoryEntry[];
  next_cursor: string | null;
}

export interface HistoryChangeSetDetail extends HistoryChangeSet {
  entries: HistoryEntry[];
}

export type RestoreValue = "old" | "new";
export type FieldConflictPolicy = "refuse" | "overwrite";
export type ChangeConflictPolicy = "refuse" | "skip" | "overwrite";

/** A later change someone made to a field being restored. */
export interface RestoreConflict {
  entry_id: UUID;
  entity_type: string;
  entity_id: UUID;
  field: string;
  change_set_id: UUID;
  history_id: UUID;
  actor_id: UUID | null;
  action: string;
  summary: string;
  created_at: ISODateTime;
}

export interface MetadataRestoreResult {
  /** The restore itself (undoable); null when every field already held the value. */
  change_set: HistoryChangeSet | null;
  restored: { entry_id: UUID; field: string }[];
  unchanged: { entry_id: UUID; field: string }[];
  skipped: RestoreConflict[];
  notes: string[];
}

/** At most this many entries in one change restore. */
export const MAX_RESTORE_ENTRIES = 1000;

// --- client ----------------------------------------------------------------------------------------------------

export const revisionsApi = {
  list: (filters: RevisionFilters = {}, cursor?: string | null) =>
    api.get<RevisionPage>("/vault/revisions", {
      query: { entity_type: filters.entity_type || undefined, entity_id: filters.entity_id || undefined, mine: filters.mine ? true : undefined, limit: filters.limit, cursor: cursor ?? undefined },
    }),
  get: (id: UUID) => api.get<RevisionDetail>(`/vault/revisions/${enc(id)}`),
  /** From revision `a` to revision `b` of the same item, or to the item now (`b` omitted). */
  compare: (a: UUID, b?: UUID | null) => api.get<RevisionCompare>("/vault/revisions/compare", { query: { a, b: b ?? undefined } }),
  restore: (id: UUID, body: RevisionRestoreRequest = {}) =>
    api.post<RevisionRestoreResult>(`/vault/revisions/${enc(id)}/restore`, { mode: body.mode ?? null, entry_ids: body.entry_ids ?? [] }),
  /** Version `a` against version `b`, or against the draft (`b` omitted). */
  flowCompare: (workflowId: UUID, a: number, b?: number | null) =>
    api.get<FlowVersionCompare>(`/vault/revisions/flow/${enc(workflowId)}/versions/compare`, { query: { a, b: b ?? undefined } }),
  flowRestore: (workflowId: UUID, number: number, body: { discard_draft?: boolean } = {}) =>
    api.post<FlowVersionRestoreResult>(`/vault/revisions/flow/${enc(workflowId)}/versions/${number}/restore`, { discard_draft: body.discard_draft ?? false }),
};

export const metadataHistoryApi = {
  list: (params: { entity_type: MetadataEntityType; entity_id: UUID; field?: string | null; limit?: number }, cursor?: string | null) =>
    api.get<FieldHistoryPage>("/metadata/history", {
      query: { entity_type: params.entity_type, entity_id: params.entity_id, field: params.field || undefined, limit: params.limit, cursor: cursor ?? undefined },
    }),
  /** A change set with its entries (ids and `restorable` included). */
  change: (id: UUID) => api.get<HistoryChangeSetDetail>(`/metadata/changes/${enc(id)}`),
  restoreField: (entryId: UUID, body: { value: RestoreValue; on_conflict?: FieldConflictPolicy }) =>
    api.post<MetadataRestoreResult>(`/metadata/history/${enc(entryId)}/restore`, { value: body.value, on_conflict: body.on_conflict ?? "refuse" }),
  restoreChange: (id: UUID, body: { value: RestoreValue; on_conflict?: ChangeConflictPolicy; entry_ids?: UUID[] }) =>
    api.post<MetadataRestoreResult>(`/metadata/changes/${enc(id)}/restore`, { value: body.value, on_conflict: body.on_conflict ?? "refuse", entry_ids: body.entry_ids ?? [] }),
};

export const revisionKeys = {
  all: [...vaultKeys.all, "revisions"] as const,
  lists: [...vaultKeys.all, "revisions", "list"] as const,
  list: (filters: RevisionFilters) => [...vaultKeys.all, "revisions", "list", filters] as const,
  /** One item's revisions (any filters). */
  entity: (entityType: string, entityId: string) => [...vaultKeys.all, "revisions", "list", { entity_type: entityType, entity_id: entityId }] as const,
  /** One item's revisions as choices for "compare with" (a plain page, not the paged list). */
  options: (entityType: string, entityId: string) => [...vaultKeys.all, "revisions", "options", entityType, entityId] as const,
  one: (id: UUID) => [...vaultKeys.all, "revisions", "one", id] as const,
  compare: (a: UUID, b: UUID | null) => [...vaultKeys.all, "revisions", "compare", a, b ?? "now"] as const,
  flowCompare: (workflowId: UUID, a: number, b: number | null) => [...vaultKeys.all, "revisions", "flow", workflowId, a, b ?? "draft"] as const,
};

/** Under `metadata`, so the editor's catalog refresh (`useRefreshCatalog`) reloads them after an edit or an undo. */
export const metadataHistoryKeys = {
  all: ["metadata", "history"] as const,
  list: (entityType: string, entityId: string, field: string | null) => ["metadata", "history", entityType, entityId, field ?? "all"] as const,
  change: (id: UUID) => ["metadata", "history", "change", id] as const,
};

/** The revision history page, opened on one item's history. */
export function revisionsHref(entityType: string, entityId: string): string {
  return `/vault/revisions?entity_type=${enc(entityType)}&entity_id=${enc(entityId)}`;
}

// --- restore modes ---------------------------------------------------------------------------------------------

const MODES: Record<string, readonly RevisionRestoreMode[]> = {
  playlist: ["entries", "replace", "duplicate"],
  smart_playlist: ["replace", "duplicate"],
};

/** The modes the server offers for an entity type, the default first. */
export function restoreModes(entityType: string): readonly RevisionRestoreMode[] {
  return MODES[entityType] ?? ["replace"];
}

export interface ModeText {
  label: string;
  description: string;
}

/** A restore mode in plain words, for this entity type. */
export function modeText(entityType: string, mode: RevisionRestoreMode): ModeText {
  const noun = entityNoun(entityType);
  if (mode === "entries") {
    return {
      label: "Put back missing tracks",
      description: "Adds back the tracks this revision had that the playlist no longer holds, each after the track it followed. Tracks added or moved since stay where they are; the name, description and sharing don’t change.",
    };
  }
  if (mode === "duplicate") {
    return {
      label: entityType === "smart_playlist" ? "Make a new smart playlist from it" : "Make a new playlist from it",
      description: `Makes a private copy called “… (restored)” from this revision and leaves the ${noun} as it is. This works even after the ${noun} was deleted.`,
    };
  }
  switch (entityType) {
    case "playlist":
      return {
        label: "Make it exactly this revision",
        description: "The playlist gets this revision’s tracks in the same order, duplicates included; tracks added since are removed. Its name, description, sharing and cover come back too.",
      };
    case "smart_playlist":
      return { label: "Bring back these rules", description: "The rules, sorting and limits come back, with the name, description and sharing. Its tracks follow from the rules." };
    case "playlist_folder":
      return { label: "Bring back the name and place", description: "The folder gets its old name back, and its old parent folder if that still exists." };
    case "flow_workflow":
      return {
        label: "Bring back the name, options and sharing",
        description: "Its steps don’t change: those are versions, restored from the editor. A restore can turn the workflow off when the revision was off, but never turns it on.",
      };
    case "settings":
      return { label: "Bring back these settings", description: "The group’s saved values come back as a save of the settings page would apply them. Fields that weren’t kept stay as they are." };
    case "module_config":
      return { label: "Bring back these settings", description: "The module’s plain settings come back and are sent to the module. Secret settings stay as they are." };
    case "storage_rule":
      return { label: "Bring back this rule", description: "The rule’s settings come back. A rule that moves files and deletes the source comes back turned off." };
    case "theme":
      return { label: "Bring back this theme", description: "The theme’s stored settings come back, checked as on install. Images deleted since are left out." };
    default:
      return { label: `Bring back this ${noun}`, description: `The ${noun} gets this revision’s settings back, checked as when you save it.` };
  }
}

/** A restore of this mode replaces the item's current state (so it keeps an undo revision); a duplicate doesn't. */
export function restoreIsUndoable(mode: RevisionRestoreMode): boolean {
  return mode !== "duplicate";
}

// --- refusals --------------------------------------------------------------------------------------------------

/** 409 `entity_deleted`: the item no longer exists (restore it from the recycle bin, or duplicate a playlist). */
export function isEntityDeleted(error: unknown): boolean {
  return isConflict(error, "entity_deleted");
}

/** 409 `owner_gone`: the playlist's owner no longer has an active account. */
export function isOwnerGone(error: unknown): boolean {
  return isConflict(error, "owner_gone");
}

/** 409 `draft_unpublished`: the workflow's draft holds changes that aren't published. */
export function isDraftUnpublished(error: unknown): boolean {
  return isConflict(error, "draft_unpublished");
}

/** 409 `restore_conflict`: someone changed these metadata fields since. */
export function isRestoreConflict(error: unknown): boolean {
  return isConflict(error, "restore_conflict");
}

/** The later changes a `restore_conflict` lists. */
export function restoreConflicts(error: unknown): RestoreConflict[] {
  if (errorReason(error) !== "restore_conflict") return [];
  const details = (error as { details?: Record<string, unknown> }).details ?? {};
  return Array.isArray(details.conflicts) ? (details.conflicts as RestoreConflict[]) : [];
}

// --- showing values --------------------------------------------------------------------------------------------

const SECRET_KEY = /password|secret|token|api_?key|credential|private_key|passphrase|cookie|identity/i;
const SECRET_VALUE = /^(enc:v1:|gAAAAA|AGE-SECRET-KEY-)|-----BEGIN [A-Z ]*PRIVATE KEY-----|:\/\/[^/\s:@]+:[^/\s@]+@/;

/** A key whose value is never shown (only that it changed). */
export function isSecretKey(key: string): boolean {
  return SECRET_KEY.test(key);
}

/** A value that looks like a secret (encrypted values, age identities, private keys, credentials in addresses). */
export function looksSecret(value: unknown): boolean {
  if (typeof value === "string") return SECRET_VALUE.test(value);
  if (Array.isArray(value)) return value.some(looksSecret);
  if (value && typeof value === "object") return Object.entries(value).some(([k, v]) => secretUnder(k, v) || looksSecret(v));
  return false;
}

/** A value under this key that is never shown: text or structures under a secret-sounding key (booleans, numbers and empty values are fine, as on the server). */
export function secretUnder(key: string, value: unknown): boolean {
  if (!isSecretKey(key)) return false;
  return !(value === null || value === undefined || value === "" || typeof value === "boolean" || typeof value === "number");
}

const FIELD_LABELS: Record<string, string> = {
  name: "Name",
  description: "Description",
  visibility: "Who can open it",
  kind: "Kind",
  folder_id: "Folder",
  parent_id: "Parent folder",
  parent: "Parent folder",
  artwork_id: "Cover",
  owner_id: "Owner",
  collaborative: "Collaborative",
  rules: "Rules",
  enabled: "On",
  suspended: "Paused",
  options: "Options",
  shares: "Sharing",
  triggers: "Triggers",
  scope: "Scope",
  origin: "Origin",
  current_version: "Published version",
  settings: "Settings",
  conditions: "Conditions",
  action: "Action",
  location_id: "Location",
  priority: "Order",
  schedule: "Schedule",
  module_version: "Module version",
  version: "Version",
  author: "Author",
  license: "License",
  modes: "Modes",
  radius: "Corner radius",
  font: "Font",
  components: "Parts",
  requires: "Needs",
  suggests: "Suggests",
  preview_artwork_id: "Preview image",
  background_artwork_id: "Background image",
  backgrounds: "Backgrounds",
};

const VISIBILITY_WORDS: Record<string, string> = { private: "Only the owner", shared: "Selected people", authenticated: "Everyone signed in" };

/** A field of a revision's state, for people ("folder_id" → "Folder", "max_bitrate" → "Max bitrate"). */
export function revisionFieldLabel(field: string): string {
  if (FIELD_LABELS[field]) return FIELD_LABELS[field];
  const words = field.replace(/_/g, " ").trim();
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : field;
}

function short(text: string, max = 160): string {
  return text.length > max ? `${text.slice(0, max - 1)}…` : text;
}

/** A value of a revision's state in plain words. Ids and nested settings are summarised, never dumped. */
export function formatRevisionValue(field: string, value: unknown): string {
  if (value === null || value === undefined || value === "") return "None";
  if (field === "visibility" && typeof value === "string") return VISIBILITY_WORDS[value] ?? value;
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (typeof value === "number") return value.toLocaleString("en-US");
  if (typeof value === "string") return /(^|_)id$/.test(field) ? "Set" : short(value);
  if (Array.isArray(value)) {
    if (value.length === 0) return "None";
    if (value.every((v) => typeof v === "string" || typeof v === "number")) return short(value.join(", "));
    return plural(value.length, "item");
  }
  if (typeof value === "object") {
    const text = JSON.stringify(value);
    return text.length <= 80 ? text : plural(Object.keys(value as object).length, "setting");
  }
  return String(value);
}

export interface ShownChange {
  field: string;
  label: string;
  /** Only "changed" is shown: a redacted or secret field, or an id. */
  hidden: boolean;
  before: string;
  after: string;
}

/**
 * A field change ready to show. Fields named in `redacted`, secret-sounding keys and secret-looking values only say
 * that they changed; ids (folder, cover…) say "Set" or "None", or "changed" when both are set.
 */
export function showChange(change: FieldChange, redacted: readonly string[] = []): ShownChange {
  const label = revisionFieldLabel(change.field);
  const secret =
    redacted.includes(change.field) || secretUnder(change.field, change.before) || secretUnder(change.field, change.after) || looksSecret(change.before) || looksSecret(change.after);
  if (secret) return { field: change.field, label, hidden: true, before: "", after: "" };
  const opaque = /(^|_)id$/.test(change.field) && change.before !== null && change.before !== undefined && change.after !== null && change.after !== undefined;
  if (opaque) return { field: change.field, label, hidden: true, before: "", after: "" };
  return { field: change.field, label, hidden: false, before: formatRevisionValue(change.field, change.before), after: formatRevisionValue(change.field, change.after) };
}

/** A Flow config change ready to show; secret fields only say that they changed. */
export function showConfigChange(change: FlowConfigChange): ShownChange {
  const label = revisionFieldLabel(change.key);
  if (change.secret || ("before" in change && (secretUnder(change.key, change.before) || secretUnder(change.key, change.after) || looksSecret(change.before) || looksSecret(change.after)))) {
    return { field: change.key, label, hidden: true, before: "", after: "" };
  }
  return { field: change.key, label, hidden: false, before: formatRevisionValue(change.key, change.before), after: formatRevisionValue(change.key, change.after) };
}

/** The `redacted` names a revision's details list (settings groups and module settings). */
export function redactedFields(revision: Pick<Revision, "details"> | null | undefined): string[] {
  const value = revision?.details?.redacted;
  return Array.isArray(value) ? value.filter((v): v is string => typeof v === "string") : [];
}

/** A one-line summary of a revision's `details` ("120 tracks · Only the owner", "Off · version 3"), or null. */
export function detailsText(revision: Pick<Revision, "entity_type" | "details">): string | null {
  const d = revision.details ?? {};
  const parts: string[] = [];
  if (revision.entity_type === "playlist" || revision.entity_type === "smart_playlist") {
    if (typeof d.entries === "number") parts.push(plural(d.entries, "track"));
    if (typeof d.visibility === "string") parts.push(VISIBILITY_WORDS[d.visibility] ?? d.visibility);
  } else if (revision.entity_type === "flow_workflow") {
    if (typeof d.enabled === "boolean") parts.push(d.enabled ? "On" : "Off");
    if (typeof d.version === "number") parts.push(`published version ${d.version}`);
    else if (d.version === null) parts.push("not published");
  } else if (typeof d.scope === "string") {
    parts.push(d.scope === "system" ? "For everyone" : "Personal");
  }
  const redacted = redactedFields(revision);
  if (redacted.length) parts.push(`${plural(redacted.length, "secret-looking value")} not kept`);
  return parts.length ? parts.join(" · ") : null;
}

export const UNAVAILABLE_LABELS: Record<UnavailableReason, string> = {
  missing: "The recording was deleted",
  unavailable: "In the recycle bin, or its files are missing",
  not_matched: "An empty slot (never matched to a recording)",
};

export function unavailableLabel(reason: string): string {
  return UNAVAILABLE_LABELS[reason as UnavailableReason] ?? reason.replace(/_/g, " ");
}

/** "Alpha — Artist", or a fallback when the entry kept no title. */
export function entryTitle(entry: Pick<RevisionEntryRef, "title" | "artist">): string {
  const title = entry.title?.trim() || "Untitled track";
  return entry.artist?.trim() ? `${title} — ${entry.artist.trim()}` : title;
}

/** What a playlist restore did, as short sentences. */
export function restoreSummary(result: RevisionRestoreResult): string[] {
  const out: string[] = [];
  const noun = entityNoun(result.entity_type);
  if (result.mode === "duplicate") out.push(`A new private ${noun} was made from revision ${result.revision.number}.`);
  else out.push(`Revision ${result.revision.number} of this ${noun} was restored.`);
  if (result.mode === "duplicate") {
    if (result.entity_type === "playlist" && typeof result.restored === "number") out.push(`The copy holds ${plural(result.restored, "track")}.`);
  } else if (typeof result.restored === "number" && result.entity_type === "playlist") {
    out.push(result.restored === 0 ? "No tracks needed putting back." : `${plural(result.restored, "track")} ${result.restored === 1 ? "was" : "were"} put back.`);
  }
  if (result.already_present) out.push(`${plural(result.already_present, "track")} ${result.already_present === 1 ? "was" : "were"} already there.`);
  if (result.removed) out.push(`${plural(result.removed, "track")} added since ${result.removed === 1 ? "was" : "were"} removed.`);
  if (result.kept) out.push(`${plural(result.kept, "track")} stayed.`);
  return out;
}

// --- metadata values -------------------------------------------------------------------------------------------

const METADATA_LABELS: Record<string, string> = {
  lyrics: "Lyrics",
  lyrics_offset: "Lyrics timing",
  tags: "Tags",
  version_types: "Version types",
  credits: "Credits",
  relationships: "Recording links",
};

export function historyFieldLabel(field: string): string {
  return METADATA_LABELS[field] ?? metadataFieldLabel(field);
}

const str = (value: unknown): string | null => (typeof value === "string" && value.trim() ? value.trim() : null);

/** A metadata history value in plain words: lyrics, tags, credits and links summarised; the rest as the editor shows them. */
export function formatMetadataValue(field: string, value: unknown, genreName?: (id: string) => string | undefined): string {
  if (value === null || value === undefined || value === "") return "—";
  if (field === "lyrics" && typeof value === "object" && !Array.isArray(value)) {
    const v = value as Record<string, unknown>;
    if (v.status === "instrumental") return "Instrumental";
    const synced = Boolean(v.synced);
    const hasText = Boolean(str(v.plain)) || synced;
    if (!hasText) return "No lyrics";
    const language = str(v.language);
    return `${synced ? "Synced lyrics" : "Plain lyrics"}${language ? ` (${language})` : ""}`;
  }
  if (field === "lyrics_offset" && typeof value === "number") return `${value > 0 ? "+" : ""}${value.toLocaleString("en-US")} ms`;
  if (field === "tags" && typeof value === "object" && !Array.isArray(value)) {
    const names = (value as { names?: unknown }).names;
    if (Array.isArray(names)) return names.length ? short(names.filter((n) => typeof n === "string").join(", ")) : "No tags";
  }
  if (field === "credits" && Array.isArray(value)) {
    if (value.length === 0) return "No credits";
    const shown = value.slice(0, 3).map((c) => {
      const credit = (c ?? {}) as Record<string, unknown>;
      const name = str(credit.name) ?? "someone";
      const role = str(credit.role);
      return role ? `${name} (${role.replace(/_/g, " ")})` : name;
    });
    return value.length > 3 ? `${shown.join(", ")} and ${value.length - 3} more` : shown.join(", ");
  }
  if (field === "relationships" && Array.isArray(value)) return value.length ? plural(value.length, "link") : "No links";
  if (field === "version_types" && Array.isArray(value)) return value.length ? value.map((v) => String(v).replace(/_/g, " ")).join(", ") : "None";
  return short(formatChangeValue(field, value, genreName));
}

/** A history entry that only changed the lock. */
export function isLockOnly(entry: Pick<HistoryEntry, "old_value" | "new_value">): boolean {
  return JSON.stringify(entry.old_value) === JSON.stringify(entry.new_value);
}

/** A later change named by a `restore_conflict`, in plain words: "Title: changed again 3 hours ago (Edit: “…”)". */
export function conflictText(conflict: RestoreConflict, when: string, meId?: string | null): string {
  const who = conflict.actor_id && meId && conflict.actor_id === meId ? "by you" : "by someone";
  const summary = conflict.summary ? ` (${short(conflict.summary, 80)})` : "";
  return `${historyFieldLabel(conflict.field)} was changed again ${who} ${when}${summary}`;
}
