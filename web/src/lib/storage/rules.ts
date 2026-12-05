/**
 * Storage routing rules (contract §10): what each content type can route to, the editor's draft and its validation,
 * the request body, and reordering by priority.
 */
import { EMPTY_TREE, normalizeConditions, serializeConditions, validateConditions } from "./conditions";
import type {
  ConditionNode,
  ReplicaRole,
  RoutingRule,
  RoutingRuleIn,
  RuleAction,
  RuleField,
  RuleSchedule,
  StorageContentType,
  StorageLocation,
  StorageTier,
} from "./types";

export interface ContentTypeInfo {
  value: StorageContentType;
  label: string;
  /** False: it can't be routed at all; `reason` says why. */
  routable: boolean;
  reason?: string;
  /** Only locations on this server (fast local disk). */
  localOnly?: boolean;
  /** Temporary files: there's nothing to copy or move later, so only "Place" applies. */
  temporary?: boolean;
  /** Phase 36: never a library location (the server refuses it). */
  notLibrary?: boolean;
  help?: string;
}

export const CONTENT_TYPES: readonly ContentTypeInfo[] = [
  { value: "lossless", label: "Lossless recordings", routable: true, help: "FLAC, ALAC, WAV and other lossless audio. Rules for these are checked before rules for audio files." },
  { value: "audio", label: "Audio files", routable: true, help: "Every recording in the library." },
  { value: "archived", label: "Archived recordings", routable: true, help: "Duplicates moved aside and the original files of split compilations." },
  { value: "video", label: "Music videos", routable: true, help: "Music video files. Rules that copy or move them have no conditions: they apply to every video file." },
  { value: "album_artwork", label: "Album artwork", routable: true, help: "Artwork stored elsewhere is served through the server cache." },
  { value: "artist_artwork", label: "Artist artwork", routable: true, help: "Artwork stored elsewhere is served through the server cache." },
  { value: "backups", label: "Backups", routable: true, help: "Database backups. Keep at least one copy on a different machine." },
  {
    value: "audio_backups",
    label: "Backups of replaced audio",
    routable: true,
    notLibrary: true,
    help: "The files Sonara Quality keeps when a better version replaces them. A general-purpose location, never a library; a backup-only one keeps them out of playback.",
  },
  { value: "acquisition_temp", label: "Temporary acquisitions", routable: true, localOnly: true, temporary: true, help: "Downloads in progress. Only folders on this server: they need fast local disk." },
  { value: "transcode_cache", label: "Transcoding cache", routable: true, localOnly: true, temporary: true, help: "Converted copies kept for streaming. Only folders on this server: they need fast local disk." },
  { value: "lyrics", label: "Lyrics files", routable: false, reason: "Lyrics files follow their audio: they’re always stored next to it." },
  { value: "analysis", label: "Audio analysis data", routable: false, reason: "Stored in the database, not as files." },
  { value: "waveform", label: "Waveform data", routable: false, reason: "Stored in the database, not as files." },
  { value: "module_assets", label: "Module assets", routable: false, reason: "Stored in the database, not as files." },
];

const BY_TYPE = new Map(CONTENT_TYPES.map((c) => [c.value, c]));

export function contentTypeInfo(type: StorageContentType): ContentTypeInfo | undefined {
  return BY_TYPE.get(type);
}

export function contentTypeLabel(type: string): string {
  return BY_TYPE.get(type as StorageContentType)?.label ?? type;
}

/** What copy and move rules work on (the server refuses other types for them). */
const COPYABLE: ReadonlySet<StorageContentType> = new Set(["audio", "lossless", "video"]);

/** Content types a rule with this action can use. */
export function contentTypesFor(action: RuleAction): ContentTypeInfo[] {
  return CONTENT_TYPES.filter((c) => c.routable && (action === "place" || COPYABLE.has(c.value)));
}

/** Routable types this action can't use, with why (shown next to the choices, never as options). */
export function excludedContentTypes(action: RuleAction): { info: ContentTypeInfo; reason: string }[] {
  return CONTENT_TYPES.filter((c) => !contentTypesFor(action).includes(c)).map((info) => ({
    info,
    reason:
      info.reason ??
      (info.temporary
        ? "Temporary files: there’s nothing to copy or move later. Use “Place new content” for these."
        : "Copy and move rules work on audio files, lossless recordings and music videos. Use “Place new content” for these."),
  }));
}

/** Whether a rule's conditions apply: rules that copy or move music videos have none. */
export function takesConditions(draft: Pick<RuleDraft, "action" | "content_type">): boolean {
  return draft.action === "place" || draft.content_type !== "video";
}

