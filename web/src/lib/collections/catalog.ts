/**
 * Sonara Collections (Phase 35, identity): discographies, album completeness, editions, the albums list and recording
 * match review (docs/API.md "Requirements, statistics and catalog"). Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import { collectionQuery } from "./api";
import type { CollectionJob } from "./types";

export const DISCOGRAPHY_CATEGORIES = ["studio", "single", "ep", "live", "compilation", "soundtrack", "collaboration", "appearance", "re_recording", "remix", "other"] as const;
export type DiscographyCategory = (typeof DISCOGRAPHY_CATEGORIES)[number];

export const CATEGORY_LABELS: Record<DiscographyCategory, string> = {
  studio: "Studio albums",
  single: "Singles",
  ep: "EPs",
  live: "Live albums",
  compilation: "Compilations",
  soundtrack: "Soundtracks",
  collaboration: "Collaborations",
  appearance: "Featured appearances",
  re_recording: "Re-recordings",
  remix: "Remixes",
  other: "Other releases",
};

/** Counts of a release or album against its edition's tracklist; null where nothing was computed yet. */
export interface CompletenessCounts {
  expected: number | null;
  owned: number | null;
  missing: number | null;
  unverified?: number | null;
  playable?: number | null;
  quality_fail?: number | null;
  /** Owned / expected in %, or null: not applicable (no expectation). */
  completion: number | null;
  provisional: boolean;
  computed?: boolean;
}

export interface EditionSummary {
  label: string | null;
  kinds: string[];
  status: string | null;
  country: string | null;
  catalog_state: CatalogState;
}

export type CatalogState = "complete" | "partial" | "provisional" | "error";

export interface DiscographyRelease extends CompletenessCounts {
  release_group_id: UUID | null;
  edition_id: UUID | null;
  album_id: UUID | null;
  title: string;
  artwork_url: string | null;
  release_date: string | null;
  year: number | null;
  category: DiscographyCategory;
  primary_type: string | null;
  secondary_types: string[];
  edition: EditionSummary | null;
  editions: number;
  owned_editions: number;
  monitored: boolean;
  monitored_release: boolean;
  /** Not in the library: known from the catalog only. */
  external: boolean;
  availability: "available" | "partly_unavailable" | null;
  /** Sonara Quality's word for the album's recordings (Phase 36): a real better candidate exists, one is below its
   * profile's minimum or an unaccepted temporary fallback, or every recording is assessed preferred or acceptable;
   * null while anything is unknown. */
  quality: "meets" | "below_quality" | "upgrade_available" | null;
  upcoming: boolean;
}

export interface Discography {
  artist: { id: UUID; name: string; musicbrainz_id: UUID | null };
  items: DiscographyRelease[];
  next_cursor: string | null;
  refreshed_at: string | null;
  provisional: boolean;
  catalog_known: boolean;
  categories: Partial<Record<DiscographyCategory, number>>;
  total: number;
}

export interface DiscographyParams {
  release_type?: DiscographyCategory;
  ownership?: "owned" | "partial" | "missing";
  completion?: "complete" | "incomplete";
  year?: number;
  monitored?: boolean;
  limit?: number;
  cursor?: string | null;
}

export type Satisfaction = "owned" | "owned_quality_fail" | "unverified" | "missing";

export interface PositionTrack {
  id: UUID;
  title: string;
  artists: string[];
  album_id: UUID | null;
  album: string | null;
  disc_number: number | null;
  track_number: number | null;
  duration_ms: number | null;
  available: boolean;
}

export interface EditionPosition {
  disc_number: number;
  position: number;
  title: string | null;
  length_ms: number | null;
  is_bonus: boolean;
  identity_key: string;
  edition_track_id: UUID | null;
  isrc: string | null;
  musicbrainz_recording_id: string | null;
  satisfaction: Satisfaction;
  track_id: UUID | null;
  track: PositionTrack | null;
  playable: boolean | null;
  match: { id: UUID | null; state: MatchState; confidence: number; method: string; reviewed: boolean } | null;
  candidate_track_id: UUID | null;
  issues: string[];
}

