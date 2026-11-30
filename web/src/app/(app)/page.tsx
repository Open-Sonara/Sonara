"use client";

import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { useSyncExternalStore } from "react";
import { AlertTriangle, ArrowRight, Disc3, FolderOpen, FolderPlus } from "lucide-react";
import { ACTIVE_SCAN_STATES, ScanAllButtons, useScans } from "@/components/library/scan-controls";
import { HomeShelves } from "@/components/discovery/recommendations";
import { ManagementCards, RecentCollections } from "@/components/workspace/home-emphasis";
import { ModuleDashboardCards, ModuleHomePage, useModuleHome } from "@/components/modules/extension-surfaces";
import { ModuleSlot } from "@/components/modules/slots";
import { useLayout } from "@/lib/workspace/use-workspace";
import { RootHealthSummary, RootStorageSummary, rootHealthProblem } from "@/components/settings/root-health";
import { SystemHealthCard } from "@/components/settings/system-status";
import { Button } from "@/components/ui/button";
import { PathText } from "@/components/ui/path-text";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { libraryApi, scansApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import type { LibraryStats } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { formatLongDuration } from "@/lib/library/track-mapping";
import { formatBytes, greetingForHour } from "@/lib/utils/format";
import { isRemoteRoot } from "@/lib/storage/location-display";

function subscribeMinute(onChange: () => void) {
  const id = window.setInterval(onChange, 60_000);
  return () => window.clearInterval(id);
}

function useHour(): number | null {
  return useSyncExternalStore(subscribeMinute, () => new Date().getHours(), () => null);
}

function StatsStrip({ stats }: { stats: LibraryStats }) {
  const items = [
    { label: "Tracks", value: stats.tracks.toLocaleString() },
    { label: "Albums", value: stats.albums.toLocaleString() },
    { label: "Artists", value: stats.artists.toLocaleString() },
    { label: "Listening time", value: formatLongDuration(stats.duration_ms) },
    { label: "On disk", value: formatBytes(stats.size_bytes) },
  ];
  return (
    <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-2xl border bg-border sm:grid-cols-3 lg:grid-cols-5" data-testid="library-stats">
      {items.map((item) => (
        <div key={item.label} className="grid min-w-0 gap-0.5 bg-card px-4 py-3">
          <dt className="text-xs text-muted-foreground">{item.label}</dt>
          <dd className="truncate text-xl font-semibold tabular-nums tracking-tight">{item.value}</dd>
        </div>
      ))}
    </dl>
  );
}

function EmptyLibraryPanel({ canManage }: { canManage: boolean }) {
  const user = useCurrentUser();
  const canScan = hasPermission(user, "library.scan");
  const scans = useScans(canScan);
  const roots = useQuery({ queryKey: queryKeys.libraryRoots, queryFn: libraryApi.roots });
  const running = scans.data?.items.find((s) => ACTIVE_SCAN_STATES.has(s.state));
  const rootCount = roots.data?.items.length ?? 0;
  return (
    <section aria-labelledby="empty-library" className="grid gap-4 rounded-2xl border bg-card p-5 md:p-6">
      <div className="flex items-start gap-3">
        <span className="grid size-9 shrink-0 place-items-center rounded-lg bg-brand/15 text-brand-text">
          <Disc3 className="size-[1.1rem]" aria-hidden />
        </span>
        <div className="grid min-w-0 gap-1">
          <h2 id="empty-library" className="text-base font-semibold">
            {running ? "Scanning your library…" : "Your library is empty"}
          </h2>
          <p className="text-sm text-muted-foreground text-pretty">
            {running
              ? `${running.files_seen.toLocaleString()} files checked so far. Albums and artists appear here as soon as the scan finishes.`
              : roots.isPending
                ? "Checking your library folders…"
                : rootCount === 0
                  ? "No library folders are configured, so there’s nothing to scan yet."
                  : `${rootCount} library folder${rootCount === 1 ? " is" : "s are"} configured but no playable music has been found. Run a scan after adding files.`}
          </p>
        </div>
      </div>
      <div className="flex flex-wrap gap-2">
        {rootCount > 0 && <ScanAllButtons size="sm" />}
        {canManage && (
          <Button asChild variant="outline" size="sm">
            <Link href="/settings/library">
              <FolderPlus aria-hidden /> {rootCount === 0 ? "Add a library folder" : "Manage library folders"}
            </Link>
          </Button>
        )}
      </div>
    </section>
  );
}

function LibraryFoldersCard() {
  const roots = useQuery({ queryKey: queryKeys.libraryRoots, queryFn: libraryApi.roots });
  return (
    <section aria-labelledby="home-roots" className="grid min-w-0 gap-4 rounded-2xl border bg-card p-5" data-testid="home-library-folders">
      <div className="flex items-center justify-between gap-3">
        <h2 id="home-roots" className="text-sm font-semibold">
          Library folders
        </h2>
        <Link href="/settings/library" className="inline-flex items-center gap-1 rounded text-xs font-medium text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring">
          Manage <ArrowRight className="size-3.5" aria-hidden />
        </Link>
      </div>
      {roots.isPending ? (
        <Skeleton className="h-16" />
      ) : roots.isError ? (
        <ErrorState error={roots.error} title="Couldn’t load library folders" onRetry={() => void roots.refetch()} />
      ) : roots.data.items.length === 0 ? (
        <p className="text-sm text-muted-foreground">No library folders yet.</p>
      ) : (
        <ul className="grid min-w-0 gap-2">
          {roots.data.items.map((root) => {
            const remote = isRemoteRoot(root);
            const problem = remote ? null : rootHealthProblem(root.health);
            return (
              <li key={root.id} className="grid min-w-0 gap-1.5 rounded-xl border bg-background/40 p-3">
                <div className="flex min-w-0 items-center gap-2">
                  <FolderOpen className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                  <span className="truncate text-sm font-medium">{root.name}</span>
                  {!root.enabled && <span className="shrink-0 text-xs text-muted-foreground">· disabled</span>}
                </div>
                {remote ? <RootStorageSummary root={root} /> : <PathText path={root.path} />}
                {!remote && <RootHealthSummary health={root.health} readOnly={root.read_only} />}
                {problem && <p className="text-xs text-destructive">{problem}</p>}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

export default function HomePage() {
  const user = useCurrentUser();
  const hour = useHour();
  const name = user.display_name || user.username;
  const canView = hasPermission(user, "library.view");
  const canStream = hasPermission(user, "library.stream");
  const canManage = hasPermission(user, "library.manage");
  const canViewSystem = hasPermission(user, "system.view");

  const stats = useQuery({ queryKey: queryKeys.libraryStats, queryFn: scansApi.stats, enabled: canView });
  // Settings → Sidebar and layout: what Home leads with (Phase 26: or a module page, `module:<id>:<item>`).
  const emphasis = useLayout().layout.home;
  const moduleHome = useModuleHome(emphasis);
  const hasMusic = (stats.data?.tracks ?? 0) > 0;

  if (moduleHome.page) return <ModuleHomePage module={moduleHome.page.module} item={moduleHome.page.item} />;

  return (
    <div className="grid min-w-0 grid-cols-1 gap-8 animate-fade-in">
      <header className="grid min-w-0 gap-2 pt-4 md:pt-8" data-page-header>
        <h1 className="text-3xl font-semibold tracking-[-0.03em] text-balance md:text-4xl">
          {hour === null ? "Welcome" : greetingForHour(hour)}, {name}
        </h1>
        {moduleHome.missing && (
          <p className="text-sm text-muted-foreground" role="status" data-testid="module-home-missing">
            Your Home page comes from a module that isn’t available right now, so this is the usual Home.
          </p>
        )}
      </header>
      <ModuleSlot slot="home.top" />

      {!canView ? (
        <p className="text-sm text-muted-foreground">Your account can’t browse the library. Ask an administrator if that’s unexpected.</p>
      ) : stats.isPending ? (
        <Skeleton className="h-20 rounded-2xl" />
      ) : stats.isError ? (
        <ErrorState error={stats.error} title="Couldn’t load your library" onRetry={() => void stats.refetch()} />
      ) : !hasMusic ? (
        <EmptyLibraryPanel canManage={canManage} />
      ) : (
        <>
          {emphasis === "management" && <ManagementCards />}
          {emphasis === "management" && <ModuleDashboardCards />}
          {/* Quick access to what you played lately (rounded tiles), first unless Home leads with discovery. */}
          {canStream && emphasis !== "discovery" && <RecentCollections />}
          {canStream ? (
            <HomeShelves />
          ) : (
            <p className="text-sm text-muted-foreground">Recommendations need permission to play music.</p>
          )}
          {canStream && emphasis === "discovery" && <RecentCollections />}
          <StatsStrip stats={stats.data} />
          {(stats.data.missing_files > 0 || stats.data.unreadable_files > 0) && (
            <div className="flex items-start gap-2.5 rounded-xl border border-warning/40 bg-warning/10 p-3 text-sm">
              <AlertTriangle className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden />
              <p>
                {stats.data.missing_files > 0 && `${stats.data.missing_files} file${stats.data.missing_files === 1 ? " is" : "s are"} missing from disk. `}
                {stats.data.unreadable_files > 0 && `${stats.data.unreadable_files} file${stats.data.unreadable_files === 1 ? " couldn’t" : "s couldn’t"} be read. `}
                {canManage && (
                  <Link href="/settings/library" className="font-medium underline-offset-4 hover:underline">
                    See scan details
                  </Link>
                )}
              </p>
            </div>
          )}
        </>
      )}

      <ModuleSlot slot="home.bottom" />

      {(canManage || canViewSystem) && (
        <div className="grid min-w-0 grid-cols-1 gap-6 lg:grid-cols-2">
          {canManage && <LibraryFoldersCard />}
          {canViewSystem && <SystemHealthCard />}
        </div>
      )}
    </div>
  );
}