export const ACTION_INFO: Record<RuleAction, { label: string; short: string; description: string }> = {
  place: {
    label: "Place new content",
    short: "Place",
    description: "New files of this type are stored on the destination as they arrive: downloads, imports, the Inbox.",
  },
  replicate: {
    label: "Keep a copy",
    short: "Copy",
    description: "Copies matching files to the destination and leaves the originals where they are (replication).",
  },
  migrate: {
    label: "Move existing content",
    short: "Move",
    description: "Moves matching files to the destination on a schedule. This is how tiering works: for example, move music nobody played in a year to cold storage.",
  },
};

export const ROLE_INFO: Record<ReplicaRole, { label: string; description: string }> = {
  secondary: { label: "Secondary copy", description: "Plays when the primary copy can’t be reached." },
  backup: { label: "Backup only", description: "Used only when nothing else works. Never preferred for streaming." },
  replica: { label: "Read replica", description: "A full copy that can be preferred for streaming." },
};

export const SCHEDULE_LABELS: Record<RuleSchedule, string> = {
  on_import: "After each import",
  hourly: "Every hour",
  daily: "Every day",
  weekly: "Every week",
};

/** Schedules per action; null ("only when you run it") is always allowed for replicate and migrate. */
export function schedulesFor(action: RuleAction): RuleSchedule[] {
  if (action === "replicate") return ["on_import", "hourly", "daily", "weekly"];
  if (action === "migrate") return ["hourly", "daily", "weekly"];
  return [];
}

export const TIER_LABELS: Record<StorageTier, string> = { hot: "Hot", warm: "Warm", cold: "Cold", archive: "Archive" };

export type VerifyMode = "checksum" | "size";

export interface RuleDraft {
  name: string;
  enabled: boolean;
  action: RuleAction;
  content_type: StorageContentType;
  conditions: ConditionNode;
  location_id: string | null;
  role: ReplicaRole;
  schedule: RuleSchedule | null;
  delete_source: boolean;
  verify: VerifyMode;
}

export function emptyDraft(action: RuleAction = "place"): RuleDraft {
  return {
    name: "",
    enabled: true,
    action,
    content_type: "audio",
    conditions: EMPTY_TREE,
    location_id: null,
    role: "secondary",
    schedule: action === "place" ? null : "daily",
    delete_source: false,
    verify: "checksum",
  };
}

export function draftFromRule(rule: RoutingRule): RuleDraft {
  return {
    name: rule.name,
    enabled: rule.enabled,
    action: rule.action,
    content_type: rule.content_type,
    conditions: normalizeConditions(rule.conditions),
    location_id: rule.location?.id ?? null,
    role: rule.role ?? "secondary",
    schedule: rule.schedule,
    delete_source: Boolean(rule.options?.delete_source),
    verify: rule.options?.verify === "size" ? "size" : "checksum",
  };
}

/** Changing the action keeps what still applies: the schedule and content type are reset when they don't fit. */
export function changeAction(draft: RuleDraft, action: RuleAction): RuleDraft {
  const types = contentTypesFor(action).map((c) => c.value);
  let schedule: RuleSchedule | null;
  if (action === "place") schedule = null;
  else if (draft.schedule && schedulesFor(action).includes(draft.schedule)) schedule = draft.schedule;
  else if (draft.action !== "place" && draft.schedule === null) schedule = null;
  else schedule = "daily";
  return {
    ...draft,
    action,
    content_type: types.includes(draft.content_type) ? draft.content_type : "audio",
    schedule,
    delete_source: action === "migrate" ? draft.delete_source : false,
  };
}

/** The request body. Options and role only for the actions that use them. */
export function draftToPayload(draft: RuleDraft): RoutingRuleIn {
  const body: RoutingRuleIn = {
    name: draft.name.trim(),
    enabled: draft.enabled,
    action: draft.action,
    content_type: draft.content_type,
    conditions: takesConditions(draft) ? serializeConditions(draft.conditions) : null,
    location_id: draft.location_id ?? "",
    role: draft.action === "replicate" ? draft.role : null,
    schedule: draft.action === "place" ? null : draft.schedule,
  };
  if (draft.action === "migrate") body.options = { delete_source: draft.delete_source, verify: draft.verify };
  else if (draft.action === "replicate") body.options = { verify: draft.verify };
  else body.options = {};
  return body;
}

export interface LocationChoice {
  location: StorageLocation;
  /** Why it can't be chosen for this rule, or null. */
  reason: string | null;
}