export const ISSUE_KINDS = ["missing_track", "missing_disc", "missing_bonus", "wrong_number", "wrong_disc", "duplicate", "wrong_version", "wrong_release", "unavailable", "unverified", "quality"] as const;
export type IssueKind = (typeof ISSUE_KINDS)[number];

export const ISSUE_LABELS: Record<IssueKind, string> = {
  missing_track: "Missing tracks",
  missing_disc: "Missing discs",
  missing_bonus: "Missing bonus tracks",
  wrong_number: "Track number differs from the tracklist",
  wrong_disc: "Disc number differs from the tracklist",
  duplicate: "Duplicate track entries",
  wrong_version: "Another version where the original belongs",
  wrong_release: "Tracks that aren’t on this edition",
  unavailable: "Owned but can’t play now",
  unverified: "Matches waiting for review",
  quality: "Below the quality you prefer",
};

export interface AlbumIssue {
  kind: IssueKind;
  count: number;
  items: Record<string, unknown>[];
}

export interface EditionInfo {
  id: UUID;
  release_group_id: UUID | null;
  album_id: UUID | null;
  title: string;
  artist_name: string | null;
  edition_label: string | null;
  edition_kinds: string[];
  status: string | null;
  country: string | null;
  release_date: string | null;
  barcode: string | null;
  disc_count: number | null;
  track_count: number | null;
  artwork_url: string | null;
  musicbrainz_release_id: string | null;
  catalog_state: CatalogState;
  refreshed_at: string | null;
  providers: string[];
  stats: CompletenessCounts | null;
}

export interface AlbumCompleteness extends CompletenessCounts {
  album_id: UUID;
  title: string;
  edition: EditionInfo | null;
  catalog_state: CatalogState;
  issues: AlbumIssue[];
  tracks: EditionPosition[];
  extra_tracks: (PositionTrack & { track_number: number | null })[];
  can_fetch: boolean;
  computed_at: string | null;
}

export interface ComparisonRow {
  key: string;
  title: string | null;
  length_ms: number | null;
  in: ({ disc_number: number; position: number; bonus: boolean; state: Satisfaction } | null)[];
  owned: boolean;
  track_id: UUID | null;
  shared: boolean;
  exclusive_to: UUID | null;
  bonus: boolean;
  alternate_mastering: boolean;
  missing: boolean;
}

export interface EditionComparison {
  editions: (EditionInfo & { extra_discs: number; different_order: boolean; exclusive: number })[];
  recordings: ComparisonRow[];
  summary: { shared: number; exclusive: number; bonus: number; alternate_masterings: number; owned: number; missing: number };
}

export interface AlbumEditions {
  album_id: UUID;
  release_group_id: UUID | null;
  edition_id: UUID | null;
  editions: (EditionInfo & { this_album: boolean })[];
  comparison: EditionComparison | null;
  more: number;
}

export type AlbumListState = "complete" | "incomplete" | "unknown" | "all";

export interface AlbumListItem extends CompletenessCounts {
  album_id: UUID;
  title: string;
  artist: { id: UUID; name: string | null };
  artwork_url: string | null;
  year: number | null;
  edition_id: UUID | null;
  edition_label: string | null;
  catalog_state: CatalogState;
  computed_at: string | null;
}

export interface AlbumList {
  items: AlbumListItem[];
  next_cursor: string | null;
  /** Owned albums not evaluated yet. */
  pending: number;
  restricted: boolean;
  totals: { complete: number; incomplete: number; unknown: number } | null;
}

export type MatchState = "verified" | "high_confidence" | "possible" | "conflicting" | "rejected" | "review";
export type ReviewState = "review" | "possible" | "conflicting";

export interface RecordingMatch {
  id: UUID;
  identity_key: string;
  state: MatchState;
  confidence: number | null;
  method: string | null;
  evidence: Record<string, unknown>;
  origin: "auto" | "user" | "module";
  reviewed_at: string | null;
  expected: {
    title: string | null;
    artist: string | null;
    release: string | null;
    edition_id: UUID | null;
    disc_number: number | null;
    position: number | null;
    length_ms: number | null;
    isrc: string | null;
  };
  track: PositionTrack | null;
  updated_at: string;
}

