"use client";

import { useQuery } from "@tanstack/react-query";
import { useId } from "react";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import type { UUID } from "@/lib/api/types";
import { qualityProfileHint, qualityProfileOptionKeys, qualityProfileOptionsApi } from "@/lib/quality/flow";

const NONE = "none";
const OFFICIAL_PREFIX = "official:";

/** Words for the official quality profiles' keys, for a collection profile that names one by key (`profile_key`). */
export const OFFICIAL_PROFILE_NAMES: Record<string, string> = {
  strict_audiophile: "Strict Audiophile",
  flexible_audiophile: "Flexible Audiophile",
  balanced_listener: "Balanced Listener",
  storage_efficient: "Storage Efficient",
  original_preservation: "Original Preservation",
  archival: "Archival",
  hybrid_cloud: "Hybrid Cloud",
  data_saver: "Data Saver",
};

/**
 * The Sonara Quality profile a collection profile judges quality with (`settings.quality.profile_id`, or an official
 * one by key). Lists the quality profiles you can use; while that list can't load (the profiles part isn't on the
 * server yet, or you lack quality.use) it says so and keeps what's chosen.
 */
export function QualityProfileSelect({ profileId, profileKey, onChange }: { profileId: UUID | null | undefined; profileKey: string | null | undefined; onChange: (value: { profile_id?: UUID; profile_key?: string }) => void }) {
  const id = useId();
  const hintId = `${id}-hint`;
  const profiles = useQuery({ queryKey: qualityProfileOptionKeys.list, queryFn: qualityProfileOptionsApi.list, staleTime: 60_000, retry: false });
  const items = profiles.data?.items ?? [];
  const current = profileId ? profileId : profileKey ? `${OFFICIAL_PREFIX}${profileKey}` : NONE;
  const knownIds = new Set(items.map((p) => p.id));
  const keyListed = profileKey && items.some((p) => p.official_key === profileKey);
  const choose = (value: string) => {
    if (value === NONE) onChange({});
    else if (value.startsWith(OFFICIAL_PREFIX)) onChange({ profile_key: value.slice(OFFICIAL_PREFIX.length) });
    else onChange({ profile_id: value });
  };
  const hint = profiles.isError
    ? "Quality profiles couldn’t load, so the choice can’t change here now. Until a quality profile applies, the rules below decide."
    : "Collections judge the quality of the recordings you own with this profile. An owned recording below it stays owned; it’s shown as below the quality wanted.";
  return (
    <div className="grid min-w-0 content-start gap-1.5 sm:col-span-2">
      <Label htmlFor={id} className="text-sm font-medium">
        Quality profile
      </Label>
      <Select value={current} onValueChange={choose} disabled={profiles.isError || profiles.isPending}>
        <SelectTrigger id={id} aria-describedby={hintId} className="w-full min-w-0" data-testid="profile-quality-profile">
          <SelectValue placeholder={profiles.isPending ? "Loading quality profiles…" : undefined} />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value={NONE}>None (use the rules below)</SelectItem>
          {items.map((p) => (
            <SelectItem key={p.id} value={p.official_key && profileKey === p.official_key && !profileId ? `${OFFICIAL_PREFIX}${p.official_key}` : p.id}>
              {p.name}
              {qualityProfileHint(p) ? ` (${qualityProfileHint(p)})` : ""}
            </SelectItem>
          ))}
          {profileId && !knownIds.has(profileId) && <SelectItem value={profileId}>The chosen quality profile</SelectItem>}
          {profileKey && !profileId && !keyListed && <SelectItem value={`${OFFICIAL_PREFIX}${profileKey}`}>{OFFICIAL_PROFILE_NAMES[profileKey] ?? profileKey} (Official)</SelectItem>}
        </SelectContent>
      </Select>
      <p id={hintId} className="text-[0.8rem] text-muted-foreground text-pretty" data-testid="profile-quality-profile-hint">
        {hint}
      </p>
    </div>
  );
}