/** Whether a location takes this content type (an empty list takes everything; audio covers lossless). */
export function acceptsContent(location: Pick<StorageLocation, "media_types">, type: StorageContentType): boolean {
  const types = location.media_types ?? [];
  if (types.length === 0) return true;
  return types.includes(type) || (type === "lossless" && types.includes("audio"));
}

/** Enabled locations, each with the reason it can't take this rule's content (read-only, remote for local-only types…). */
export function locationChoices(locations: StorageLocation[], type: StorageContentType): LocationChoice[] {
  const info = contentTypeInfo(type);
  return locations
    .filter((l) => l.enabled)
    .map((location) => {
      let reason: string | null = null;
      if (location.mode === "read_only") reason = "Read-only";
      else if (info?.localOnly && location.provider.kind !== "local") reason = "Not on this server";
      else if (info?.notLibrary && location.purpose === "library") reason = "Holds a library";
      else if (!acceptsContent(location, type)) reason = `Doesn’t accept ${contentTypeLabel(type).toLowerCase()}`;
      return { location, reason };
    })
    .sort((a, b) => Number(Boolean(a.reason)) - Number(Boolean(b.reason)) || a.location.priority - b.location.priority || a.location.name.localeCompare(b.location.name));
}

export type RuleErrors = Partial<Record<"name" | "content_type" | "location_id" | "schedule" | "conditions", string>> & {
  /** Condition problems by node path. */
  nodes?: Record<string, string>;
};

/** What stops the draft from being saved; empty when it can be. */
export function validateRule(draft: RuleDraft, ctx: { fields: RuleField[]; locations: StorageLocation[] }): RuleErrors {
  const errors: RuleErrors = {};
  const name = draft.name.trim();
  if (!name) errors.name = "Give the rule a name.";
  else if (name.length > 100) errors.name = "Use 100 characters or fewer.";
  if (!contentTypesFor(draft.action).some((c) => c.value === draft.content_type)) errors.content_type = "Choose a content type this action can use.";
  if (!draft.location_id) errors.location_id = "Choose where it goes.";
  else {
    const choice = locationChoices(ctx.locations, draft.content_type).find((c) => c.location.id === draft.location_id);
    if (!choice) errors.location_id = "That location isn’t enabled. Choose another.";
    else if (choice.reason) errors.location_id = `That location can’t take this content (${choice.reason.toLowerCase()}).`;
  }
  if (draft.schedule && !schedulesFor(draft.action).includes(draft.schedule)) errors.schedule = "Choose a schedule this action can use.";
  const nodes = takesConditions(draft) ? validateConditions(draft.conditions, ctx.fields) : {};
  if (Object.keys(nodes).length) {
    errors.nodes = nodes;
    errors.conditions = nodes[""] ?? "Some conditions aren’t complete.";
  }
  return errors;
}

export function hasErrors(errors: RuleErrors): boolean {
  return Object.keys(errors).length > 0;
}

/** Rules in the order they're checked: priority, then name. */
export function sortRules<T extends Pick<RoutingRule, "priority" | "name">>(rules: T[]): T[] {
  return [...rules].sort((a, b) => a.priority - b.priority || a.name.localeCompare(b.name));
}

/** The priority a new rule gets: after every existing one. */
export function nextPriority(rules: Pick<RoutingRule, "priority">[]): number {
  return rules.length ? Math.max(...rules.map((r) => r.priority)) + 10 : 10;
}

/**
 * Moves the rule at `index` (in sorted order) by `delta` places. Returns the priority changes to send: the new order
 * numbered 10, 20, 30…, only for rules whose priority changes. Nothing when the move goes past either end.
 */
export function reorderRules(rules: Pick<RoutingRule, "id" | "priority" | "name">[], index: number, delta: number): { id: string; priority: number }[] {
  const sorted = sortRules(rules);
  const target = index + delta;
  if (index < 0 || index >= sorted.length || target < 0 || target >= sorted.length || delta === 0) return [];
  const order = [...sorted];
  const [moved] = order.splice(index, 1);
  order.splice(target, 0, moved);
  return order.map((r, i) => ({ id: r.id, priority: (i + 1) * 10, before: r.priority })).filter((r) => r.priority !== r.before).map(({ id, priority }) => ({ id, priority }));
}

/** "Audio files → Archive · Every day". */
export function describeRule(rule: Pick<RoutingRule, "action" | "content_type" | "location" | "schedule">): string {
  const parts = [`${contentTypeLabel(rule.content_type)} → ${rule.location?.name ?? "a location that was removed"}`];
  if (rule.action !== "place") parts.push(rule.schedule ? SCHEDULE_LABELS[rule.schedule] : "Only when you run it");
  return parts.join(" · ");
}
