"use client";

/**
 * Settings → Maintenance: maintenance mode and update checks. (Backups moved to the Vault center in Phase 40:
 * `/settings/backups` redirects to `/vault`.)
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ExternalLink, RefreshCw } from "lucide-react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { adminApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import { formatRelativeTime } from "@/lib/utils/format";
import { PageIntro, SettingsSection } from "./settings-section";
import { useSettingsGroup } from "./use-settings-group";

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
