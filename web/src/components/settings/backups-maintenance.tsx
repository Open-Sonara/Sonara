"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Archive, Download, ExternalLink, RefreshCw, Trash2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { CopyButton } from "@/components/ui/copy-button";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { adminApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { Backup } from "@/lib/api/types";
import { formatStorage } from "@/lib/admin/admin";
import { formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import { PageIntro, SettingsSection } from "./settings-section";
import { useSettingsGroup } from "./use-settings-group";

const RESTORE_STEPS: { text: string; command: string }[] = [
  { text: "Stop everything except the database and Redis:", command: "docker compose stop gateway web api worker scheduler" },
  {
    text: "Put the backup file under /data (for example /data/backups/), then run the restore. It shows what the backup contains and asks you to type RESTORE:",
    command: "docker compose run --rm -it api restore /data/backups/<backup file>.tar.gz",
  },
  { text: "Start Sonara again:", command: "docker compose up -d" },
];

/** Backups still being made: the list polls while any is queued or running. */
export function backupsInProgress(items: Pick<Backup, "status">[]): boolean {
  return items.some((b) => b.status === "queued" || b.status === "running");
}

function statusBadge(b: Backup) {
  const variant = b.status === "failed" ? "destructive" : b.status === "completed" ? "secondary" : "outline";
  const label = { queued: "Queued", running: "Running", completed: "Completed", failed: "Failed" }[b.status];
  return (
    <Badge variant={variant} data-testid="backup-status">
      {label}
    </Badge>
  );
}

function BackupList() {
  const queryClient = useQueryClient();
  const [removing, setRemoving] = useState<Backup | null>(null);
  const list = useQuery({
    queryKey: queryKeys.backups,
    queryFn: adminApi.backups,
    refetchInterval: (q) => (q.state.data && backupsInProgress(q.state.data.items) ? 3_000 : false),
  });
  const now = useMutation({
    mutationFn: adminApi.backupNow,
    onSuccess: () => {
      toast.success("Backup started. It runs in the background; you’ll be notified when it’s done.");
      void queryClient.invalidateQueries({ queryKey: queryKeys.backups });
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t start a backup.")),
  });
  const items = list.data?.items ?? [];
  return (
    <SettingsSection
      title="Backups"
      description="The database, the secret key and artwork, as a .tar.gz file in the backup folder. Music files aren’t included."
      footer={
        <Button onClick={() => now.mutate()} disabled={now.isPending || backupsInProgress(items)} data-testid="backup-now">
          <Archive aria-hidden /> {backupsInProgress(items) ? "Backup in progress…" : "Back up now"}
        </Button>
      }
    >
      <p className="flex items-start gap-2 rounded-lg border border-warning/40 bg-warning/10 p-3 text-xs">
        <AlertTriangle className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden />
        <span>
          A backup can contain the server’s secret key, which protects sign-in sessions and stored credentials. Keep downloaded files somewhere only you can reach, and keep a copy
          off this machine: a backup on the same disk doesn’t survive that disk.
        </span>
      </p>
      {list.isPending ? (
        <Skeleton className="h-32" />
      ) : list.isError ? (
        <ErrorState error={list.error} title="Couldn’t load backups" onRetry={() => void list.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState icon={Archive} title="No backups yet" description="Scheduled backups appear here, as do the ones you start." />
      ) : (
        <ul className="grid gap-2" aria-label="Backups" data-testid="backup-list">
          {items.map((b) => (
            <li key={b.id} className="grid gap-2 rounded-xl border bg-background/40 p-3" data-testid="backup-row">
              <div className="flex min-w-0 flex-wrap items-center gap-2">
                {statusBadge(b)}
                <span className="text-sm font-medium">{b.kind === "manual" ? "Manual" : "Scheduled"} backup</span>
                <span className="text-xs text-muted-foreground" title={formatDateTime(b.created_at)}>
                  {formatRelativeTime(b.created_at)}
                </span>
                {b.size_bytes !== null && <span className="text-xs text-muted-foreground">· {formatStorage(b.size_bytes)}</span>}
              </div>
              {b.filename && <span className="break-all font-mono text-xs text-muted-foreground">{b.filename}</span>}
              {b.details?.includes && b.details.includes.length > 0 && <span className="text-xs text-muted-foreground">Includes: {b.details.includes.join(", ")}</span>}
              {b.error && <span className="text-xs text-destructive">Error: {b.error}</span>}
              {b.status === "completed" && !b.file_present && <span className="text-xs text-muted-foreground">The file is no longer in the backup folder.</span>}
              <div className="flex flex-wrap gap-1">
                {b.status === "completed" && b.file_present && (
                  <Button asChild size="sm" variant="ghost">
                    <a href={adminApi.backupDownloadUrl(b.id)} download data-testid="backup-download">
                      <Download aria-hidden /> Download
                    </a>
                  </Button>
                )}
                {b.status !== "running" && (
                  <Button size="sm" variant="ghost" className="text-destructive hover:text-destructive" onClick={() => setRemoving(b)}>
                    <Trash2 aria-hidden /> Delete
                  </Button>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}
      <ConfirmDialog
        open={removing !== null}
        onOpenChange={(o) => !o && setRemoving(null)}
        title="Delete this backup?"
        description="The backup file is deleted too. This can’t be undone."
        confirmLabel="Delete backup"
        destructive
        onConfirm={async () => {
          if (!removing) return;
          try {
            await adminApi.deleteBackup(removing.id);
            void queryClient.invalidateQueries({ queryKey: queryKeys.backups });
            toast.success("Backup deleted");
          } catch (error) {
            toast.error(isApiError(error) && error.status === 409 ? "That backup is still running." : errorMessage(error, "Couldn’t delete the backup."));
            throw error;
          }
        }}
      />
    </SettingsSection>
  );
}

function BackupSchedule() {
  const settings = useSettingsGroup("backups");
  const v = settings.value;
  return (
    <form
      noValidate
      onSubmit={(e) => {
        e.preventDefault();
        void settings.save();
      }}
    >
      <SettingsSection
        title="Schedule"
        footer={
          v && (
            <Button type="submit" disabled={!settings.dirty || settings.saving}>
              {settings.saving ? "Saving…" : "Save changes"}
            </Button>
          )
        }
      >
        {settings.query.isPending ? (
          <Skeleton className="h-40" />
        ) : settings.query.isError ? (
          <ErrorState error={settings.query.error} title="Couldn’t load backup settings" onRetry={() => void settings.query.refetch()} />
        ) : (
          v && (
            <div className="grid gap-4">
              <SwitchRow className="pt-0" title="Scheduled backups" description="Back up automatically at the maintenance hour." control={(p) => <Switch {...p} checked={v.enabled} onCheckedChange={(enabled) => settings.setDraft((c) => ({ ...c, enabled }))} />} />
              <div className="grid gap-4 sm:grid-cols-2">
                <FormField label="How often" error={settings.errors.interval}>
                  {(c) => (
                    <SelectField
                      {...c}
                      value={v.interval}
                      onValueChange={(interval) => settings.setDraft((x) => ({ ...x, interval }))}
                      options={[
                        { value: "daily", label: "Daily" },
                        { value: "weekly", label: "Weekly" },
                      ]}
                      disabled={!v.enabled}
                    />
                  )}
                </FormField>
                <FormField label="Keep" error={settings.errors.keep} hint="Scheduled backups to keep (1–100). Manual backups are kept until you delete them.">
                  {(c) => <NumberInput {...c} value={v.keep} onValueChange={(keep) => settings.setDraft((x) => ({ ...x, keep }))} min={1} max={100} suffix="backups" />}
                </FormField>
              </div>
              <SwitchRow
                title="Include the secret key"
                description="Without it, a restored server can’t read stored credentials (such as Spotify or Last.fm connections) and everyone has to sign in again."
                control={(p) => <Switch {...p} checked={v.include_secret_key} onCheckedChange={(include_secret_key) => settings.setDraft((c) => ({ ...c, include_secret_key }))} />}
              />
              <SwitchRow
                title="Include artwork"
                description="Custom and downloaded covers. Leaving them out makes backups smaller; embedded artwork comes back with a scan."
                control={(p) => <Switch {...p} checked={v.include_artwork} onCheckedChange={(include_artwork) => settings.setDraft((c) => ({ ...c, include_artwork }))} />}
              />
              <SwitchRow
                className="pb-0"
                title="Keep a copy in the backup folder"
                description="Only matters when a storage routing rule sends backups to a storage location: with this off, the file in the backup folder is deleted once the upload is verified."
                control={(p) => <Switch {...p} checked={v.keep_local_copy ?? false} onCheckedChange={(keep_local_copy) => settings.setDraft((c) => ({ ...c, keep_local_copy }))} />}
              />
            </div>
          )
        )}
      </SettingsSection>
    </form>
  );
}

function RestoreHelp() {
  return (
    <SettingsSection title="Restoring" description="Restores run from the command line with Sonara stopped, so a half-restored server is never serving people. A restore replaces everything in the database.">
      <ol className="grid gap-3 text-sm">
        {RESTORE_STEPS.map((step, i) => (
          <li key={step.command} className="grid gap-1.5">
            <span>
              {i + 1}. {step.text}
            </span>
            <div className="flex min-w-0 items-center gap-2">
              <code className="min-w-0 flex-1 whitespace-pre-wrap break-all rounded-md bg-muted px-2 py-1.5 font-mono text-xs">{step.command}</code>
              <CopyButton value={step.command} label="Copy command" />
            </div>
          </li>
        ))}
      </ol>
      <p className="text-xs text-muted-foreground">
        Restores work from older Sonara versions (the database is migrated afterwards) but not from newer ones. The{" "}
        <a href="https://github.com/Open-Sonara/Sonara-Docs/blob/main/BACKUPS.md" target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-0.5 font-medium text-brand-text underline-offset-4 hover:underline">
          backup guide
          <ExternalLink className="size-3" aria-hidden />
          <span className="sr-only">(opens in a new tab)</span>
        </a>{" "}
        covers everything, including moving to a new server.
      </p>
    </SettingsSection>
  );
}

export function BackupsPage() {
  return (
    <div className="grid min-w-0 gap-6">
      <PageIntro title="Backups" description="Back up the database regularly, and keep copies on another disk." />
      <BackupList />
      <BackupSchedule />
      <RestoreHelp />
    </div>
  );
}

function UpdateCard({ enabled }: { enabled: boolean }) {
  const queryClient = useQueryClient();
  const status = useQuery({ queryKey: queryKeys.updateStatus, queryFn: adminApi.update });
  const check = useMutation({
    mutationFn: adminApi.checkUpdate,
    onSuccess: (s) => queryClient.setQueryData(queryKeys.updateStatus, s),
    onError: (e) => toast.error(errorMessage(e, "Couldn’t check for updates.")),
  });
  const s = status.data;
  return (
    <SettingsSection
      title="Updates"
      description="Sonara can ask GitHub once a day whether a newer release exists. Nothing about this server is sent."
      footer={
        <Button variant="outline" onClick={() => check.mutate()} disabled={!enabled || check.isPending} title={enabled ? undefined : "Turn on update checks first"}>
          <RefreshCw className={check.isPending ? "animate-spin" : undefined} aria-hidden /> Check now
        </Button>
      }
    >
      {status.isPending ? (
        <Skeleton className="h-16" />
      ) : status.isError ? (
        <ErrorState error={status.error} title="Couldn’t load the update status" onRetry={() => void status.refetch()} />
      ) : (
        s && (
          <dl className="grid gap-2 text-sm" data-testid="update-status">
            <div className="flex flex-wrap gap-2">
              <dt className="text-muted-foreground">This server:</dt>
              <dd className="font-medium">{s.current}</dd>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <dt className="text-muted-foreground">Latest release:</dt>
              <dd>
                {!s.enabled && !s.latest ? (
                  <span className="text-muted-foreground">Not checked (update checks are off)</span>
                ) : s.latest ? (
                  <span className="flex flex-wrap items-center gap-2">
                    <span className="font-medium">{s.latest}</span>
                    {s.available ? <Badge>Update available</Badge> : <Badge variant="secondary">Up to date</Badge>}
                    {s.url && s.available && (
                      <a href={s.url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-xs font-medium underline-offset-4 hover:underline">
                        Release notes <ExternalLink className="size-3" aria-hidden />
                      </a>
                    )}
                  </span>
                ) : (
                  <span className="text-muted-foreground">Not checked yet</span>
                )}
              </dd>
            </div>
            {s.checked_at && (
              <p className="text-xs text-muted-foreground">
                Last checked {formatRelativeTime(s.checked_at)}
                {s.error ? ` · ${s.error}` : ""}
              </p>
            )}
          </dl>
        )
      )}
    </SettingsSection>
  );
}

export function MaintenancePage() {
  const settings = useSettingsGroup("maintenance");
  const v = settings.value;
  return (
    <div className="grid min-w-0 gap-6">
      <PageIntro title="Maintenance" description="Keep people out while you work on the server, and check for new Sonara releases." />
      <form
        noValidate
        onSubmit={(e) => {
          e.preventDefault();
          void settings.save();
        }}
      >
        <SettingsSection
          title="Maintenance mode"
          description="While it’s on, everyone without server management sees a maintenance page with your message. Administrators keep working, and background jobs continue."
          footer={
            v && (
              <Button type="submit" disabled={!settings.dirty || settings.saving}>
                {settings.saving ? "Saving…" : "Save changes"}
              </Button>
            )
          }
        >
          {settings.query.isPending ? (
            <Skeleton className="h-40" />
          ) : settings.query.isError ? (
            <ErrorState error={settings.query.error} title="Couldn’t load maintenance settings" onRetry={() => void settings.query.refetch()} />
          ) : (
            v && (
              <div className="grid gap-4">
                <SwitchRow
                  className="pt-0"
                  title="Maintenance mode"
                  description="Turn on before upgrades or restores that people shouldn’t notice half-way."
                  control={(p) => <Switch {...p} checked={v.maintenance_mode} onCheckedChange={(maintenance_mode) => settings.setDraft((c) => ({ ...c, maintenance_mode }))} />}
                />
                <FormField label="Message" optional error={settings.errors.message} hint="Shown on the maintenance page and the sign-in page.">
                  {(c) => <Textarea {...c} value={v.message} onChange={(e) => settings.setDraft((x) => ({ ...x, message: e.target.value }))} placeholder="Back by 10 pm after the upgrade." className="min-h-20" />}
                </FormField>
                <SwitchRow
                  className="pb-0"
                  title="Check for updates"
                  description="Ask GitHub’s releases API once a day for the latest Sonara version and notify administrators about a new one."
                  control={(p) => <Switch {...p} checked={v.check_for_updates} onCheckedChange={(check_for_updates) => settings.setDraft((c) => ({ ...c, check_for_updates }))} />}
                />
              </div>
            )
          )}
        </SettingsSection>
      </form>
      <UpdateCard enabled={Boolean(settings.query.data?.check_for_updates)} />
    </div>
  );
}
