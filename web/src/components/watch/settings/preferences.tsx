"use client";

/**
 * Sonara Watch (Phase 37), WX: the person's Watch preferences (`GET/PUT /watch/preferences`): regions and languages,
 * personalization, the default sort and the default monitoring profile. Other preferences (reminders, quiet hours,
 * calendar, Release Radar, relevance weights) are in their own sections.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { ErrorState, ListSkeleton } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { monitoringKeys, profilesApi } from "@/lib/collections/monitoring";
import { watchKeys, watchPreferencesApi } from "@/lib/watch/api";
import { parseCodes } from "@/lib/watch/center";
import type { WatchPreferences } from "@/lib/watch/types";
import type { WatchSettingsPart } from "./types";

type Sort = WatchPreferences["default_sort"];

function PreferencesForm({ prefs }: { prefs: WatchPreferences }) {
  const user = useCurrentUser();
  const queryClient = useQueryClient();
  const canMonitor = hasPermission(user, "collections.use");
  const [regions, setRegions] = useState(prefs.regions.join(", "));
  const [languages, setLanguages] = useState(prefs.languages.join(", "));
  const [personalization, setPersonalization] = useState(prefs.personalization);
  const [sort, setSort] = useState<Sort>(prefs.default_sort);
  const [profile, setProfile] = useState(prefs.default_profile_id ?? "none");
  const profiles = useQuery({ queryKey: monitoringKeys.profiles, queryFn: profilesApi.list, enabled: canMonitor, retry: false });
  const save = useMutation({
    mutationFn: () =>
      watchPreferencesApi.update({
        regions: parseCodes(regions),
        languages: parseCodes(languages),
        personalization,
        default_sort: sort,
        ...(canMonitor ? { default_profile_id: profile === "none" ? null : profile } : {}),
      }),
    onSuccess: (saved) => {
      queryClient.setQueryData(watchKeys.preferences, saved);
      setRegions(saved.regions.join(", "));
      setLanguages(saved.languages.join(", "));
      toast.success("Preferences saved");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t save your preferences.")),
  });
  const fields = isApiError(save.error) ? save.error.fields : {};
  const fieldError = (key: string) => fields[key]?.[0] ?? null;
  const usable = (profiles.data?.items ?? []).filter((p) => !p.needs_review && (p.scope === "system" || p.editable));
  return (
    <form
      className="grid max-w-2xl gap-4"
      data-testid="watch-preferences"
      onSubmit={(e) => {
        e.preventDefault();
        save.mutate();
      }}
    >
      <div className="grid gap-4 sm:grid-cols-2">
        <FormField label="Regions" hint="Two-letter country codes, most important first (for example DE, US). Release dates and availability for these come first." error={fieldError("regions")} optional>
          {(control) => <Input {...control} value={regions} onChange={(e) => setRegions(e.target.value)} placeholder="DE, US" autoComplete="off" />}
        </FormField>
        <FormField label="Languages" hint="Language codes (for example de, en), used to choose titles and searches." error={fieldError("languages")} optional>
          {(control) => <Input {...control} value={languages} onChange={(e) => setLanguages(e.target.value)} placeholder="de, en" autoComplete="off" />}
        </FormField>
        <FormField label="Sort discoveries by" error={fieldError("default_sort")}>
          {(control) => (
            <SelectField
              {...control}
              value={sort}
              onValueChange={setSort}
              options={[
                { value: "chronological", label: "Newest first" },
                { value: "relevance", label: "Relevance to you" },
              ]}
            />
          )}
        </FormField>
        {canMonitor && (
          <FormField label="Default monitoring profile" hint="Used when you monitor an artist or release without choosing a profile." error={fieldError("default_profile_id")}>
            {(control) => (
              <SelectField
                {...control}
                value={profile}
                onValueChange={setProfile}
                options={[{ value: "none", label: "None (your library defaults)" }, ...usable.map((p) => ({ value: p.id, label: p.official ? `${p.name} (official)` : p.name }))]}
                disabled={profiles.isPending}
              />
            )}
          </FormField>
        )}
      </div>
      <SwitchRow
        title="Personalization"
        description="Use your listening (plays, skips, favourites) to rank discoveries and explain why. Off: only what you follow, monitor and choose counts, and no reason mentions your listening."
        control={(props) => <Switch {...props} checked={personalization} onCheckedChange={setPersonalization} />}
      />
      <div>
        <Button type="submit" disabled={save.isPending}>
          {save.isPending ? "Saving…" : "Save preferences"}
        </Button>
      </div>
    </form>
  );
}

function PreferencesPart() {
  const prefs = useQuery({ queryKey: watchKeys.preferences, queryFn: watchPreferencesApi.get });
  if (prefs.isPending) return <ListSkeleton rows={2} />;
  if (prefs.isError) return <ErrorState error={prefs.error} title="Couldn’t load your preferences" onRetry={() => void prefs.refetch()} />;
  return <PreferencesForm prefs={prefs.data} />;
}

export const Preferences: WatchSettingsPart = { available: true, heading: "Your preferences", Component: PreferencesPart };
