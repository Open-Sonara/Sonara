"use client";

import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { useSyncExternalStore } from "react";
import { ArrowRight, FolderOpen, FolderPlus, Palette, ScanSearch, UserPlus } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { RootHealthSummary, rootHealthProblem } from "@/components/settings/root-health";
import { SystemHealthCard } from "@/components/settings/system-status";
import { libraryApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { greetingForHour } from "@/lib/utils/format";

function subscribeMinute(onChange: () => void) {
  const id = window.setInterval(onChange, 60_000);
  return () => window.clearInterval(id);
}

function useHour(): number | null {
  return useSyncExternalStore(subscribeMinute, () => new Date().getHours(), () => null);
}

function LibraryRootsPanel({ canManage }: { canManage: boolean }) {
  const roots = useQuery({ queryKey: queryKeys.libraryRoots, queryFn: libraryApi.roots });
  return (
    <section aria-labelledby="home-roots" className="grid gap-4 rounded-2xl border bg-card p-5">
      <div className="flex items-center justify-between gap-3">
        <h2 id="home-roots" className="text-sm font-semibold">
          Library folders
        </h2>
        {canManage && (
          <Link
            href="/settings/library"
            className="inline-flex items-center gap-1 rounded text-xs font-medium text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
          >
            Manage <ArrowRight className="size-3.5" aria-hidden />
          </Link>
        )}
      </div>
      {roots.isPending ? (
        <div className="grid gap-2" aria-hidden>
          <Skeleton className="h-16" />
          <Skeleton className="h-16" />
        </div>
      ) : roots.isError ? (
        <ErrorState error={roots.error} title="Couldn’t load library folders" onRetry={() => void roots.refetch()} />
      ) : roots.data.items.length === 0 ? (
        <div className="grid gap-3 rounded-xl border border-dashed p-4">
          <p className="text-sm text-muted-foreground">
            No library folders are configured yet, so Sonara doesn’t know where your music lives.
          </p>
          {canManage ? (
            <Button asChild variant="outline" className="justify-self-start">
              <Link href="/settings/library">
                <FolderPlus aria-hidden /> Add a library folder
              </Link>
            </Button>
          ) : (
            <p className="text-sm text-muted-foreground">An administrator can add one in Settings.</p>
          )}
        </div>
      ) : (
        <ul className="grid gap-2">
          {roots.data.items.map((root) => {
            const problem = rootHealthProblem(root.health);
            return (
              <li key={root.id} className="grid gap-1.5 rounded-xl border bg-background/40 p-3">
                <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                  <FolderOpen className="size-4 text-muted-foreground" aria-hidden />
                  <span className="text-sm font-medium">{root.name}</span>
                  <span className="truncate font-mono text-xs text-muted-foreground">{root.path}</span>
                  {!root.enabled && <span className="text-xs text-muted-foreground">· disabled</span>}
                </div>
                <RootHealthSummary health={root.health} readOnly={root.read_only} />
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
  const canViewLibrary = hasPermission(user, "library.view");
  const canManageLibrary = hasPermission(user, "library.manage");
  const canViewSystem = hasPermission(user, "system.view");
  const canManageUsers = hasPermission(user, "users.manage");

  return (
    <div className="grid gap-8 animate-fade-in">
      <header className="grid gap-2 pt-4 md:pt-8">
        <h1 className="text-3xl font-semibold tracking-[-0.03em] text-balance md:text-4xl">
          {hour === null ? "Welcome" : greetingForHour(hour)}, {name}
        </h1>
        <p className="max-w-2xl text-sm text-muted-foreground text-pretty md:text-base">
          Here’s what’s configured on this server so far.
        </p>
      </header>

      <section aria-labelledby="home-next" className="grid gap-4 rounded-2xl border bg-card p-5 md:p-6">
        <div className="flex items-start gap-3">
          <span className="grid size-9 shrink-0 place-items-center rounded-lg bg-brand/15 text-brand-text">
            <ScanSearch className="size-[1.1rem]" aria-hidden />
          </span>
          <div className="grid gap-1">
            <h2 id="home-next" className="text-base font-semibold">
              Library scanning and browsing arrive in Phase 2
            </h2>
            <p className="text-sm text-muted-foreground text-pretty">
              This build covers setup, accounts and administration. Sonara knows which folders hold your music but
              hasn’t indexed them yet, so there are no tracks, albums or artists to show or play.
            </p>
          </div>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button asChild variant="outline" size="sm">
            <Link href="/settings/appearance">
              <Palette aria-hidden /> Personalise appearance
            </Link>
          </Button>
          {canManageUsers && (
            <Button asChild variant="outline" size="sm">
              <Link href="/settings/invites">
                <UserPlus aria-hidden /> Invite someone
              </Link>
            </Button>
          )}
        </div>
      </section>

      <div className="grid gap-6 lg:grid-cols-2">
        {canViewLibrary && <LibraryRootsPanel canManage={canManageLibrary} />}
        {canViewSystem && <SystemHealthCard />}
      </div>
    </div>
  );
}
