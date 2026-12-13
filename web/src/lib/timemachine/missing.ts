/**
 * Sonara Time Machine (Phase 41), W2: missing recordings (docs/API.md "Time Machine → Missing recordings"): recordings
 * you played that can't be played now, most played first, each with its reason and the actions the server lists for
 * you (only those your permissions allow, each mapped to an existing route). Nothing is acquired here: wishlist,
 * search, Migration matching, the recycle bin and collections keep their own flows. Ignoring one leaves it out of this
 * list only (an exclusion; its plays still count everywhere).
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { ApiTrack } from "@/lib/api/types";
import type { StoredPage } from "./lists";
import { timeMachineKeys } from "./realtime";
import type { TimeMachineItem } from "./types";

const BASE = "/timemachine/missing-recordings";
const enc = encodeURIComponent;

export const MISSING_REASONS = ["deleted", "file_missing", "storage_unavailable", "version_missing", "unmatched_reference", "not_imported"] as const;
export type MissingReason = (typeof MISSING_REASONS)[number];

/** Short filter names (each row shows the server's `reason_label`). */
export const MISSING_REASON_FILTERS: Record<MissingReason, string> = {
  deleted: "Deleted",
  file_missing: "File missing",
  storage_unavailable: "Storage unavailable",
  version_missing: "Another version is here",
  unmatched_reference: "Not matched",
  not_imported: "Not in your library",
};

export type MissingActionName =
  | "search"
  | "storage"
  | "resolve_identity"
  | "recycle_bin"
  | "approve_alternative"
  | "wishlist"
  | "find_source"
  | "acquire"
  | "collection_requirement"
  | "ignore";

export interface MissingAction {
  action: MissingActionName | (string & {});
  method: "GET" | "POST";
  /** Under `/api/v1`. */
  path: string;
  query?: Record<string, string>;
  body?: Record<string, unknown>;
  needs?: string[];
  alternatives?: string[];
  wishlist_id?: string;
}

export interface MissingInfo {
  reason: MissingReason | (string & {});
  reason_label: string;
  plays: number;
  listened_ms: number;
  first_played_on: string | null;
  last_played_on: string | null;
  /** Track ids of related versions in your library that can play (`version_missing`). */
  alternatives: string[];
}

export type MissingItem = TimeMachineItem & { missing: MissingInfo; actions: MissingAction[] };

export interface MissingPage extends StoredPage<MissingItem> {
  /** How many missing recordings each reason has (the whole list, before paging). */
  reasons: Partial<Record<MissingReason, number>>;
}

export interface MissingQuery {
  period?: string | null;
  reason?: MissingReason | null;
  limit?: number;
  offset?: number;
}

export interface WishlistAdded {
  recording_key: string;
  wishlist: { id: string; title: string; artists: string[]; album: string | null; status: string; origin: string };
}

export interface SubstitutionCandidate {
  relation: "original" | "version" | "derived_from" | "derivative" | (string & {});
  track: ApiTrack;
}

export interface SubstitutionApproved {
  id: string;
  recording_key: string;
  track_id: string;
  approved_at: string;
  /** It plays now (your substitution mode is `related_approved` and the recording can't play). */
  in_effect: boolean;
}

/** One requirement item for `POST /collections/{id}/requirements`. */
export type RequirementItem = { external_recording_id: string; title?: string; artist?: string } | { track_id: string };

export const missingApi = {
  list: ({ period, reason, limit, offset }: MissingQuery = {}) =>
    api.get<MissingPage>(BASE, { query: { period: period || undefined, reason: reason || undefined, limit, offset } }),
  ignore: (key: string) => api.post<{ recording_key: string; ignored: true; exclusion_id: string }>(`${BASE}/${enc(key)}/ignore`),
  wishlist: (key: string) => api.post<WishlistAdded>(`${BASE}/${enc(key)}/wishlist`),
  /** Undo ignoring (`DELETE /timemachine/exclusions/{id}`). */
  removeExclusion: (id: string) => api.delete<void>(`/timemachine/exclusions/${enc(id)}`),
  candidates: (key: string) => api.get<{ items: SubstitutionCandidate[] }>("/timemachine/substitutions/candidates", { query: { recording_key: key } }),
  approve: (key: string, trackId: string) => api.post<SubstitutionApproved>("/timemachine/substitutions", { recording_key: key, track_id: trackId }),
  addRequirement: (collectionId: string, item: RequirementItem) =>
    api.post<{ added: number; requirement_ids: string[] }>(`/collections/${enc(collectionId)}/requirements`, { items: [item] }),
};

