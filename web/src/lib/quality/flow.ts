/**
 * Sonara Quality (Phase 36) for Sonara Flow's editor: the quality profiles a `quality_profile` picker lists
 * (`GET /quality/profiles`, which answers `{items: [...]}`; the profiles builder's pages have the full client in
 * `lib/quality/profiles.ts`). Without quality.use the server answers 403 and the picker says it couldn't load.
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

/**
 * The profiles Flow's picker offers: the shared ones. "Set quality profile" assigns only those, and a recording's
 * quality profile (the condition "Quality profile") is always one; a personal profile can still be given to "Request
 * a quality upgrade" as an expression (the request is then only listed).
 */
export function flowQualityProfiles<T extends Pick<QualityProfileOption, "scope">>(items: readonly T[]): T[] {
  return items.filter((p) => p.scope === "system");
}

/** The hint a picker shows next to a profile. */
export function qualityProfileHint(profile: Pick<QualityProfileOption, "scope" | "official_key">): string | undefined {
  if (profile.official_key) return "Official";
  return profile.scope === "system" ? "Server profile" : undefined;
}
