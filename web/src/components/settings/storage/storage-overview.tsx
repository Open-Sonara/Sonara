"use client";

import { useQuery } from "@tanstack/react-query";
import { HardDrive, Plus, Server } from "lucide-react";
import Link from "next/link";
import { InsightsLink } from "@/components/insights/insights-link";
import { Button } from "@/components/ui/button";
import { NumberInput } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { ToneBadge } from "@/components/ui/tone-badge";
import { storageApi, storageKeys } from "@/lib/storage/api";
import { PURPOSE_LABELS, TIER_LABELS, providerLine, storageAlerts } from "@/lib/storage/location-display";
import { validateStorageSettings } from "@/lib/storage/location-form";
import type { StorageLocation } from "@/lib/storage/types";
import { formatRelativeTime } from "@/lib/utils/format";
import { PageIntro, SettingsSection } from "../settings-section";
import { useSettingsGroup } from "../use-settings-group";
import { HealthChip, StorageNotice, UsageBar, useStorageFlavors } from "./storage-parts";

export const NEW_LOCATION_HREF = "/settings/storage/locations/new";

export function locationHref(id: string): string {
  return `/settings/storage/locations/${encodeURIComponent(id)}`;
}

function lastTestText(l: Pick<StorageLocation, "last_test_at" | "last_test_ok">): string {
  if (!l.last_test_at) return "Never tested";
  return `${l.last_test_ok ? "Test passed" : "Test failed"} ${formatRelativeTime(l.last_test_at)}`;
}

function LocationRow({ location, flavors }: { location: StorageLocation; flavors: { kind: string; flavor: string; label: string }[] | undefined }) {
  const l = location;
  const where = l.provider.kind === "local" ? l.base_path : l.bucket ? `${l.bucket}/${l.prefix}` : l.prefix || null;
  return (
    <li className="grid min-w-0 gap-2 rounded-xl border bg-card p-4" data-testid="storage-location" data-location-id={l.id}>
      <div className="flex min-w-0 items-start gap-3">
        {l.provider.kind === "local" ? <Server className="mt-0.5 size-5 shrink-0 text-muted-foreground" aria-hidden /> : <HardDrive className="mt-0.5 size-5 shrink-0 text-muted-foreground" aria-hidden />}
        <div className="grid min-w-0 flex-1 gap-1.5">
          <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
            <Link href={locationHref(l.id)} className="min-w-0 font-medium break-words underline-offset-4 outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring rounded">
              {l.name}
            </Link>
            {l.enabled ? <ToneBadge tone="good">Enabled</ToneBadge> : <ToneBadge tone="neutral">Disabled</ToneBadge>}
            <ToneBadge tone="neutral">{PURPOSE_LABELS[l.purpose]}</ToneBadge>
            <ToneBadge tone="neutral">{TIER_LABELS[l.tier]}</ToneBadge>
            {l.mode === "read_only" && <ToneBadge tone="neutral">Read-only</ToneBadge>}
            {l.playback_allowed === false && <ToneBadge tone="neutral">Backup-only</ToneBadge>}
          </div>
          <p className="text-xs text-muted-foreground break-words">
            {providerLine(l.provider, flavors)}
            {l.library_root && <> · library folder “{l.library_root.name}”</>}
          </p>
          {where && <p className="min-w-0 font-mono text-xs break-all text-muted-foreground">{where}</p>}
          <HealthChip health={l.health} testId="location-health" />
          <UsageBar used={l.used_bytes} quota={l.quota_bytes} className="max-w-sm" />
          <p className="text-xs text-muted-foreground">{lastTestText(l)}</p>
        </div>
      </div>
    </li>
  );
}

