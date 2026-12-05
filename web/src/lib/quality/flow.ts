/**
 * Sonara Quality (Phase 36) for Sonara Flow's editor: the quality profiles a `quality_profile` picker lists
 * (`GET /quality/profiles`, which answers `{items: [...]}`; the profiles builder's pages have the full client in
 * `lib/quality/profiles.ts`). Until that list is built the server answers 501 and the picker says it couldn't load.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import { qualityKeys } from "./api";

/** A profile as the list returns it (only what a picker needs). */
export interface QualityProfileOption {
  id: UUID;
  name: string;
  scope: "personal" | "system";
  official_key: string | null;
}

export const qualityProfileOptionsApi = {
  list: () => api.get<{ items: QualityProfileOption[] }>("/quality/profiles"),
};

export const qualityProfileOptionKeys = {
  list: [...qualityKeys.all, "profiles", "options"] as const,
};

/** The hint a picker shows next to a profile. */
export function qualityProfileHint(profile: Pick<QualityProfileOption, "scope" | "official_key">): string | undefined {
  if (profile.official_key) return "Official";
  return profile.scope === "system" ? "Server profile" : undefined;
}
