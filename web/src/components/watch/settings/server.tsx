"use client";

/**
 * Sonara Watch (Phase 37), WX: the server's monitoring switch and budgets (the existing `collections` group:
 * monitoring on or off, catalog requests per run and per day, the refresh interval, per-person monitoring caps) and
 * Watch's release-week retries and retention (the `watch` group). Both groups are replaced whole by their `PUT`, so
 * each save reads the group again, merges these keys and writes it back (other sections' keys are kept). Shown to
 * people who manage the server (`acquisition.manage`, or `system.manage`).
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { NumberInput } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { ErrorState, ListSkeleton } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { type CollectionServerSettings, monitoringApi, monitoringKeys } from "@/lib/collections/monitoring";
import { watchKeys } from "@/lib/watch/api";
import { parseHours, type WatchServerSettings, watchSettingsApi, watchSettingsKey } from "@/lib/watch/center";
import type { WatchSettingsPart } from "./types";

/** The `collections` keys this section edits (the Collections settings page edits the rest). */
type CollectionKey = "monitoring_enabled" | "refresh_interval_hours" | "catalog_requests_per_run" | "catalog_requests_per_day" | "max_monitored_artists_per_user" | "max_monitored_releases_per_user";

const RETENTION: { key: "change_events_days" | "ledger_days" | "inbox_state_days" | "usage_days"; label: string; hint: string; min: number }[] = [
  { key: "change_events_days", label: "Keep catalog changes", hint: "Days of release and catalog history (30–3650).", min: 30 },
  { key: "ledger_days", label: "Keep the notification record", hint: "Days Sonara remembers what it already told someone, so nothing is sent twice (30–3650).", min: 30 },
  { key: "inbox_state_days", label: "Keep Discovery Inbox decisions", hint: "Days dismissed and snoozed items stay remembered (30–3650).", min: 30 },
  { key: "usage_days", label: "Keep provider usage", hint: "Days of per-provider request counts (7–3650).", min: 7 },
];