function Locations() {
  const locations = useQuery({ queryKey: storageKeys.locations, queryFn: () => storageApi.locations(), refetchInterval: 60_000 });
  const flavors = useStorageFlavors();
  if (locations.isPending) return <ListSkeleton rows={3} />;
  if (locations.isError) return <ErrorState error={locations.error} title="Couldn’t load storage locations" onRetry={() => void locations.refetch()} />;
  const items = locations.data.items;
  const alerts = storageAlerts(items);
  const onlyHere = items.every((l) => l.provider.kind === "local");
  if (items.length === 0) {
    return (
      <EmptyState
        icon={Server}
        title="Music is stored on this server"
        description="Library folders on this server show up here as storage locations. Add a storage location to keep music, backups or copies with an S3-compatible service, on a mounted share, or with a module’s storage."
        action={
          <Button asChild>
            <Link href={NEW_LOCATION_HREF}>
              <Plus aria-hidden /> Add a storage location
            </Link>
          </Button>
        }
      />
    );
  }
  return (
    <div className="grid min-w-0 gap-3">
      {alerts.length > 0 && (
        <ul className="grid gap-2" aria-label="Storage alerts" data-testid="storage-alerts">
          {alerts.map((a) => (
            <li key={`${a.kind}-${a.location.id}`}>
              <StorageNotice tone={a.kind === "restricted" ? "warning" : "bad"} testId={`storage-alert-${a.kind}`}>
                {a.message}{" "}
                <Link href={locationHref(a.location.id)} className="font-medium underline underline-offset-4">
                  Open {a.location.name}
                </Link>
              </StorageNotice>
            </li>
          ))}
        </ul>
      )}
      {onlyHere && (
        <StorageNotice tone="info" title="Music is stored on this server" testId="storage-local-only">
          Each library folder is a storage location on this server, listed below. Add a storage location to use an S3-compatible service, a mounted share, or a module’s storage.
        </StorageNotice>
      )}
      <ul className="grid gap-2" aria-label="Storage locations">
        {items.map((l) => (
          <LocationRow key={l.id} location={l} flavors={flavors.data?.items} />
        ))}
      </ul>
    </div>
  );
}

