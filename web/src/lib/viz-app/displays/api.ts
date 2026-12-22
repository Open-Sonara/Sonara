/**
 * Sonara Visualizer (Phase 44): the calls of "Displays and overlays" (docs/API.md, "Players and what follows them",
 * "Overlays"). Query keys are under `vizKeys.sessions` and `vizKeys.overlays`, so the realtime events about connections and
 * overlays refresh them.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import { VIZ_API } from "../api";
import { vizKeys } from "../keys";
import type { DisplayChange, Overlay, OverlayList, OverlayOptions, SessionsAnswer } from "./types";

export const displaysApi = {
  sessions: (signal?: AbortSignal) => api.get<SessionsAnswer>(`${VIZ_API}/sessions`, { signal }),
  /** A display only (overlays and programs can't be told things). */
  change: (id: UUID, change: DisplayChange) => api.patch<void>(`${VIZ_API}/sessions/${encodeURIComponent(id)}`, change),
  /** Ends one display, overlay or program at once. */
  cut: (id: UUID) => api.delete<void>(`${VIZ_API}/sessions/${encodeURIComponent(id)}`),
  /** Ends every one of them. */
  cutAll: () => api.delete<{ ended: number }>(`${VIZ_API}/sessions`),
  overlays: () => api.get<OverlayList>(`${VIZ_API}/overlays`),
  overlay: (id: UUID) => api.get<Overlay>(`${VIZ_API}/overlays/${encodeURIComponent(id)}`),
  createOverlay: (body: { name?: string; options?: Partial<OverlayOptions> }) => api.post<Overlay>(`${VIZ_API}/overlays`, body),
  /** `options` replaces all of them. */
  saveOverlay: (id: UUID, body: { name?: string; options?: OverlayOptions }) => api.patch<Overlay>(`${VIZ_API}/overlays/${encodeURIComponent(id)}`, body),
  /** A new address; the old one stops at once. */
  rotateOverlay: (id: UUID) => api.post<Overlay>(`${VIZ_API}/overlays/${encodeURIComponent(id)}/rotate`),
  deleteOverlay: (id: UUID) => api.delete<void>(`${VIZ_API}/overlays/${encodeURIComponent(id)}`),
};

export const displaysKeys = {
  sessions: [...vizKeys.sessions, "now"] as const,
  overlays: [...vizKeys.overlays, "list"] as const,
  overlay: (id: UUID) => [...vizKeys.overlays, "one", id] as const,
};

/** The overlay's whole address: the server's public one when it has one, else this page's origin. */
export function overlayAddress(overlay: Pick<Overlay, "path" | "url">, origin: string): string | null {
  if (overlay.url) return overlay.url;
  return overlay.path ? `${origin.replace(/\/+$/, "")}${overlay.path}` : null;
}
