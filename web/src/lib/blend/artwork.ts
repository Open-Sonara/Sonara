/**
 * Sonara Blend (Phase 42), W2: a Blend's cover (docs/API.md, "Collections, missing music and covers" → Covers; server
 * `api/v1/blends_library.py` and `services/blend/artwork.py`). `auto` is the mosaic each person's browser makes of covers
 * they may see; `generated` (a built-in layout), `template` (one of your designs) and `uploaded` are one picture for
 * everybody. Sonara has no profile pictures: a drawn cover shows initials, never "avatars".
 * Not desktop-synced; no `next/*` imports.
 */
import { api, apiRequest, buildUrl } from "@/lib/api/client";
import type { ISODateTime, UUID } from "@/lib/api/types";
import { blendKeys } from "./keys";
import type { BlendJob } from "./types";

const enc = encodeURIComponent;
const base = (id: UUID) => `/blends/${enc(id)}`;

export type ArtworkMode = "auto" | "generated" | "template" | "uploaded";
export type ArtworkLayout = "mosaic" | "initials" | "artists" | "gradient";

export interface BlendArtwork {
  mode: ArtworkMode;
  layout: ArtworkLayout;
  show_title: boolean;
  design: { name: string; description: string } | null;
  state: "ready" | "drawing" | "failed";
  /** False: the name has letters the font doesn't have, so it isn't written on the cover. */
  title_drawn: boolean;
  layouts: { id: ArtworkLayout; label: string; description: string }[];
  artwork_url: string | null;
  cover_urls: string[];
  can_change: boolean;
}

export interface ArtworkDesign {
  id: UUID;
  name: string;
  description: string;
  template_id: string | null;
  /** The portable design; null when a newer Sonara wrote it and this one can't read it. */
  content: Record<string, unknown> | null;
  created_at: ISODateTime;
}

export interface ArtworkChoice {
  mode?: "auto" | "generated" | "template";
  layout?: ArtworkLayout;
  show_title?: boolean;
  design_id?: UUID;
}

/** The kinds of pictures an upload may be (the server checks them too). */
export const UPLOAD_TYPES = ["image/jpeg", "image/png", "image/webp", "image/gif"] as const;
export const MAX_UPLOAD_BYTES = 20 * 1024 * 1024;

export const artworkApi = {
  get: (id: UUID) => api.get<BlendArtwork>(`${base(id)}/artwork`),
  choose: (id: UUID, choice: ArtworkChoice) => api.put<BlendArtwork>(`${base(id)}/artwork`, choice),
  upload: (id: UUID, file: File) => {
    const form = new FormData();
    form.append("file", file);
    return apiRequest<BlendArtwork>(`${base(id)}/artwork`, { method: "POST", formData: form });
  },
  /** Back to the mosaic; an uploaded picture is deleted. */
  reset: (id: UUID) => api.delete<BlendArtwork>(`${base(id)}/artwork`),
  redraw: (id: UUID) => api.post<BlendJob>(`${base(id)}/artwork/refresh`),
  designs: () => api.get<{ items: ArtworkDesign[] }>("/blends/artwork/designs"),
};

/**
 * The address of a picture of what Sonara would draw with these choices, before they're saved (a PNG; the same picture
 * everybody would get). `layout` for a built-in layout, `design_id` for one of your designs.
 */
export function previewUrl(id: UUID, choice: { layout?: ArtworkLayout; design_id?: UUID; show_title: boolean }): string {
  return buildUrl(`${base(id)}/artwork/preview`, { layout: choice.design_id ? undefined : choice.layout, design_id: choice.design_id, show_title: choice.show_title });
}

export const artworkKeys = {
  one: (id: UUID) => [...blendKeys.detail(id), "artwork"] as const,
  designs: ["blends", "artwork", "designs"] as const,
};

/** Whether a file can be sent as a cover; the reason when it can't. */
export function uploadProblem(file: Pick<File, "type" | "size">): string | null {
  if (!(UPLOAD_TYPES as readonly string[]).includes(file.type)) return "Choose a JPEG, PNG, WebP or GIF picture.";
  if (file.size > MAX_UPLOAD_BYTES) return "Pictures can be at most 20 MB.";
  return null;
}

/** What the cover is now, in words. */
export function coverText(artwork: Pick<BlendArtwork, "mode" | "layout" | "layouts" | "design">): string {
  switch (artwork.mode) {
    case "auto":
      return "A mosaic of album covers from the playlist, made by each person’s browser from covers they may see.";
    case "uploaded":
      return "A picture someone uploaded.";
    case "template":
      return artwork.design ? `Drawn by Sonara from the design “${artwork.design.name}”.` : "Drawn by Sonara from a design.";
    default: {
      const layout = artwork.layouts.find((l) => l.id === artwork.layout);
      return layout ? `Drawn by Sonara: ${layout.label.toLowerCase()}. ${layout.description}` : "Drawn by Sonara.";
    }
  }
}