function StorageSettingsForm() {
  const settings = useSettingsGroup("storage", validateStorageSettings);
  const v = settings.value;
  const set = <K extends keyof NonNullable<typeof v>>(key: K, value: NonNullable<typeof v>[K]) => settings.setDraft((c) => ({ ...c, [key]: value }));
  return (
    <form
      noValidate
      onSubmit={(e) => {
        e.preventDefault();
        void settings.save();
      }}
    >
      <SettingsSection
        id="storage-settings"
        title="Storage settings"
        description="How Sonara talks to every remote location. Each location can override its own limits."
        footer={
          v && (
            <Button type="submit" disabled={!settings.dirty || settings.saving}>
              {settings.saving ? "Saving…" : "Save changes"}
            </Button>
          )
        }
      >
        {settings.query.isPending ? (
          <Skeleton className="h-64" />
        ) : settings.query.isError ? (
          <ErrorState error={settings.query.error} title="Couldn’t load storage settings" onRetry={() => void settings.query.refetch()} />
        ) : (
          v && (
            <div className="grid gap-6">
              <div className="grid gap-1">
                <h3 className="text-sm font-semibold">Private networks</h3>
                <SwitchRow
                  className="pt-1"
                  title="Allow private network endpoints"
                  description="Lets providers marked “on my private network” use addresses on your local network (such as a NAS running MinIO) and plain http. Leave it off unless you need it: while it’s on, anyone who can manage storage can make this server send requests to devices on your network. Loopback addresses are always refused."
                  control={(p) => <Switch {...p} checked={v.allow_private_endpoints} onCheckedChange={(on) => set("allow_private_endpoints", on)} />}
                />
              </div>

              <div className="grid gap-3">
                <h3 className="text-sm font-semibold">Health checks</h3>
                <p className="text-xs text-muted-foreground">
                  After several failures in a row a location counts as unavailable. Sonara then stops sending it requests for a while, doubling the wait after each failed retry, so one
                  provider’s outage never slows down anything else. Its files stay in the library.
                </p>
                <div className="grid gap-4 sm:grid-cols-2">
                  <FormField label="Check every" error={settings.errors.health_check_interval_s}>
                    {(c) => <NumberInput {...c} value={v.health_check_interval_s} onValueChange={(n) => set("health_check_interval_s", n)} suffix="seconds" />}
                  </FormField>
                  <FormField label="Failures before unavailable" error={settings.errors.failure_threshold}>
                    {(c) => <NumberInput {...c} value={v.failure_threshold} onValueChange={(n) => set("failure_threshold", n)} />}
                  </FormField>
                  <FormField label="First wait before retrying" error={settings.errors.circuit_base_s}>
                    {(c) => <NumberInput {...c} value={v.circuit_base_s} onValueChange={(n) => set("circuit_base_s", n)} suffix="seconds" />}
                  </FormField>
                  <FormField label="Longest wait" error={settings.errors.circuit_max_s}>
                    {(c) => <NumberInput {...c} value={v.circuit_max_s} onValueChange={(n) => set("circuit_max_s", n)} suffix="seconds" />}
                  </FormField>
                </div>
              </div>

              <div className="grid gap-3">
                <h3 className="text-sm font-semibold">Downloads, links and scans</h3>
                <div className="grid gap-4 sm:grid-cols-2">
                  <FormField label="Signed link lifetime for new locations" error={settings.errors.default_url_expiry_s} hint="30 seconds to 7 days. Used for direct playback.">
                    {(c) => <NumberInput {...c} value={v.default_url_expiry_s} onValueChange={(n) => set("default_url_expiry_s", n)} suffix="seconds" />}
                  </FormField>
                  <FormField label="Space for temporary downloads" error={settings.errors.staging_max_gb} hint="Remote files downloaded for analysis or converting wait here until they’re done.">
                    {(c) => <NumberInput {...c} value={v.staging_max_gb} onValueChange={(n) => set("staging_max_gb", n)} suffix="GB" />}
                  </FormField>
                  <FormField label="Daily download budget for background work" error={settings.errors.background_fetch_daily_gb} hint="Per location, for analysis, fingerprinting and prefetching. 0 means no limit.">
                    {(c) => <NumberInput {...c} value={v.background_fetch_daily_gb} onValueChange={(n) => set("background_fetch_daily_gb", n)} suffix="GB" />}
                  </FormField>
                  <FormField label="Scan requests per second" error={settings.errors.default_scan_rps} hint="For locations without their own limit.">
                    {(c) => <NumberInput {...c} value={v.default_scan_rps} onValueChange={(n) => set("default_scan_rps", n)} suffix="per s" />}
                  </FormField>
                </div>
              </div>

              <div className="grid gap-1">
                <h3 className="text-sm font-semibold">Integrity and backups</h3>
                <FormField label="Files checked each day" error={settings.errors.integrity_daily_sample} hint="A random sample of stored files is read and compared with its checksum. 0 turns the daily check off." className="pt-2 sm:max-w-xs">
                  {(c) => <NumberInput {...c} value={v.integrity_daily_sample} onValueChange={(n) => set("integrity_daily_sample", n)} suffix="files" />}
                </FormField>
                <SwitchRow
                  title="Verify copies by reading them back"
                  description="When a provider can’t confirm a checksum, Sonara reads a copied file back and compares it before trusting the copy. Slower, and it counts as downloads, but damaged copies are caught before any original is removed."
                  control={(p) => <Switch {...p} checked={v.verify_by_readback} onCheckedChange={(on) => set("verify_by_readback", on)} />}
                />
                <SwitchRow
                  className="pb-0"
                  title="Include the secret key in backups stored remotely"
                  description="Off by default. The secret key decrypts the storage credentials and other secrets inside a backup, so anyone holding both could use them. Keep the key (config/secret.key, or SONARA_SECRET_KEY) somewhere separate from remote backups."
                  control={(p) => <Switch {...p} checked={v.remote_backups_include_secret_key} onCheckedChange={(on) => set("remote_backups_include_secret_key", on)} />}
                />
              </div>
            </div>
          )
        )}
      </SettingsSection>
    </form>
  );
}

export function StorageOverviewPage() {
  return (
    <div className="grid min-w-0 gap-6">
      <PageIntro
        title="Storage"
        description="Where Sonara keeps music and other files: folders on this server, mounted shares, S3-compatible services and storage from modules. A recording keeps its place in playlists and history wherever its file is stored."
        actions={
          <>
            <InsightsLink page="storage" size="default" />
            <Button asChild>
              <Link href={NEW_LOCATION_HREF} data-testid="add-storage-location">
                <Plus aria-hidden /> Add a storage location
              </Link>
            </Button>
          </>
        }
      />
      <Locations />
      <StorageSettingsForm />
    </div>
  );
}