const enc = encodeURIComponent;

export const catalogApi = {
  discography: (artistId: UUID, params: DiscographyParams = {}) => api.get<Discography>(`/artists/${enc(artistId)}/discography${collectionQuery(params)}`),
  albumCompleteness: (albumId: UUID) => api.get<AlbumCompleteness>(`/albums/${enc(albumId)}/completeness`),
  refreshAlbum: (albumId: UUID) => api.post<{ job: CollectionJob }>(`/albums/${enc(albumId)}/completeness/refresh`),
  albumEditions: (albumId: UUID) => api.get<AlbumEditions>(`/albums/${enc(albumId)}/editions`),
  albumList: (params: { state?: AlbumListState; q?: string; sort?: "completion" | "title"; limit?: number; cursor?: string | null } = {}) =>
    api.get<AlbumList>(`/library/album-completeness${collectionQuery(params)}`),
  checkAlbums: () => api.post<{ job: CollectionJob }>("/library/album-completeness/check"),
  matches: (params: { state?: ReviewState; collection_id?: UUID; limit?: number; cursor?: string | null } = {}) =>
    api.get<{ items: RecordingMatch[]; next_cursor: string | null }>(`/recording-matches${collectionQuery(params)}`),
  confirmMatch: (id: UUID) => api.post<{ id: UUID; state: MatchState }>(`/recording-matches/${enc(id)}/confirm`),
  rejectMatch: (id: UUID) => api.post<{ id: UUID; state: MatchState }>(`/recording-matches/${enc(id)}/reject`),
};

export const catalogKeys = {
  all: ["collections", "catalog"] as const,
  discography: (artistId: UUID, params: DiscographyParams) => ["collections", "catalog", "discography", artistId, params] as const,
  album: (albumId: UUID) => ["collections", "catalog", "album", albumId] as const,
  editions: (albumId: UUID) => ["collections", "catalog", "editions", albumId] as const,
  albumList: (params: object) => ["collections", "catalog", "albums", params] as const,
  matches: (params: object) => ["collections", "catalog", "matches", params] as const,
};

/** "86.67 %", "Not applicable" without an expectation, "(provisional)" when the tracklist isn't confirmed. */
export function completenessText(counts: Pick<CompletenessCounts, "completion" | "provisional" | "expected">): string {
  if (counts.completion === null || counts.expected === null) return counts.provisional ? "Unknown until the tracklist is known" : "Not applicable";
  const value = Number.isInteger(counts.completion) ? String(counts.completion) : counts.completion.toFixed(2).replace(/\.?0+$/, "");
  return `${value} %${counts.provisional ? " (provisional)" : ""}`;
}

/** "13 of 15 tracks", or what is known. */
export function ownedText(counts: Pick<CompletenessCounts, "owned" | "expected">): string {
  if (counts.expected === null) return counts.owned ? `${counts.owned} owned` : "Not in your library";
  return `${counts.owned ?? 0} of ${counts.expected} tracks`;
}

export function positionLabel(p: { disc_number: number; position: number }, multiDisc: boolean): string {
  return multiDisc ? `${p.disc_number}-${String(p.position).padStart(2, "0")}` : String(p.position);
}

/** Whether a discography release counts as owned, partly owned or only in the catalog. */
export function ownershipOf(r: Pick<DiscographyRelease, "external" | "owned" | "expected">): "owned" | "partial" | "catalog" {
  if (r.external) return r.owned ? "partial" : "catalog";
  if (r.expected !== null && (r.owned ?? 0) < r.expected) return "partial";
  return "owned";
}

export const MATCH_STATE_LABELS: Record<MatchState, string> = {
  verified: "Verified",
  high_confidence: "High confidence",
  possible: "Possible match",
  conflicting: "Conflicting",
  rejected: "Rejected",
  review: "Needs review",
};
