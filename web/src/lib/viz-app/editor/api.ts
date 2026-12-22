/**
 * Sonara Visualizer (Phase 44), editor: the calls of the editor beyond the foundation's (`../api.ts`): saving with a still
 * picture, copies, and the person's pictures (docs/API.md, "Visualizer", builder S1). Keys under `vizKeys.presets` and
 * `vizKeys.images`, so changes from another device reach them.
 * Not desktop-synced; no `next/*` imports.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api/client";
import { isApiError } from "@/lib/api/errors";
import type { PresetDocument } from "@/lib/visualizer/scene/types";
import { presetPath, retryViz, VIZ_API } from "../api";
import { vizKeys } from "../keys";
import type { PresetRef, PresetSaved } from "../types";

export interface VizImage {
  id: string;
  /** What a document writes into an image parameter. */
  asset: string;
  kind: "texture" | "preview";
  url: string;
  width: number;
  height: number;
  bytes: number;
  /** Some preset of yours draws with it. */
  used: boolean;
  created_at: string;
}

export interface VizImagePage {
  items: VizImage[];
  /** How many textures this server keeps for you; 0: none. Previews don't count. */
  limit: number;
  textures: number;
  bytes: number;
}

export interface PresetSave {
  version: number;
  document?: PresetDocument;
  visibility?: "private" | "server";
  /** A picture of the kind `preview`; null takes the still away. */
  preview_image_id?: string | null;
}

export const editorApi = {
  save: (ref: PresetRef, body: PresetSave) => api.patch<PresetSaved>(presetPath(ref), body),
  create: (document: PresetDocument) => api.post<PresetSaved>(`${VIZ_API}/presets`, { document }),
  copy: (ref: PresetRef, name?: string) => api.post<PresetSaved>(`${presetPath(ref)}/copy`, name ? { name } : {}),
  images: (kind: "texture" | "preview" = "texture") => api.get<VizImagePage>(`${VIZ_API}/images`, { query: { kind } }),
  upload(file: Blob, kind: "texture" | "preview", name = "picture.png") {
    const form = new FormData();
    form.append("file", file, name);
    form.append("kind", kind);
    return api.post<VizImage>(`${VIZ_API}/images`, undefined, { formData: form });
  },
  removeImage: (id: string) => api.delete<void>(`${VIZ_API}/images/${encodeURIComponent(id)}`),
};

/** The person's textures, newest first. */
export function useVizImages(enabled = true) {
  return useQuery({ queryKey: [...vizKeys.images, "texture"], queryFn: () => editorApi.images("texture"), staleTime: 60_000, retry: retryViz, enabled });
}

export function useUploadImage() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (file: File) => editorApi.upload(file, "texture", file.name || "picture"),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: vizKeys.images }),
  });
}

/** What a 422 said, by the server's paths; empty for anything else. */
export function refusedFields(error: unknown): Record<string, string[]> {
  return isApiError(error) && error.status === 422 ? error.fields : {};
}

/** The reason of a 409 on a preset (`version`, `not_yours`, `limit` …), or null. */
export function conflictReason(error: unknown): string | null {
  if (!isApiError(error) || error.status !== 409) return null;
  const reason = error.details?.reason;
  return typeof reason === "string" ? reason : null;
}
