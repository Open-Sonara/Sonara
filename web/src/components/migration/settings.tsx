"use client";

/**
 * Sonara Migration (Phase 38), MX: the Migration center's settings (`/migration/settings`, administrators): which
 * networks server sources may reach, upload limits and retention, how many migrations run at once, the automation
 * policy new plans start with, how close two imported plays must be to count as one, batch size and whether new
 * server sources keep their credential for later synchronizations. Saved as the `migration` settings group.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { KeyRound } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Switch } from "@/components/ui/switch";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { centerApi, centerKeys, type MigrationSettings } from "@/lib/migration/center";
import { Section, useCanManage } from "./shared";

type Numeric = "max_upload_mb" | "upload_retention_hours" | "temp_retention_hours" | "max_concurrent_jobs" | "history_dedupe_seconds" | "batch_size";

const LIMITS: Record<Numeric, { min: number; max: number; label: string; suffix: string; hint: string }> = {
  max_upload_mb: { min: 1, max: 65_536, label: "Largest upload", suffix: "MB", hint: "Export files and archives larger than this are refused." },
  upload_retention_hours: { min: 1, max: 2160, label: "Keep uploads for", suffix: "hours", hint: "Uploaded exports are deleted after this, unless a migration in progress still reads them." },
  temp_retention_hours: { min: 1, max: 720, label: "Keep temporary files for", suffix: "hours", hint: "Unpacked archives and other temporary files." },
  max_concurrent_jobs: { min: 1, max: 16, label: "Migrations at once", suffix: "jobs", hint: "Others wait until one finishes." },
  history_dedupe_seconds: { min: 0, max: 3600, label: "Same play within", suffix: "seconds", hint: "Imported plays of the same recording this close together, from different sources, count once." },
  batch_size: { min: 50, max: 1000, label: "Batch size", suffix: "records", hint: "Each batch is saved on its own, so a stopped migration continues where it was." },
};

export function invalidNumbers(values: Pick<MigrationSettings, Numeric>): Numeric[] {
  return (Object.keys(LIMITS) as Numeric[]).filter((k) => {
    const v = values[k];
    return !Number.isInteger(v) || v < LIMITS[k].min || v > LIMITS[k].max;
  });
}

function Form({ initial }: { initial: MigrationSettings }) {
  const queryClient = useQueryClient();
  const [values, setValues] = useState<MigrationSettings>(initial);
  const set = <K extends keyof MigrationSettings>(key: K, value: MigrationSettings[K]) => setValues((prev) => ({ ...prev, [key]: value }));
  const bad = invalidNumbers(values);
  const save = useMutation({
    mutationFn: () => centerApi.saveSettings(values),
    onSuccess: (next) => {
      queryClient.setQueryData(centerKeys.settings, next);
      setValues(next);
      toast.success("Saved.");
    },
    onError: (error) => toast.error(errorMessage(error)),
  });
  return (
    <form
      className="grid gap-6"
      onSubmit={(e) => {
        e.preventDefault();
        if (bad.length === 0) save.mutate();
      }}
    >
      <Section id="migration-network" title="Network">
        <div className="divide-y rounded-xl border px-4">
          <SwitchRow title="Server sources on the local network" description="Let administrators connect servers on private addresses (a Navidrome, Plex or Jellyfin at home). Personal sources only reach their public services." control={(c) => <Switch {...c} checked={values.allow_private_networks} onCheckedChange={(v) => set("allow_private_networks", v)} />} />
          <SwitchRow title="This machine" description="Let server sources reach this computer itself (localhost). Leave off unless the other server runs here." control={(c) => <Switch {...c} checked={values.allow_loopback} onCheckedChange={(v) => set("allow_loopback", v)} />} />
        </div>
      </Section>
      <Section id="migration-limits" title="Limits">
        <div className="grid gap-4 sm:grid-cols-2">
          {(Object.keys(LIMITS) as Numeric[]).map((key) => (
            <FormField key={key} label={LIMITS[key].label} hint={LIMITS[key].hint} error={bad.includes(key) ? `Between ${LIMITS[key].min.toLocaleString("en-US")} and ${LIMITS[key].max.toLocaleString("en-US")}` : null}>
              {(control) => <NumberInput {...control} value={values[key]} onValueChange={(v) => set(key, v)} suffix={LIMITS[key].suffix} />}
            </FormField>
          ))}
        </div>
      </Section>
      <Section id="migration-defaults" title="Defaults">
        <FormField label="Automations while importing" hint="What new migration plans start with. Each plan can change it or choose its owner’s workflows; letting every automation react is chosen only when approving, by someone with the migration.manage permission.">
          {(control) => (
            <SelectField
              {...control}
              value={values.default_automation_policy}
              onValueChange={(v) => set("default_automation_policy", v)}
              options={[
                { value: "suppress", label: "Hold them back: nothing reacts to imported data" },
                { value: "defer", label: "Hold them back and offer them for approval afterwards" },
              ]}
            />
          )}
        </FormField>
        <div className="divide-y rounded-xl border px-4">
          <SwitchRow title="Keep passwords for later synchronizations" description="Used when whoever connects a source leaves “Keep the credential” at “As this server does by default”. Off, a password is deleted when the migration finishes. API keys and tokens are kept either way, until the source is disconnected." control={(c) => <Switch {...c} checked={values.keep_credentials_default} onCheckedChange={(v) => set("keep_credentials_default", v)} />} />
        </div>
      </Section>
      <div>
        <Button type="submit" disabled={save.isPending || bad.length > 0}>
          Save
        </Button>
      </div>
    </form>
  );
}

export function MigrationSettingsPage() {
  const canManage = useCanManage();
  const settings = useQuery({ queryKey: centerKeys.settings, queryFn: centerApi.settings, enabled: canManage });
  if (!canManage) return <EmptyState icon={KeyRound} title="Only administrators change the Migration center’s settings" description="These settings need the migration.manage permission." />;
  if (settings.isPending) {
    return (
      <LoadingRegion label="Loading settings">
        <ListSkeleton rows={4} />
      </LoadingRegion>
    );
  }
  if (settings.isError) {
    if (isApiError(settings.error) && settings.error.status === 403) return <EmptyState icon={KeyRound} title="Only administrators change these settings" />;
    return <ErrorState error={settings.error} onRetry={() => void settings.refetch()} />;
  }
  return (
    <div className="grid gap-4" data-testid="migration-settings">
      <div className="grid gap-1">
        <h2 className="text-lg font-semibold tracking-tight">Settings</h2>
        <p className="text-sm text-muted-foreground">How migrations behave on this server. Transfer speed, windows and spending budgets for copied files are Sonara Storage’s settings.</p>
      </div>
      <Form initial={settings.data} />
    </div>
  );
}
