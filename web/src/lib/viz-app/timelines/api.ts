/**
 * Sonara Visualizer (Phase 44): the calls and shapes of timelines (`/api/v1/visualizer/timelines`, docs/API.md "Visualizer",
 * p44 `api-s2.md` §3) and of the stored analysis the editor draws (`GET /visualizer/analysis`, `contracts-envelope.md`).
 * Not desktop-synced; no `next/*` imports; nothing of the engine but types.
 */
import { api } from "@/lib/api/client";
import { isApiError } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import type { TimelineDocument } from "@/lib/visualizer/scene/types";
import { VIZ_API } from "../api";
import type { Flashing, PresetRef } from "../types";

export type { TimelineDocument };

export interface TimelineSong {
  id: UUID;
  title: string;
  artist: string;
  duration_ms: number | null;
  artwork_url: string | null;
  available: boolean;
}

export interface TimelineRecording {
  title: string;
  artist: string;
  duration_ms: number | null;
  isrc: string | null;
  mbid: string | null;
}

export type TimelineOrigin = "own" | "copy" | "import" | "template" | "module";

export interface VizTimeline {
  id: UUID;
  name: string;
  description: string;
  author: string;
  license: string;
  mine: boolean;
  shared_by: string | null;
  visibility: "private" | "server";
  /** It plays by itself when the song does. */
  enabled: boolean;
  origin: TimelineOrigin;
  package: { id: string; version: string | null } | null;
  /** Null: see `track_state`. */
  track: TimelineSong | null;
  track_state: "linked" | "unavailable" | "none";
  recording: TimelineRecording;
  /** The times may not fit the song as it is now: it doesn't play by itself until somebody says they fit. */
  needs_check: boolean;
  /** How much longer the song is now than what it was made for; null unknown, 0 only probably this recording. */
  off_ms: number | null;
  markers: number;
  tracks: number;
  flashing: Flashing;
  version: number;
  created_at: string;
  updated_at: string;
}

export interface VizTimelineDetail extends VizTimeline {
  document: TimelineDocument;
  /** Names of the presets it names; null: gone, or not for you. */
  presets: { ref: PresetRef; name: string | null }[];
}

export interface TimelineNote {
  path: string;
  code: "dropped" | "missing_preset" | "private_preset" | "detached" | "preset_by_name" | string;
  message: string;
}

export interface TimelineSaved {
  timeline: VizTimelineDetail;
  notes: TimelineNote[];
}

export interface TimelinePage {
  items: VizTimeline[];
  next_cursor: string | null;
}

export interface TimelineQuery {
  q?: string;
  origin?: "mine" | "shared";
  track_id?: UUID;
  limit?: number;
  cursor?: string;
}

export interface TimelineRef {
  id: UUID;
  name: string;
  mine: boolean;
  shared_by: string | null;
  enabled: boolean;
  needs_check: boolean;
  version: number;
  updated_at: string;
}

export interface TrackTimelines {
  track_id: UUID;
  /** Your own that plays by itself; null: nothing does. */
  plays: UUID | null;
  timelines: TimelineRef[];
}

export interface TimelineCandidate {
  track: TimelineSong;
  basis: "file" | "isrc" | "musicbrainz" | "title";
  score: number;
  problem: "version" | "edit" | "mastering" | "length" | "title" | "unknown" | null;
}

export interface TimelineMatch {
  state: "linked" | "check" | "none";
  basis: "file" | "isrc" | "musicbrainz" | "title" | null;
  candidates: TimelineCandidate[];
}

export interface TimelineImported extends TimelineSaved {
  match: TimelineMatch;
}

export interface TimelineCreate {
  track_id: UUID;
  document?: TimelineDocument;
  name?: string;
  enabled?: boolean;
  visibility?: "private" | "server";
}

export interface TimelineChanges {
  /** The version the change was made from. */
  version: number;
  document?: TimelineDocument;
  name?: string;
  enabled?: boolean;
  visibility?: "private" | "server";
  track_id?: UUID;
  /** "I looked, the times fit the song as it is now." */
  timing_checked?: boolean;
}

/** A marker the server proposes from the stored analysis: always an estimate. */
export interface TimelineProposal {
  marker: TimelineDocument["markers"][number];
  confidence: number;
  energy: number;
}

export interface ProposalsAnswer {
  basis: "estimated";
  covers_ms: number;
  duration_ms: number;
  items: TimelineProposal[];
}

/** 202 of the analysis and of proposals: it is being made, or can't be now. */
export interface AnalysisPending {
  state: "preparing" | "waiting";
  reason: string | null;
  retry_after_ms: number;
}

