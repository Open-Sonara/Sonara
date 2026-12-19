"use client";

import { RotateCw } from "lucide-react";
import { InsightsLink } from "@/components/insights/insights-link";
import { PageIntro, SettingsSection } from "@/components/settings/settings-section";
import { RequirePermission } from "@/components/settings/settings-nav";
import { ServiceList, StorageList, useSystemStatus } from "@/components/settings/system-status";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { formatDateTime, formatRelativeTime } from "@/lib/utils/format";

function SystemStatusView() {
  const status = useSystemStatus({ refresh: true });
  const updatedAt = status.dataUpdatedAt ? new Date(status.dataUpdatedAt).toISOString() : null;
  return (
    <div className="grid min-w-0 grid-cols-1 gap-5">
      <PageIntro
        title="System status"
        description="Health of the services behind Sonara. Refreshes every 15 seconds while this page is open."
        actions={
          <>
            <InsightsLink page="server" />
            <Button variant="outline" size="sm" onClick={() => void status.refetch()} disabled={status.isFetching}>
              <RotateCw className={status.isFetching ? "animate-spin" : undefined} aria-hidden />
              Refresh
            </Button>
          </>
        }
      />
      {status.isPending ? (
        <div className="grid gap-4" aria-hidden>
          <Skeleton className="h-48 rounded-2xl" />
          <Skeleton className="h-32 rounded-2xl" />
        </div>
      ) : status.isError && !status.data ? (
        <ErrorState error={status.error} title="Couldn’t load system status" onRetry={() => void status.refetch()} />
      ) : (
        status.data && (
          <>
            {status.isError && (
              <ErrorState error={status.error} title="The latest refresh failed; showing the previous result" />
            )}
            <SettingsSection
              title="Services"
              description={
                <span aria-live="polite">
                  Version {status.data.version} · started {formatDateTime(status.data.started_at)}
                  {updatedAt && <> · checked {formatRelativeTime(updatedAt)}</>}
                </span>
              }
            >
              <ServiceList services={status.data.services} />
            </SettingsSection>
            <SettingsSection title="Storage">
              <StorageList storage={status.data.storage} />
            </SettingsSection>
          </>
        )
      )}
    </div>
  );
}

export default function SystemSettingsPage() {
  return (
    <RequirePermission permission="system.view">
      <SystemStatusView />
    </RequirePermission>
  );
}
