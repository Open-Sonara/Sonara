/**
 * Sonara Blend (Phase 42), guests (BQ): the calls for the people who run a Blend (`/blends/{id}/guests`, docs/API.md,
 * "Guests"): guest links and who came with them. The guest's own side is `./guest-client.ts`.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { ISODateTime, UUID } from "@/lib/api/types";
import { blendKeys } from "./keys";

/** An open guest link. The link itself is shown only once, when it's made. */
export interface GuestLink {
  id: UUID;
  created_at: ISODateTime;
  /** The last moment to join, and the end of the access of everybody who joined with it. */
  expires_at: ISODateTime;
  max_uses: number | null;
  uses: number;
}

export interface BlendGuest {
  member_id: UUID;
  name: string;
  color: number | null;
  anonymous: boolean;
  /** Null for anonymous guests. */
  joined_at: ISODateTime | null;
  expires_at: ISODateTime;
  /** A day ("2026-12-17"); null before the first visit and for anonymous guests. */
  last_seen_on: string | null;
  /** Whether they entered anything yet; null for anonymous guests. */
  added_music: boolean | null;
}

export interface BlendGuests {
  /** The server lets Blends take guests. */
  available: boolean;
  /** This Blend does. */
  allow_guests: boolean;
  can_create: boolean;
  limits: { max_guests: number; max_days: number; default_hours: number; max_open_links: number };
  links: GuestLink[];
  guests: BlendGuest[];
}

export const guestsApi = {
  list: (id: UUID) => api.get<BlendGuests>(`/blends/${id}/guests`),
  createLink: (id: UUID, body: { expires_in_hours?: number; max_uses?: number }) => api.post<{ link: GuestLink; path: string }>(`/blends/${id}/guests`, body),
  revokeLink: (id: UUID, linkId: UUID) => api.delete<void>(`/blends/${id}/guests/links/${linkId}`),
  remove: (id: UUID, memberId: UUID) => api.delete<void>(`/blends/${id}/guests/${memberId}`),
};

/** Under `blendKeys.invited`, so `blend.invitation.updated` and everything that refreshes the Blend reach it. */
export const guestsKey = (id: string) => [...blendKeys.invited(id), "guests"] as const;
