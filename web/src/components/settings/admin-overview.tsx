"use client";

import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, Download, RotateCw } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { adminApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import type { AdminOverview } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { formatStorage, formatTileCount, ofTotal, taskLabel } from "@/lib/admin/admin";
import { formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import { PageIntro, SettingsSection } from "./settings-section";
import { ServiceList, StorageList, useSystemStatus } from "./system-status";

function Tile({ label, value, detail, href, linkLabel, testId }: { label: string; value: ReactNode; detail?: ReactNode; href?: string; linkLabel?: string; testId?: string }) {
  return (
    <div className="grid min-w-0 content-start gap-1 rounded-2xl border bg-card p-4" data-testid={testId}>
      <p className="text-xs font-medium text-muted-foreground">{label}</p>
      <p className="text-2xl font-semibold tracking-tight tabular-nums">{value}</p>
      {detail && <p className="text-xs text-muted-foreground">{detail}</p>}
      {href && (
        <Link href={href} className="w-fit rounded-sm text-xs font-medium text-brand-text underline-offset-4 outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">
          {linkLabel}
        </Link>
      )}
    </div>
  );
}

function Group({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="grid min-w-0 gap-3" aria-label={title}>
      <h2 className="text-sm font-semibold text-muted-foreground">{title}</h2>
      <div className="grid grid-cols-2 gap-3 md:grid-cols-3 2xl:grid-cols-6">{children}</div>
    </section>
  );
}

function Problems({ data }: { data: AdminOverview }) {
  const { failing_tasks: tasks, failing_subscriptions: subs } = data.jobs;
  if (tasks.length === 0 && subs === 0) return null;
  return (
    <SettingsSection title="Needs attention" description="Background work that keeps failing." className="border-destructive/40">
      <ul className="grid gap-2" data-testid="overview-problems">
        {tasks.map((t) => (
          <li key={t.task} className="flex min-w-0 items-start gap-2 text-sm">
            <AlertTriangle className="mt-0.5 size-4 shrink-0 text-destructive" aria-hidden />
            <span className="grid min-w-0 gap-0.5">
              <span className="font-medium">{taskLabel(t.task)}</span>
              {t.error && <span className="break-words font-mono text-xs text-muted-foreground">{t.error}</span>}
              {t.last_run_at && <span className="text-xs text-muted-foreground">Last run {formatRelativeTime(t.last_run_at)}</span>}
            </span>
          </li>
        ))}
        {subs > 0 && (
          <li className="flex items-start gap-2 text-sm">
            <AlertTriangle className="mt-0.5 size-4 shrink-0 text-destructive" aria-hidden />
            <span>
              {subs} subscription{subs === 1 ? "" : "s"} failing to sync.{" "}
              <Link href="/subscriptions" className="font-medium underline-offset-4 hover:underline">
                Open subscriptions
              </Link>
            </span>
          </li>
        )}
      </ul>
    </SettingsSection>
  );
}

/** The administration landing page: library, people, listening and jobs, plus service health. */
export function AdminOverviewPage() {
  const user = useCurrentUser();
  const canManage = hasPermission(user, "system.manage");
  const overview = useQuery({
    queryKey: queryKeys.adminOverview,
    queryFn: adminApi.overview,
    refetchInterval: 30_000,
    refetchIntervalInBackground: false,
  });
  const status = useSystemStatus({ refresh: true });
  const d = overview.data;
  const scan = d?.jobs.last_scan;

  return (
    <div className="grid min-w-0 grid-cols-1 gap-6">
      <PageIntro
        title="Overview"
        description={d ? `Sonara ${d.version} · updated ${formatRelativeTime(d.generated_at)}. Refreshes every 30 seconds while this tab is visible.` : "How this server is doing."}
        actions={
          <div className="flex flex-wrap gap-2">
            <Button
              variant="outline"
              size="sm"
              onClick={() => {
                void overview.refetch();
                void status.refetch();
              }}
              disabled={overview.isFetching}
            >
              <RotateCw className={overview.isFetching ? "animate-spin" : undefined} aria-hidden /> Refresh
            </Button>
            {canManage && (
              <Button asChild variant="outline" size="sm">
                <a href={adminApi.configExportUrl} download data-testid="config-export">
                  <Download aria-hidden /> Export configuration
                </a>
              </Button>
            )}
          </div>
        }
      />
      {overview.isPending ? (
        <div className="grid grid-cols-2 gap-3 md:grid-cols-3 2xl:grid-cols-6" aria-hidden>
          {Array.from({ length: 12 }, (_, i) => (
            <Skeleton key={i} className="h-24 rounded-2xl" />
          ))}
        </div>
      ) : overview.isError && !d ? (
        <ErrorState error={overview.error} title="Couldn’t load the overview" onRetry={() => void overview.refetch()} />
      ) : (
        d && (
          <>
            <Problems data={d} />
            <Group title="Library">
              <Tile label="Tracks" value={formatTileCount(d.library.tracks)} testId="overview-tracks" />
              <Tile label="Missing files" value={formatTileCount(d.library.missing_tracks)} href={d.library.missing_tracks > 0 ? "/settings/library" : undefined} linkLabel="Library folders" />
              <Tile label="Albums" value={formatTileCount(d.library.albums)} />
              <Tile label="Artists" value={formatTileCount(d.library.artists)} />
              <Tile label="Playlists" value={formatTileCount(d.library.playlists)} />
              <Tile label="Storage used" value={formatStorage(d.library.audio_bytes)} detail={`${formatTileCount(d.library.audio_files)} audio files`} testId="overview-storage" />
            </Group>
            <Group title="People and listening">
              <Tile label="Users" value={formatTileCount(d.people.users)} detail={`${ofTotal(d.people.active_users, d.people.users)} active`} testId="overview-users" />
              <Tile label="Signed in, last 24 h" value={formatTileCount(d.people.signed_in_last_24h)} />
              <Tile label="With a session" value={formatTileCount(d.people.with_sessions)} />
              <Tile label="Devices online" value={formatTileCount(d.playback.devices_online)} />
              <Tile label="Users online" value={formatTileCount(d.playback.users_online)} />
              <Tile label="Playing now" value={formatTileCount(d.playback.playing_now)} />
            </Group>
            <Group title="Jobs">
              <Tile label="Downloads queued" value={formatTileCount(d.jobs.downloads.queued)} detail={`${formatTileCount(d.jobs.downloads.running)} running`} href="/downloads" linkLabel="Downloads" />
              <Tile
                label="Awaiting approval"
                value={formatTileCount(d.jobs.downloads.awaiting_approval)}
                href={d.jobs.downloads.awaiting_approval > 0 ? "/downloads?filter=approval" : undefined}
                linkLabel="Review approvals"
              />
              <Tile label="Failed downloads, 7 days" value={formatTileCount(d.jobs.downloads.failed_last_7_days)} />
              <Tile label="Active imports" value={formatTileCount(d.jobs.imports_active)} href="/imports" linkLabel="Imports" />
              <Tile
                label="Last scan"
                value={scan ? <Badge variant={scan.state === "failed" ? "destructive" : "secondary"}>{scan.state}</Badge> : "Never"}
                detail={scan ? `${scan.kind} · ${formatRelativeTime(scan.finished_at ?? scan.created_at)} · +${scan.files_added} / −${scan.files_missing}${scan.errors ? ` · ${scan.errors} errors` : ""}` : undefined}
                href="/settings/library"
                linkLabel="Scan controls"
              />
              <Tile label="Failing subscriptions" value={formatTileCount(d.jobs.failing_subscriptions)} />
            </Group>
            {d.jobs.recent_imports.length > 0 && (
              <SettingsSection title="Recent imports" description="The last 7 days.">
                <ul className="grid gap-1.5 text-sm">
                  {d.jobs.recent_imports.map((imp) => (
                    <li key={imp.id} className="flex min-w-0 flex-wrap items-center gap-2">
                      <Link href={`/imports/${imp.id}`} className="min-w-0 truncate font-medium underline-offset-4 hover:underline">
                        {imp.name}
                      </Link>
                      <Badge variant="secondary">{imp.state}</Badge>
                      <span className="text-xs text-muted-foreground">
                        {imp.matched} of {imp.total} matched{imp.finished_at ? ` · ${formatDateTime(imp.finished_at)}` : ""}
                      </span>
                    </li>
                  ))}
                </ul>
              </SettingsSection>
            )}
          </>
        )
      )}
      {status.data && (
        <div className="grid min-w-0 gap-6 lg:grid-cols-2">
          <SettingsSection title="Services" description="Details on the System status page.">
            <ServiceList services={status.data.services} compact />
          </SettingsSection>
          <SettingsSection title="Disk space">
            <StorageList storage={status.data.storage} />
          </SettingsSection>
        </div>
      )}
    </div>
  );
}
