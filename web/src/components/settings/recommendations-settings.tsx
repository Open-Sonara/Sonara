"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Eye, Mic2, Music } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { recommendationsApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { DiscoveryDiversity, DiscoveryPreferences, HiddenItem } from "@/lib/api/types";
import { PageIntro, SettingsSection } from "./settings-section";
import { useSavePreferences } from "./use-preferences";

const DIVERSITY: { value: DiscoveryDiversity; label: string }[] = [
  { value: "low", label: "Low: up to 4 tracks per artist" },
  { value: "balanced", label: "Balanced: up to 2 per artist" },
  { value: "high", label: "High: 1 per artist" },
];

const ON_REPEAT: { value: string; label: string }[] = [
  { value: "7", label: "Last 7 days" },
  { value: "30", label: "Last 30 days" },
  { value: "90", label: "Last 90 days" },
];

/** Reads `preferences.discovery` safely. */
export function discoveryPreferences(prefs: Record<string, unknown> | undefined): Required<DiscoveryPreferences> {
  const raw = (prefs?.discovery ?? {}) as DiscoveryPreferences;
  const diversity = raw.diversity === "low" || raw.diversity === "high" ? raw.diversity : "balanced";
  const days = typeof raw.on_repeat_days === "number" && raw.on_repeat_days >= 1 && raw.on_repeat_days <= 365 ? raw.on_repeat_days : 30;
  return { diversity, on_repeat_days: days };
}

function DiscoveryCard() {
  const queryClient = useQueryClient();
  const { preferences, save, mutation } = useSavePreferences();
  const current = discoveryPreferences(preferences?.preferences);
  const update = async (patch: DiscoveryPreferences) => {
    if (!preferences) return;
    // Keep every other preference key; only "discovery" changes.
    const ok = await save({ preferences: { ...preferences.preferences, discovery: { ...current, ...patch } } }, { successMessage: "Saved. Mixes use it from their next rebuild." });
    if (ok) void queryClient.invalidateQueries({ queryKey: ["recommendations"] });
  };
  const onRepeatOptions = ON_REPEAT.some((o) => Number(o.value) === current.on_repeat_days)
    ? ON_REPEAT
    : [...ON_REPEAT, { value: String(current.on_repeat_days), label: `Last ${current.on_repeat_days} days` }];
  return (
    <SettingsSection title="Discovery" description="How your daily mixes are put together. They’re rebuilt once a day; use Refresh on Home to rebuild now.">
      <div className="grid min-w-0 gap-4 sm:grid-cols-2">
        <FormField label="Variety" hint="How many tracks by the same artist a mix can have.">
          {(control) => (
            <SelectField {...control} value={current.diversity} onValueChange={(diversity) => void update({ diversity })} options={DIVERSITY} disabled={!preferences || mutation.isPending} />
          )}
        </FormField>
        <FormField label="On Repeat covers" hint="The period for your most-played mix.">
          {(control) => (
            <SelectField
              {...control}
              value={String(current.on_repeat_days)}
              onValueChange={(v) => void update({ on_repeat_days: Number(v) })}
              options={onRepeatOptions}
              disabled={!preferences || mutation.isPending}
            />
          )}
        </FormField>
      </div>
    </SettingsSection>
  );
}

function HiddenCard() {
  const queryClient = useQueryClient();
  const hidden = useQuery({ queryKey: queryKeys.hidden, queryFn: recommendationsApi.hidden });
  const unhide = useMutation({
    mutationFn: (item: HiddenItem) => recommendationsApi.unhide(item.entity_type, item.entity_id),
    onSuccess: (_d, item) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.hidden });
      void queryClient.invalidateQueries({ queryKey: ["recommendations"] });
      toast.success(`${item.name} can be recommended again`);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t unhide that.")),
  });
  return (
    <SettingsSection title="Hidden from recommendations" description="Tracks and artists you asked not to see in mixes and radio. They stay in your library.">
      {hidden.isPending ? (
        <ListSkeleton rows={2} />
      ) : hidden.isError ? (
        <ErrorState error={hidden.error} title="Couldn’t load hidden items" onRetry={() => void hidden.refetch()} />
      ) : hidden.data.items.length === 0 ? (
        <EmptyState title="Nothing hidden" description="Use “Don’t recommend” in a track’s menu to keep it (or its artist) out of mixes and radio." />
      ) : (
        <ul className="divide-y rounded-xl border" aria-label="Hidden items">
          {hidden.data.items.map((item) => (
            <li key={`${item.entity_type}-${item.entity_id}`} className="flex min-w-0 items-center gap-3 px-3 py-2" data-testid="hidden-item">
              {item.entity_type === "artist" ? <Mic2 className="size-4 shrink-0 text-muted-foreground" aria-hidden /> : <Music className="size-4 shrink-0 text-muted-foreground" aria-hidden />}
              <span className="min-w-0 flex-1 truncate text-sm">
                {item.name} <span className="text-xs text-muted-foreground">· {item.entity_type}</span>
              </span>
              <Button size="sm" variant="outline" onClick={() => unhide.mutate(item)} disabled={unhide.isPending} aria-label={`Unhide ${item.name}`}>
                <Eye aria-hidden /> Unhide
              </Button>
            </li>
          ))}
        </ul>
      )}
    </SettingsSection>
  );
}

export function RecommendationsSettings() {
  return (
    <div className="grid min-w-0 gap-6">
      <PageIntro title="Recommendations" description="Your mixes and radio are built from your own plays, likes and ratings, and only from music in this library." />
      <DiscoveryCard />
      <HiddenCard />
    </div>
  );
}
