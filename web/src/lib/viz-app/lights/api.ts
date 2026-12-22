/**
 * Sonara Visualizer (Phase 44): the calls of lights (docs/API.md, "Lights"). Query keys under `vizKeys.lights`, which the
 * realtime event `visualizer.settings.updated` `{ what: "lights" }` refreshes.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import { VIZ_API } from "../api";
import { vizKeys } from "../keys";
import type { LightDevice, LightDeviceBody, LightLook, LightLooked, LightPaired, LightSession, LightEnded, LightSettings, LightsAnswer } from "./types";

const LIGHTS = `${VIZ_API}/lights`;
const DEVICES = `${LIGHTS}/devices`;

export const lightsApi = {
  lights: () => api.get<LightsAnswer>(LIGHTS),
  saveSettings: (changes: { [K in keyof LightSettings]?: LightSettings[K] | null }) => api.patch<{ settings: LightSettings }>(`${LIGHTS}/settings`, changes),
  session: () => api.get<{ session: LightSession | null; ended: LightEnded | null }>(`${LIGHTS}/session`),
  /** On, or on with other lights; `device_id` null: whatever plays. */
  start: (body: { device_id?: UUID | null; lights?: UUID[] | null } = {}) => api.put<{ session: LightSession; ended: null }>(`${LIGHTS}/session`, body),
  stop: () => api.delete<{ lights: number; put_back: boolean }>(`${LIGHTS}/session`),

  devices: () => api.get<{ items: LightDevice[] }>(DEVICES),
  device: (id: UUID) => api.get<LightDevice>(`${DEVICES}/${encodeURIComponent(id)}`),
  probe: (body: LightLook) => api.post<LightLooked>(`${DEVICES}/probe`, body),
  pair: (body: { address: string; certificate?: string }) => api.post<LightPaired>(`${DEVICES}/pair`, body),
  create: (body: LightDeviceBody & LightLook & { name: string }) => api.post<LightDevice>(DEVICES, body),
  save: (id: UUID, body: LightDeviceBody) => api.patch<LightDevice>(`${DEVICES}/${encodeURIComponent(id)}`, body),
  remove: (id: UUID) => api.delete<void>(`${DEVICES}/${encodeURIComponent(id)}`),
  check: (id: UUID) => api.post<LightLooked & { light: LightDevice }>(`${DEVICES}/${encodeURIComponent(id)}/check`),
  test: (id: UUID) => api.post<{ ok: boolean; error: { code: string; message: string } | null; light: LightDevice }>(`${DEVICES}/${encodeURIComponent(id)}/test`),
};

export const lightsKeys = {
  mine: [...vizKeys.lights, "mine"] as const,
  devices: [...vizKeys.lights, "devices"] as const,
  device: (id: UUID) => [...vizKeys.lights, "devices", id] as const,
};