export const missingKeys = {
  all: [...timeMachineKeys.all, "missing"] as const,
  list: (q: Omit<MissingQuery, "offset">) => [...timeMachineKeys.all, "missing", q] as const,
  candidates: (key: string) => [...timeMachineKeys.all, "missing", "candidates", key] as const,
};

/** The words for each action the server can list. */
export const MISSING_ACTION_LABELS: Record<MissingActionName, string> = {
  search: "Search the library",
  storage: "See where its files are",
  resolve_identity: "Match it in Migration",
  recycle_bin: "Restore from the recycle bin",
  approve_alternative: "Play another version instead…",
  wishlist: "Add to wishlist",
  find_source: "Find a source",
  acquire: "Request it from your wishlist",
  collection_requirement: "Add to a collection…",
  ignore: "Ignore",
};

/** Relation words for a candidate version. */
export const RELATION_LABELS: Record<string, string> = {
  original: "The original",
  version: "Another version",
  derived_from: "What it was made from",
  derivative: "Made from it",
};

/**
 * Where an action that opens a page goes in the app (the route the server named, as the page that shows it), or null
 * for actions taken here. Search opens the search page with the server's words, storage the track's page (where its
 * files are), identity matching Migration's open unmatched-recording reviews, the recycle bin and an acquisition
 * request their own pages (they have their own confirmations).
 */
export function actionHref(action: MissingAction, item: Pick<TimeMachineItem, "key" | "track">): string | null {
  switch (action.action) {
    case "search": {
      const q = action.query?.q;
      return q ? `/search?q=${enc(q)}` : "/search";
    }
    case "storage": {
      const match = /^\/tracks\/([^/]+)\/quality\/storage$/.exec(action.path);
      const id = match?.[1] ?? item.track?.id;
      return id ? `/tracks/${id}` : null;
    }
    case "resolve_identity":
      return "/migration/reviews?kind=unmatched_recording";
    case "recycle_bin":
      return "/vault/recycle-bin";
    case "acquire":
      return "/wishlist";
    default:
      return null;
  }
}

/**
 * The collection requirement to add for a missing recording, as the server's `collection_requirement` action names it
 * (its library track while the track still exists, else its reference recording), or null when the server doesn't
 * offer one. Collections need a recording or a track; a title and an artist alone aren't accepted.
 */
export function requirementItem(item: Pick<MissingItem, "actions">): RequirementItem | null {
  const action = item.actions.find((a) => a.action === "collection_requirement");
  const items = action?.body?.items;
  const first: unknown = Array.isArray(items) ? items[0] : null;
  if (!first || typeof first !== "object") return null;
  const r = first as Record<string, unknown>;
  if (typeof r.track_id === "string") return { track_id: r.track_id };
  if (typeof r.external_recording_id !== "string") return null;
  const out: RequirementItem = { external_recording_id: r.external_recording_id };
  if (typeof r.title === "string" && r.title) out.title = r.title;
  if (typeof r.artist === "string" && r.artist) out.artist = r.artist;
  return out;
}

/** The actions to offer for a row, in the order the server lists them, without the ones this page can't take. */
export function offeredActions(item: MissingItem): MissingAction[] {
  return item.actions.filter((a) => {
    if (!(a.action in MISSING_ACTION_LABELS)) return false;
    if (a.action === "collection_requirement") return requirementItem(item) !== null;
    if (a.action === "approve_alternative") return Boolean(a.alternatives?.length || a.body?.track_id);
    return true;
  });
}

/** The reason filters with how many recordings each has. */
export function reasonOptions(reasons: MissingPage["reasons"] | undefined): { value: MissingReason; label: string; count: number }[] {
  return MISSING_REASONS.map((value) => ({ value, label: MISSING_REASON_FILTERS[value], count: reasons?.[value] ?? 0 }));
}
