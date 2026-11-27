"use client";

import { useQuery } from "@tanstack/react-query";
import { NumberInput, SelectField, type Option } from "@/components/ui/fields";
import { limitsApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Switch } from "@/components/ui/switch";
import type { BackgroundSettings, PlaylistSyncDefault } from "@/lib/api/types";
import { describeInterval } from "@/lib/utils/settings-validation";
import type { FieldErrors } from "@/lib/utils/validation";

const SYNC_OPTIONS: Option<PlaylistSyncDefault>[] = [
  { value: "hourly", label: "Every hour" },
  { value: "every_6_hours", label: "Every 6 hours" },
  { value: "every_12_hours", label: "Every 12 hours" },
  { value: "daily", label: "Daily" },
  { value: "weekly", label: "Weekly" },
  { value: "manual", label: "Manual only" },
];

const HOUR_OPTIONS: Option[] = Array.from({ length: 24 }, (_, h) => ({
  value: String(h),
  label: `${h.toString().padStart(2, "0")}:00`,
}));

interface Props {
  value: BackgroundSettings;
  onChange: (updater: (current: BackgroundSettings) => BackgroundSettings) => void;
  errors: FieldErrors;
}

/** Deployment ceilings (GET /settings/limits); undefined while loading or unavailable. */
export function useSettingsLimits() {
  return useQuery({ queryKey: queryKeys.limits, queryFn: limitsApi.get, staleTime: 5 * 60_000 });
}

export function BackgroundSettingsFields({ value, onChange, errors }: Props) {
  const limits = useSettingsLimits();
  const maxConcurrency = limits.data?.max_download_concurrency;
  const set = <K extends keyof BackgroundSettings>(key: K, v: BackgroundSettings[K]) => onChange((c) => ({ ...c, [key]: v }));
  const interval = describeInterval(value.scan_interval_minutes);

  return (
    <div className="grid gap-6">
      <section className="grid gap-3 rounded-xl border p-4" aria-labelledby="bg-scanning">
        <h3 id="bg-scanning" className="text-sm font-semibold">
          Library scanning
        </h3>
        <SwitchRow
          className="py-0"
          title="Scheduled scans"
          description="Look for new, changed and removed files on a schedule."
          control={(p) => <Switch {...p} checked={value.scan_enabled} onCheckedChange={(v) => set("scan_enabled", v)} />}
        />
        <FormField
          label="Scan interval"
          error={errors.scan_interval_minutes}
          hint={`15 minutes to 7 days (10080 minutes).${interval ? ` Currently ${interval}.` : ""}`}
        >
          {(control) => (
            <NumberInput
              {...control}
              className="max-w-xs"
              value={value.scan_interval_minutes}
              onValueChange={(v) => set("scan_interval_minutes", v)}
              suffix="minutes"
              disabled={!value.scan_enabled}
            />
          )}
        </FormField>
        <SwitchRow
          className="pb-0"
          title="Watch for file changes"
          description="React to changes immediately. Some network shares don’t report changes reliably; scheduled scans still catch them."
          control={(p) => <Switch {...p} checked={value.watch_filesystem} onCheckedChange={(v) => set("watch_filesystem", v)} />}
        />
      </section>

      <section className="grid gap-4 rounded-xl border p-4" aria-labelledby="bg-sync">
        <h3 id="bg-sync" className="text-sm font-semibold">
          Imports and downloads
        </h3>
        <div className="grid gap-4 sm:grid-cols-2">
          <FormField label="Default playlist sync" error={errors.playlist_sync_default} hint="For playlist subscriptions (later phases).">
            {(control) => (
              <SelectField
                {...control}
                value={value.playlist_sync_default}
                onValueChange={(v) => set("playlist_sync_default", v)}
                options={SYNC_OPTIONS}
              />
            )}
          </FormField>
          <FormField
            label="Download concurrency"
            error={errors.download_concurrency}
            hint={maxConcurrency ? `Parallel acquisition jobs, 1–${maxConcurrency} (this deployment’s limit).` : "Parallel acquisition jobs."}
          >
            {(control) => (
              <NumberInput {...control} value={value.download_concurrency} onValueChange={(v) => set("download_concurrency", v)} />
            )}
          </FormField>
        </div>
      </section>

      <section className="grid gap-3 rounded-xl border p-4" aria-labelledby="bg-metadata">
        <h3 id="bg-metadata" className="text-sm font-semibold">
          Metadata and maintenance
        </h3>
        <FormField label="Refresh metadata every" error={errors.metadata_refresh_days}>
          {(control) => (
            <NumberInput
              {...control}
              className="max-w-xs"
              value={value.metadata_refresh_days}
              onValueChange={(v) => set("metadata_refresh_days", v)}
              suffix="days"
            />
          )}
        </FormField>
        <SwitchRow
          title="Automatic categorisation"
          description="Infer moods and activities from audio analysis and rules (e.g. video game music → Gaming). Moods from your files’ tags always apply."
          control={(p) => <Switch {...p} checked={value.auto_categorize} onCheckedChange={(v) => set("auto_categorize", v)} />}
        />
        <SwitchRow
          className="pt-0"
          title="Nightly maintenance"
          description="Clean caches, verify files and back up settings during a quiet hour."
          control={(p) => <Switch {...p} checked={value.maintenance_enabled} onCheckedChange={(v) => set("maintenance_enabled", v)} />}
        />
        <FormField label="Maintenance hour" error={errors.maintenance_hour} hint="In the server’s time zone.">
          {(control) => (
            <SelectField
              {...control}
              className="max-w-xs"
              value={String(value.maintenance_hour)}
              onValueChange={(v) => set("maintenance_hour", Number(v))}
              options={HOUR_OPTIONS}
              disabled={!value.maintenance_enabled}
            />
          )}
        </FormField>
      </section>
    </div>
  );
}
