"use client";

import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { FolderPlus } from "lucide-react";
import { AcquisitionSettingsFields } from "@/components/settings/acquisition-fields";
import { AuthorizedSources } from "@/components/settings/authorized-sources";
import { InsightsLink } from "@/components/insights/insights-link";
import { PageIntro, SettingsSection } from "@/components/settings/settings-section";
import { RequirePermission } from "@/components/settings/settings-nav";
import { useSettingsGroup } from "@/components/settings/use-settings-group";
import { Button } from "@/components/ui/button";
import { HealthBadge } from "@/components/ui/health-badge";
import { ToneBadge } from "@/components/ui/tone-badge";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { providerStatusName } from "@/lib/acquisition/sources";
import { acquisitionApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { validateAcquisitionSettings } from "@/lib/utils/settings-validation";

function StatusCard() {
  const status = useQuery({ queryKey: queryKeys.acquisitionStatus, queryFn: acquisitionApi.status, refetchInterval: 30_000 });
  return (
    <SettingsSection title="Status" description="Whether Sonara can acquire music right now.">
      {status.isPending ? (
        <Skeleton className="h-24" />
      ) : status.isError ? (
        <ErrorState error={status.error} title="Couldn’t load acquisition status" onRetry={() => void status.refetch()} />
      ) : (
        <div className="grid gap-3" data-testid="acquisition-status">
          <dl className="grid gap-px overflow-hidden rounded-xl border bg-border sm:grid-cols-3">
            <div className="grid gap-0.5 bg-card px-4 py-3">
              <dt className="text-xs text-muted-foreground">Acquisition</dt>
              <dd className="text-sm font-medium">{!status.data.enabled ? "Off" : status.data.paused ? "Paused" : "On"}</dd>
            </div>
            <div className="grid gap-0.5 bg-card px-4 py-3">
              <dt className="text-xs text-muted-foreground">Approval</dt>
              <dd className="text-sm font-medium">{status.data.require_approval ? "Required for requests" : "Not required"}</dd>
            </div>
            <div className="grid min-w-0 gap-0.5 bg-card px-4 py-3">
              <dt className="text-xs text-muted-foreground">Destination</dt>
              <dd className="truncate text-sm font-medium" title={status.data.destination ?? undefined}>
                {status.data.destination ?? "Not set"}
              </dd>
            </div>
          </dl>
          {status.data.destination_error && (
            <div className="flex flex-wrap items-center gap-3 rounded-xl border border-warning/40 bg-warning/10 p-3 text-sm">
              <p className="min-w-0 flex-1">
                Downloads can’t start: {status.data.destination_error.replace(/^destination_root_id:\s*/, "").replace(/\*/g, "")}.
              </p>
              <Button asChild size="sm" variant="outline">
                <Link href="/settings/library">
                  <FolderPlus aria-hidden /> Library folders
                </Link>
              </Button>
            </div>
          )}
          <ul className="grid gap-2" aria-label="Providers">
            {status.data.providers.map((p) => (
              <li key={p.provider} className="flex flex-wrap items-center justify-between gap-2 rounded-lg border bg-background/40 px-3 py-2" data-testid="acquisition-provider">
                <span className="text-sm font-medium">{providerStatusName(p)}</span>
                {p.status !== undefined ? (
                  <span className="flex items-center gap-3 text-xs text-muted-foreground">
                    {p.yt_dlp_version && <span>yt-dlp {p.yt_dlp_version}</span>}
                    <span>JavaScript runtime: {p.js_runtime ?? "missing"}</span>
                    <HealthBadge status={p.status} />
                  </span>
                ) : (
                  <ToneBadge tone={p.available ? "good" : "neutral"} className="max-w-full text-left [overflow-wrap:anywhere]">
                    {p.available ? "Available" : (p.reason ?? "Not available")}
                  </ToneBadge>
                )}
              </li>
            ))}
          </ul>
          {status.data.providers.some((p) => p.status === "degraded") && (
            <p className="text-xs text-muted-foreground">Degraded: some sites need a JavaScript runtime for yt-dlp; downloads may fail until one is installed.</p>
          )}
        </div>
      )}
    </SettingsSection>
  );
}

function AcquisitionForm() {
  const settings = useSettingsGroup("acquisition", validateAcquisitionSettings);
  return (
    <form
      noValidate
      onSubmit={(e) => {
        e.preventDefault();
        void settings.save();
      }}
    >
      <SettingsSection
        title="Rules"
        description="Where acquired music goes and which files are accepted."
        footer={
          settings.value && (
            <>
              {settings.dirty && (
                <Button type="button" variant="ghost" onClick={settings.reset}>
                  Discard changes
                </Button>
              )}
              <Button type="submit" disabled={!settings.dirty || settings.saving}>
                {settings.saving ? "Saving…" : "Save changes"}
              </Button>
            </>
          )
        }
      >
        {settings.query.isPending ? (
          <Skeleton className="h-64" />
        ) : settings.query.isError ? (
          <ErrorState error={settings.query.error} title="Couldn’t load acquisition settings" onRetry={() => void settings.query.refetch()} />
        ) : (
          settings.value && <AcquisitionSettingsFields value={settings.value} onChange={settings.setDraft} errors={settings.errors} />
        )}
      </SettingsSection>
    </form>
  );
}

function AcquisitionSettingsPage() {
  const user = useCurrentUser();
  return (
    <div className="grid min-w-0 gap-6">
      <PageIntro title="Acquisition" description="Downloading music from YouTube, Jamendo, the Internet Archive, SoundCloud and feeds into a managed library, limited to sources you authorize." actions={<InsightsLink page="acquisition" />} />
      <StatusCard />
      {(hasPermission(user, "acquisition.manage") || hasPermission(user, "system.manage")) && <AcquisitionForm />}
      <AuthorizedSources />
    </div>
  );
}

export default function Page() {
  return (
    <RequirePermission permission="acquisition.manage">
      <AcquisitionSettingsPage />
    </RequirePermission>
  );
}
