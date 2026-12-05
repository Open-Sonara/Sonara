"use client";

/**
 * Sonara Watch (Phase 37), WS: monitoring labels, compositions, credit roles, discovery searches, feeds and module-provided targets: the
 * person's usage against the server's caps (and why a kind can't be used here), and for people who manage the server
 * the caps and limits of the `watch` settings group that sources use (read whole, written whole: other keys kept).
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { ErrorState, ListSkeleton } from "@/components/ui/states";
import { errorMessage } from "@/lib/api/errors";
import { hasPermission } from "@/lib/auth/permissions";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { watchServerSettingsApi, watchServerSettingsKey } from "@/lib/watch/server-settings";
import { sourcesKeys } from "@/lib/watch/sources";
import { TARGET_KIND_LABELS } from "@/lib/watch/types";
import { useTargetKinds } from "../sources/shared";
import type { WatchSettingsPart, WatchSettingsPartProps } from "./types";

/** The `watch` settings WS uses, with their bounds (server: services/settings.py WatchSettings). */
export const SOURCE_SETTINGS: { key: string; label: string; min: number; max: number; hint?: string }[] = [
  { key: "max_targets_per_user", label: "Targets per person, in all", min: 0, max: 10_000 },
  { key: "max_compositions_per_user", label: "Compositions per person", min: 0, max: 10_000 },
  { key: "max_labels_per_user", label: "Labels per person", min: 0, max: 10_000 },
  { key: "max_credit_targets_per_user", label: "Artists’ credits per person", min: 0, max: 1000 },
  { key: "max_searches_per_user", label: "Discovery searches per person", min: 0, max: 1000 },
  { key: "max_feeds_per_user", label: "Feeds per person", min: 0, max: 1000 },
  { key: "max_module_targets_per_user", label: "Module targets per person", min: 0, max: 1000 },
  { key: "max_discoveries_per_refresh", label: "New finds per target and check", min: 1, max: 1000 },
  { key: "search_results_per_run", label: "Results a search offers per run", min: 1, max: 100 },
  { key: "search_min_interval_hours", label: "Hours between runs of a search", min: 24, max: 720, hint: "At least a day." },
  { key: "feed_interval_minutes", label: "Minutes between checks of a feed", min: 60, max: 10_080 },
];

/** Problems with the typed values (null when they may be saved). */
export function sourceSettingsProblem(values: Record<string, string>): string | null {
  for (const s of SOURCE_SETTINGS) {
    const n = Number(values[s.key]);
    if (values[s.key] === "" || !Number.isInteger(n) || n < s.min || n > s.max) return `${s.label}: a whole number from ${s.min} to ${s.max}.`;
  }
  return null;
}

function ServerLimits() {
  const queryClient = useQueryClient();
  const current = useQuery({ queryKey: watchServerSettingsKey, queryFn: watchServerSettingsApi.get });
  const [values, setValues] = useState<Record<string, string> | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const shown = values ?? Object.fromEntries(SOURCE_SETTINGS.map((s) => [s.key, String(current.data?.[s.key] ?? "")]));
  const save = useMutation({
    // Read fresh, merge these keys, write the whole group: other sections' keys stay as they are.
    mutationFn: () => watchServerSettingsApi.save(Object.fromEntries(SOURCE_SETTINGS.map((s) => [s.key, Number(shown[s.key])]))),
    onSuccess: (saved) => {
      queryClient.setQueryData(watchServerSettingsKey, saved);
      void queryClient.invalidateQueries({ queryKey: sourcesKeys.kinds });
      setValues(null);
      toast.success("Saved. A lower limit pauses the newest targets over it at the next pass; nothing is deleted.");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t save the limits.")),
  });
  if (current.isPending) return <ListSkeleton rows={2} />;
  if (current.isError) return <ErrorState error={current.error} title="Couldn’t load the server’s limits" onRetry={() => void current.refetch()} />;
  return (
    <form
      className="grid gap-4 rounded-2xl border bg-card p-4"
      data-testid="watch-source-limits"
      onSubmit={(e) => {
        e.preventDefault();
        const why = sourceSettingsProblem(shown);
        setProblem(why);
        if (!why) save.mutate();
      }}
    >
      <div className="grid gap-1">
        <h3 className="text-sm font-medium">Limits for everyone</h3>
        <p className="text-[0.8rem] text-muted-foreground">How much each person may watch, and how often searches and feeds are checked. Checks also stay within the monitoring request budget.</p>
      </div>
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
        {SOURCE_SETTINGS.map((s) => (
          <FormField key={s.key} label={s.label} hint={s.hint}>
            {(field) => <Input {...field} inputMode="numeric" value={shown[s.key]} onChange={(e) => setValues({ ...shown, [s.key]: e.target.value.replace(/[^\d]/g, "") })} />}
          </FormField>
        ))}
      </div>
      {problem && (
        <p className="text-sm text-destructive" role="alert">
          {problem}
        </p>
      )}
      <div className="flex gap-2">
        <Button type="submit" disabled={save.isPending || values === null}>
          {save.isPending ? "Saving…" : "Save limits"}
        </Button>
        {values !== null && (
          <Button type="button" variant="ghost" onClick={() => setValues(null)}>
            Undo changes
          </Button>
        )}
      </div>
    </form>
  );
}

function SourcesPart({ canManageServer }: WatchSettingsPartProps) {
  const canMonitor = hasPermission(useCurrentUser(), "collections.use");
  const kinds = useTargetKinds(canMonitor);
  return (
    <div className="grid gap-4">
      {canMonitor &&
        (kinds.isPending ? (
          <ListSkeleton rows={2} />
        ) : kinds.isError ? (
          <ErrorState error={kinds.error} title="Couldn’t load what you watch" onRetry={() => void kinds.refetch()} />
        ) : (
          <ul className="divide-y rounded-2xl border bg-card" aria-label="What you watch" data-testid="watch-source-usage">
            {(kinds.data?.items ?? [])
              .filter((k) => k.kind !== "channel" && (k.kind !== "module" || k.module_type))
              .map((k) => (
                <li key={`${k.kind}:${k.module_type ?? ""}`} className="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5 text-sm">
                  <span>{k.module_type ? k.label : (TARGET_KIND_LABELS[k.kind] ?? k.label)}</span>
                  <span className="text-muted-foreground tabular-nums">{k.available ? `${k.count} of ${k.maximum}` : k.reason}</span>
                </li>
              ))}
          </ul>
        ))}
      {!canMonitor && <p className="text-sm text-muted-foreground">Watching labels, compositions, credits, searches and feeds needs the “Use collections” permission.</p>}
      {canManageServer && <ServerLimits />}
    </div>
  );
}

export const Sources: WatchSettingsPart = { available: true, heading: "Labels, credits, searches and feeds", Component: SourcesPart };
