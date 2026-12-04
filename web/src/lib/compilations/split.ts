/**
 * Phase 35: download a recording into a playlist and split it into tracks ("it's a whole album or mix"), and the
 * parts taking the recording's place in playlists. Kept apart from lib/api (which the desktop app copies): the
 * fields here extend the download and compilation shapes there.
 */
import { api } from "@/lib/api/client";
import type { CompilationImport, CompilationProcessBody, Download, ItemList } from "@/lib/api/types";

const enc = encodeURIComponent;

export type DownloadSplitState = "waiting" | "processing" | "review" | "done" | "failed" | "cancelled" | "skipped";

/** `Download.split`: the download is a whole album or mix, split into tracks once it's in the library. */
export interface DownloadSplit {
  state: DownloadSplitState;
  /** The tracks take the recording's place in the download's playlist. */
  replace_in_playlist: boolean;
  same_artist: boolean;
  import_id: string | null;
  message: string | null;
}

export type SplitDownload = Download & { split?: DownloadSplit | null };

export interface SplitRequest {
  replace_in_playlist: boolean;
  same_artist: boolean;
}

export interface DownloadRequest {
  url: string;
  playlist_id?: string | null;
  priority?: number;
  split?: SplitRequest | null;
}

/** A playlist holding the recording, as `GET /compilations/{id}/playlists` lists it. */
export interface SourcePlaylist {
  id: string;
  name: string;
  kind: string;
  owned: boolean;
  /** How many times the recording is in it. */
  entries: number;
  replaceable: boolean;
  /** Why its entries can't be replaced (smart, kept in sync, rights). */
  reason: string | null;
  /** Chosen when the import was made (the download's playlist). */
  suggested: boolean;
}

/** `report.playlists`: what happened in each chosen playlist. */
export interface PlaylistPlacement {
  playlist_id: string;
  name: string | null;
  replaced: boolean;
  added: number;
  reason: string | null;
}

export type SplitProcessBody = CompilationProcessBody & { replace_in_playlists: string[] };

export const splitApi = {
  download: (body: DownloadRequest) => api.post<SplitDownload>("/downloads", body),
  playlists: (importId: string) => api.get<ItemList<SourcePlaylist>>(`/compilations/${enc(importId)}/playlists`),
  process: (importId: string, body: SplitProcessBody) => api.post<CompilationImport>(`/compilations/${enc(importId)}/process`, body),
};

export const sourcePlaylistsKey = (importId: string) => ["compilations", importId, "playlists"] as const;

/** What a download marked to be split left on its import: why it waits for review, the suggested playlists. */
export function reviewOf(imp: Pick<CompilationImport, "options" | "status">): { reason: string | null; suggested: string[]; createPlaylist: boolean | null } {
  const options = imp.options as CompilationImport["options"] & { review?: unknown; replace_in_playlists?: unknown };
  const suggested = Array.isArray(options.replace_in_playlists) ? options.replace_in_playlists.filter((p): p is string => typeof p === "string") : [];
  const reason = imp.status === "draft" && typeof options.review === "string" ? options.review : null;
  return { reason, suggested, createPlaylist: typeof options.create_playlist === "boolean" ? options.create_playlist : null };
}

export function placementsOf(imp: Pick<CompilationImport, "report">): PlaylistPlacement[] {
  const value = (imp.report as Record<string, unknown>).playlists;
  return Array.isArray(value) ? (value as PlaylistPlacement[]) : [];
}

/** One line for the download row. */
export function splitSummary(split: DownloadSplit, downloadState: Download["state"]): string {
  switch (split.state) {
    case "waiting":
      return downloadState === "completed" || downloadState === "skipped" ? "Reading its chapters…" : "Split into tracks once it’s downloaded.";
    case "processing":
      return "Making the tracks…";
    case "review":
      return "Review the tracks to split.";
    case "done":
      return split.message ?? "Split into tracks.";
    case "failed":
    case "cancelled":
    case "skipped":
      return split.message ?? "Not split; it stays one track.";
  }
}

/** Whether the downloads list should keep refreshing: a finished download whose split hasn't been decided yet. */
export function splitPending(items: readonly SplitDownload[]): boolean {
  return items.some((d) => (d.state === "completed" || d.state === "skipped") && (d.split?.state === "waiting" || d.split?.state === "processing"));
}