function MonitoringForm({ current }: { current: CollectionServerSettings }) {
  const queryClient = useQueryClient();
  const [values, setValues] = useState<Pick<CollectionServerSettings, CollectionKey>>(() => ({
    monitoring_enabled: current.monitoring_enabled,
    refresh_interval_hours: current.refresh_interval_hours,
    catalog_requests_per_run: current.catalog_requests_per_run,
    catalog_requests_per_day: current.catalog_requests_per_day,
    max_monitored_artists_per_user: current.max_monitored_artists_per_user,
    max_monitored_releases_per_user: current.max_monitored_releases_per_user,
  }));
  const save = useMutation({
    mutationFn: async () => {
      const fresh = await monitoringApi.serverSettings();
      return monitoringApi.saveServerSettings({ ...fresh, ...values });
    },
    onSuccess: (saved) => {
      queryClient.setQueryData(monitoringKeys.serverSettings, saved);
      void queryClient.invalidateQueries({ queryKey: monitoringKeys.preferences });
      void queryClient.invalidateQueries({ queryKey: watchKeys.all });
      toast.success("Monitoring settings saved");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t save the monitoring settings.")),
  });
  const fields = isApiError(save.error) ? save.error.fields : {};
  const number = (key: Exclude<CollectionKey, "monitoring_enabled">, label: string, hint: string, suffix?: string) => (
    <FormField label={label} hint={hint} error={fields[key]?.[0] ?? null}>
      {(control) => <NumberInput {...control} value={values[key]} suffix={suffix} onValueChange={(v) => setValues((s) => ({ ...s, [key]: v }))} />}
    </FormField>
  );
  return (
    <form
      className="grid gap-3"
      data-testid="watch-server-monitoring"
      onSubmit={(e) => {
        e.preventDefault();
        save.mutate();
      }}
    >
      <h3 className="text-sm font-semibold">Catalog checks</h3>
      <SwitchRow
        title="Monitoring"
        description="Check catalogs for the artists and releases people monitor. Off: nothing is checked and Watch works from the library and stored catalog data only."
        control={(props) => <Switch {...props} checked={values.monitoring_enabled} onCheckedChange={(v) => setValues((s) => ({ ...s, monitoring_enabled: v }))} />}
      />
      <div className="grid gap-4 sm:grid-cols-2">
        {number("catalog_requests_per_day", "Catalog requests per day", "Every provider’s requests count against this total; 0 stops all checks.")}
        {number("catalog_requests_per_run", "Catalog requests per run", "How many requests one scheduled pass may make.")}
        {number("refresh_interval_hours", "Refresh interval", "How long a monitored artist’s or release’s catalog stays fresh (6–2160 hours).", "hours")}
        {number("max_monitored_artists_per_user", "Monitored artists per person", "0: nobody can monitor artists.")}
        {number("max_monitored_releases_per_user", "Monitored releases per person", "0: nobody can monitor releases.")}
      </div>
      <p className="text-sm text-muted-foreground">
        Automatic acquisition, enrollment and storage limits are in{" "}
        <Link href="/collections/settings" className="underline underline-offset-4">
          Collections settings
        </Link>
        .
      </p>
      <div>
        <Button type="submit" disabled={save.isPending}>
          {save.isPending ? "Saving…" : "Save catalog checks"}
        </Button>
      </div>
    </form>
  );
}

function RetentionForm({ current }: { current: WatchServerSettings }) {
  const queryClient = useQueryClient();
  const [retries, setRetries] = useState(current.release_retry_hours.join(", "));
  const [days, setDays] = useState(() => Object.fromEntries(RETENTION.map((r) => [r.key, current[r.key]])) as Record<(typeof RETENTION)[number]["key"], number>);
  const parsed = parseHours(retries);
  const save = useMutation({
    mutationFn: () => watchSettingsApi.save({ ...days, release_retry_hours: parsed ?? [] }),
    onSuccess: (saved) => {
      queryClient.setQueryData(watchSettingsKey, saved);
      toast.success("Watch settings saved");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t save the Watch settings.")),
  });
  const fields = isApiError(save.error) ? save.error.fields : {};
  return (
    <form
      className="grid gap-3"
      data-testid="watch-server-retention"
      onSubmit={(e) => {
        e.preventDefault();
        if (parsed) save.mutate();
      }}
    >
      <h3 className="text-sm font-semibold">Release week and retention</h3>
      <FormField
        label="Retries after a release"
        hint="Hours after a release when Sonara looks again for its recordings, in increasing order (for example 1, 6, 24, 72); then the weekly search."
        error={parsed === null ? "Whole numbers of hours, separated by commas." : (fields.release_retry_hours?.[0] ?? null)}
      >
        {(control) => <Input {...control} value={retries} onChange={(e) => setRetries(e.target.value)} className="sm:w-72" />}
      </FormField>
      <div className="grid gap-4 sm:grid-cols-2">
        {RETENTION.map((r) => (
          <FormField key={r.key} label={r.label} hint={r.hint} error={fields[r.key]?.[0] ?? null}>
            {(control) => <NumberInput {...control} value={days[r.key]} suffix="days" onValueChange={(v) => setDays((s) => ({ ...s, [r.key]: v }))} />}
          </FormField>
        ))}
      </div>
      <div>
        <Button type="submit" disabled={save.isPending || parsed === null}>
          {save.isPending ? "Saving…" : "Save release week and retention"}
        </Button>
      </div>
    </form>
  );
}

function ServerPart() {
  const collections = useQuery({ queryKey: monitoringKeys.serverSettings, queryFn: monitoringApi.serverSettings });
  const watch = useQuery({ queryKey: watchSettingsKey, queryFn: watchSettingsApi.get });
  if (collections.isPending || watch.isPending) return <ListSkeleton rows={3} />;
  if (collections.isError) return <ErrorState error={collections.error} title="Couldn’t load the monitoring settings" onRetry={() => void collections.refetch()} />;
  if (watch.isError) return <ErrorState error={watch.error} title="Couldn’t load the Watch settings" onRetry={() => void watch.refetch()} />;
  return (
    <div className="grid max-w-3xl gap-6" data-testid="watch-server-settings">
      <MonitoringForm current={collections.data} />
      <RetentionForm current={watch.data} />
    </div>
  );
}

export const Server: WatchSettingsPart = { available: true, heading: "Server", serverOnly: true, Component: ServerPart };
