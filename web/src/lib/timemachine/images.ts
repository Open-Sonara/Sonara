/**
 * Sonara Time Machine (Phase 41), W3: images for memories and life chapters (`/timemachine/images`). They are the
 * person's own and never library artwork: the server keeps them as WebP (at most 2048 px, metadata removed) under its
 * data folder and serves each only to its owner (`GET /timemachine/images/{id}`, a same-origin URL the session cookie
 * opens). An image that is never attached goes after a day. Demo guests can't upload (`uploads`).
 * Not desktop-synced; no `next/*` imports.
 */
import { API_BASE, apiRequest } from "@/lib/api/client";
import type { ISODateTime, UUID } from "@/lib/api/types";

export interface TimeMachineImage {
  id: UUID;
  mime: string;
  width: number;
  height: number;
  bytes: number;
  created_at: ISODateTime;
  /** `/api/v1/timemachine/images/{id}` (owner only). */
  url: string;
}

export const IMAGE_MAX_BYTES = 20 * 1024 * 1024;
export const IMAGE_TYPES = ["image/jpeg", "image/png", "image/webp", "image/gif"] as const;
export const IMAGE_ACCEPT = IMAGE_TYPES.join(",");

/** Why a chosen file can't be uploaded, or null (the server checks it again, and re-encodes it). */
export function imageFileError(file: Pick<File, "type" | "size">): string | null {
  if (!(IMAGE_TYPES as readonly string[]).includes(file.type)) return "Choose a JPEG, PNG, WebP or GIF image.";
  if (file.size > IMAGE_MAX_BYTES) return "Choose an image of at most 20 MB.";
  return null;
}

/** The image's address in the app (the API's own `url`, else built from the id). */
export function imageSrc(image: Pick<TimeMachineImage, "id"> & Partial<Pick<TimeMachineImage, "url">>): string {
  return image.url || `${API_BASE}/timemachine/images/${image.id}`;
}

export const imagesApi = {
  upload: (file: File) => {
    const form = new FormData();
    form.append("file", file);
    return apiRequest<TimeMachineImage>("/timemachine/images", { method: "POST", formData: form });
  },
  remove: (id: UUID) => apiRequest<void>(`/timemachine/images/${id}`, { method: "DELETE" }),
};
