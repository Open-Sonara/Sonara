"use client";

/**
 * Phase 38 (Sonara Migration, MH): what listening history imported from other services counts for — Statistics,
 * Rewind, recommendations, Time Machine (Phase 41) — and which sources are left out of all of them
 * (`GET`/`PUT /me/history/imported`). Shown only to people who have imported history.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { SwitchRow } from "@/components/ui/form-field";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import { importedHistoryApi, importedHistoryKeys, type ImportedHistoryOverview, type ImportedHistoryPreferences, type ImportedHistorySource } from "@/lib/migration/history";
import { SettingsSection } from "./settings-section";

const USES: { key: "statistics" | "rewind" | "recommendations" | "timemachine"; title: string; description: string }[] = [
  { key: "statistics", title: "Count in Statistics and Insights", description: "Your listening statistics and the numbers built on them." },
  { key: "rewind", title: "Count in Rewind", description: "Rewinds you’ve already saved change only when you update them." },
  { key: "recommendations", title: "Count for recommendations", description: "Discovery, radio, Watch and the listening facts Sonara Flow uses." },
  { key: "timemachine", title: "Show in Time Machine", description: "Your past periods, memories and historical soundtracks, with each source’s span." },
];

function plural(n: number, one: string, many = `${one}s`): string {
  return `${n.toLocaleString("en-US")} ${n === 1 ? one : many}`;
}

function sourceLine(source: ImportedHistorySource): string {
  const parts: string[] = [];
  if (source.events > 0) parts.push(plural(source.events, "play"));
  if (source.play_counts > 0) parts.push(`play counts for ${plural(source.play_counts, "track")}`);
  return parts.join(" · ") || "Nothing imported";
}

/** Whether there's imported history the preference applies to. */
export function hasImportedHistory(data: ImportedHistoryOverview | undefined): boolean {
  return Boolean(data && (data.sources.some((s) => s.events > 0 || s.play_counts > 0) || data.events_without_source > 0));
}

export function ImportedHistorySection() {
  const queryClient = useQueryClient();
  const query = useQuery({ queryKey: importedHistoryKeys.overview, queryFn: importedHistoryApi.get });
  const save = useMutation({
    mutationFn: (changes: Partial<ImportedHistoryPreferences>) => importedHistoryApi.save(changes),
    onSuccess: (data) => {
      queryClient.setQueryData(importedHistoryKeys.overview, data);
      void queryClient.invalidateQueries({ queryKey: queryKeys.statsAll });
      void queryClient.invalidateQueries({ queryKey: queryKeys.rewindAll });
      void queryClient.invalidateQueries({ queryKey: ["timemachine"] });
      toast.success("Saved");
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t save that.")),
  });

  if (query.isPending) return <Skeleton className="h-40 rounded-2xl" />;
  if (query.isError) return <ErrorState error={query.error} title="Couldn’t load your imported history" onRetry={() => void query.refetch()} />;
  const data = query.data;
  if (!hasImportedHistory(data)) return null;
  const prefs = save.isPending && save.variables ? { ...data.preferences, ...save.variables } : data.preferences;
  const excluded = new Set(prefs.excluded_source_ids);
  const toggleSource = (id: string, counts: boolean) => {
    const next = counts ? prefs.excluded_source_ids.filter((s) => s !== id) : [...prefs.excluded_source_ids, id];
    save.mutate({ excluded_source_ids: next });
  };

  return (
    <SettingsSection
      title="Imported listening history"
      description="Plays and play counts you brought in from other services. Plays you make in Sonara always count; a track’s play count always includes its imported plays."
    >
      <div className="grid divide-y" data-testid="imported-history">
        {USES.map((use) => (
          <SwitchRow
            key={use.key}
            title={use.title}
            description={use.description}
            control={(p) => <Switch {...p} checked={prefs[use.key]} disabled={save.isPending} onCheckedChange={(on) => save.mutate({ [use.key]: on })} />}
          />
        ))}
      </div>
      {data.sources.length > 0 && (
        <div className="grid gap-1">
          <h3 className="pt-2 text-sm font-medium">Sources</h3>
          <p className="text-[0.8rem] text-muted-foreground">A source that’s off counts for none of the above.</p>
          <ul className="grid divide-y" aria-label="Sources of imported listening history">
            {data.sources.map((source) => (
              <li key={source.id}>
                <SwitchRow
                  title={source.name ?? "A source that was removed"}
                  description={sourceLine(source)}
                  control={(p) => (
                    <Switch {...p} checked={!excluded.has(source.id)} disabled={save.isPending} onCheckedChange={(on) => toggleSource(source.id, on)} />
                  )}
                />
              </li>
            ))}
          </ul>
        </div>
      )}
      {data.events_without_source > 0 && (
        <p className="text-[0.8rem] text-muted-foreground">{plural(data.events_without_source, "imported play")} came from sources that were removed; they follow the switches above.</p>
      )}
    </SettingsSection>
  );
}