/** `GET /visualizer/analysis`, only the parts the editor draws and snaps to (the engine reads the rest). */
export interface StoredAnalysisAnswer {
  format: "sonara.visualizer.analysis";
  version: number;
  track_id: UUID;
  fps: number;
  frames: number;
  duration_ms: number;
  covers_ms: number;
  /** base64, one byte a frame, the square root of the level. */
  levels: string;
  peaks?: string;
  bpm: number | null;
  bpm_confidence: number;
  beats: number[];
  sections: { start: number; end: number; kind: string; energy: number; confidence: number }[];
  [key: string]: unknown;
}

const TIMELINES = `${VIZ_API}/timelines`;

/** Only what is asked for. */
function asked(query: TimelineQuery) {
  return { ...query, q: query.q?.trim() || undefined };
}

export const timelinesApi = {
  list: (query: TimelineQuery = {}, signal?: AbortSignal) => api.get<TimelinePage>(TIMELINES, { query: { ...asked(query) }, signal }),
  get: (id: UUID, signal?: AbortSignal) => api.get<VizTimelineDetail>(`${TIMELINES}/${id}`, { signal }),
  /** At most 50 songs, in the order asked; songs you can't see are left out. */
  forTracks: (ids: readonly UUID[], signal?: AbortSignal) => api.get<{ items: TrackTimelines[] }>(`${TIMELINES}/for-track`, { query: { ids: [...ids].slice(0, 50) }, signal }),
  create: (body: TimelineCreate) => api.post<TimelineSaved>(TIMELINES, body),
  update: (id: UUID, changes: TimelineChanges) => api.patch<TimelineSaved>(`${TIMELINES}/${id}`, changes),
  copy: (id: UUID, name?: string) => api.post<TimelineSaved>(`${TIMELINES}/${id}/copy`, name ? { name } : undefined),
  delete: (id: UUID) => api.delete<void>(`${TIMELINES}/${id}`),
  /** The file as Sonara writes it: the document, the recording it's for and the names of its presets. */
  export: (id: UUID) => api.get<Record<string, unknown>>(`${TIMELINES}/${id}/export`),
  import: (document: unknown, options: { track_id?: UUID; name?: string } = {}) => api.post<TimelineImported>(`${TIMELINES}/import`, { document, ...options }),
  /** 200 the proposals, or 202 while the song is being analysed (nothing is saved). */
  proposals: (trackId: UUID) => api.post<ProposalsAnswer | AnalysisPending>(`${TIMELINES}/proposals`, { track_id: trackId }),
  analysis: (trackId: UUID, signal?: AbortSignal) => api.get<StoredAnalysisAnswer | AnalysisPending>(`${VIZ_API}/analysis`, { query: { track_id: trackId }, signal }),
};

export function isPending(answer: unknown): answer is AnalysisPending {
  return typeof answer === "object" && answer !== null && "state" in answer && "retry_after_ms" in answer && !("items" in answer) && !("format" in answer);
}

/** Somebody saved in between: the version there is now. */
export function savedMeanwhile(error: unknown): number | null {
  if (!isApiError(error) || error.status !== 409 || error.details?.reason !== "version") return null;
  return typeof error.details.current_version === "number" ? error.details.current_version : 0;
}

/** Why the stored analysis isn't there for good (409 or 503): a sentence for people, or null when it may still come. */
export function analysisRefusal(error: unknown): string | null {
  if (!isApiError(error)) return null;
  const reason = typeof error.details?.reason === "string" ? error.details.reason : "";
  if (error.status === 503) return "The server can’t read songs at the moment, so there are no proposals and no beats to snap to.";
  if (error.status === 409 && reason === "stored_analysis_off") return "This server doesn’t prepare songs for the visualizer, so there are no proposals and no beats to snap to.";
  if (error.status === 409 && (reason === "no_audio" || reason === "missing" || reason === "undecodable")) return "The server can’t read this song’s file, so there are no proposals and no beats to snap to.";
  if (error.status === 404) return "This song isn’t there any more.";
  return null;
}

/** `<name>.sonara-timeline.json`, without characters file systems refuse. */
export function timelineFileName(name: string): string {
  const safe = name
    .replace(/[\u0000-\u001f\u007f<>:"/\\|?*]+/g, " ")
    .replace(/\s+/g, " ")
    .trim()
    .replace(/^\.+|\.+$/g, "")
    .slice(0, 100)
    .trim();
  return `${safe || "timeline"}.sonara-timeline.json`;
}
