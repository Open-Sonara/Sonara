/**
 * Sonara Visualizer (Phase 44): the foundation's `/api/v1/visualizer` calls (docs/API.md, "Visualizer"). Each web builder
 * adds the calls of their own pages in their own module, with keys under the roots in `./keys.ts`.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import { isApiError } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import type { PresetDocument } from "./document";
import type {
  MarkChanges,
  PresetChanges,
  PresetPage,
  PresetQuery,
  PresetRef,
  PresetSaved,
  VizCapabilities,
  VizDeviceSettings,
  VizDeviceSettingsAnswer,
  VizPreset,
  VizPresetDetail,
  VizSettingsAnswer,
  VizSettingsChanges,
} from "./types";

export const VIZ_API = "/visualizer";

/** The address of a preset's routes: a reference has a colon in it. */
export const presetPath = (ref: PresetRef) => `${VIZ_API}/presets/${encodeURIComponent(ref)}`;

/** Only what is asked for: a filter that is off isn't one. */
function asked(query: PresetQuery) {
  return { ...query, q: query.q?.trim() || undefined, favorite: query.favorite || undefined, recent: query.recent || undefined, disabled: query.disabled || undefined };
}

export const vizApi = {
  capabilities: () => api.get<VizCapabilities>(`${VIZ_API}/capabilities`),
  /** Your settings, also while the Visualizer is off. */
  settings: () => api.get<VizSettingsAnswer>(`${VIZ_API}/settings`),
  saveSettings: (changes: VizSettingsChanges) => api.patch<VizSettingsAnswer>(`${VIZ_API}/settings`, changes),
  deviceSettings: (deviceId: UUID) => api.get<VizDeviceSettingsAnswer>(`${VIZ_API}/settings/devices/${deviceId}`),
  /** All of them: what is left out goes back to its default. */
  saveDeviceSettings: (deviceId: UUID, settings: Partial<VizDeviceSettings>) => api.put<VizDeviceSettingsAnswer>(`${VIZ_API}/settings/devices/${deviceId}`, settings),
  presets: (query: PresetQuery = {}, signal?: AbortSignal) => api.get<PresetPage>(`${VIZ_API}/presets`, { query: asked(query), signal }),
  preset: (ref: PresetRef) => api.get<VizPresetDetail>(presetPath(ref)),
  createPreset: (document: PresetDocument) => api.post<PresetSaved>(`${VIZ_API}/presets`, { document }),
  updatePreset: (ref: PresetRef, changes: PresetChanges) => api.patch<PresetSaved>(presetPath(ref), changes),
  deletePreset: (ref: PresetRef) => api.delete<void>(presetPath(ref)),
  mark: (ref: PresetRef, changes: MarkChanges) => api.patch<VizPreset>(`${presetPath(ref)}/marks`, changes),
};

/** Whether (and where) the Visualizer is turned off: for the server, by the person, or neither (409 `visualizer_disabled`). */
export function vizOff(error: unknown): "server" | "person" | null {
  if (!isApiError(error) || error.code !== "visualizer_disabled") return null;
  return error.details?.reason === "person" ? "person" : "server";
}

/** Somebody saved the preset in between (409): the version it has now. */
export function newerVersion(error: unknown): number | null {
  if (!isApiError(error) || error.status !== 409 || error.details?.reason !== "version") return null;
  return typeof error.details.current_version === "number" ? error.details.current_version : null;
}

/** Query retries: twice for a network or server failure, never for a refusal (a 4xx), which asking again won't change. */
export function retryViz(failures: number, error: unknown): boolean {
  if (isApiError(error) && error.status >= 400 && error.status < 500) return false;
  return failures < 2;
}
