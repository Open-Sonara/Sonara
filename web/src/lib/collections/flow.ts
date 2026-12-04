/**
 * Sonara Collections (Phase 35) for Sonara Flow's editor: the collection profiles a `collection_profile` picker lists
 * (`GET /collection-profiles`; the monitoring builder's profile pages have the full client). Not desktop-synced.
 */
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";

/** A profile as the list returns it (only what a picker needs). */
export interface CollectionProfileOption {
  id: UUID;
  name: string;
  scope: "personal" | "system";
}

export const collectionProfilesApi = {
  list: () => api.get<{ items: CollectionProfileOption[] }>("/collection-profiles"),
};

export const collectionProfileKeys = {
  list: ["collections", "profiles", "options"] as const,
};
