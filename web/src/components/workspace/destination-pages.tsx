"use client";

import { useQuery } from "@tanstack/react-query";
import { ChevronRight, LayoutTemplate, Pin, Workflow, type LucideIcon } from "lucide-react";
import Link from "next/link";
import { toast } from "sonner";
import { useQueryClient } from "@tanstack/react-query";
import { PageHeader } from "@/components/layout/page-header";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { duplicatesApi, inboxApi, recognitionApi, videosApi, workspaceApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import type { Destination } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { LIBRARY_KEY } from "@/lib/workspace/use-workspace";
import { routableDestinations } from "@/lib/workspace/workspace";
import { canSeeFlow } from "@/lib/flow/flow-access";
import { ModuleDashboardCards } from "@/components/modules/extension-surfaces";

const DESTINATIONS_KEY = ["me", "library", "destinations"] as const;

/** Live counts where existing APIs give them cheaply (only for what the user may see). */
function useManagementCounts(): Record<string, number | undefined> {
  const user = useCurrentUser();
  const manage = hasPermission(user, "library.manage");
  const edit = hasPermission(user, "metadata.edit");
  const dup = useQuery({ queryKey: ["duplicates", "open", "counts"], queryFn: () => duplicatesApi.list({ status: "open", limit: 1 }), enabled: manage, staleTime: 60_000 });
  const inbox = useQuery({ queryKey: ["inbox", "status"], queryFn: inboxApi.status, enabled: manage, staleTime: 60_000 });
  const rec = useQuery({ queryKey: ["recognition", "summary"], queryFn: recognitionApi.summary, enabled: edit, staleTime: 60_000 });
  const vid = useQuery({ queryKey: ["videos", "summary"], queryFn: videosApi.summary, enabled: edit, staleTime: 60_000 });
  return {
    duplicates: dup.data ? [1, 2, 3].reduce((n, t) => n + (dup.data.tiers[String(t)] ?? 0), 0) : undefined,
    inbox: inbox.data ? inbox.data.pending.ready + inbox.data.pending.waiting : undefined,
    quarantine: inbox.data?.quarantined,
    recognition: rec.data?.needs_review,
    "video-review": vid.data?.suggestions,
  };
}

const COUNT_LABELS: Record<string, string> = { duplicates: "open", inbox: "waiting", quarantine: "files", recognition: "to review", "video-review": "suggestions" };

function DestinationList({ items, counts }: { items: (Destination & { href: string })[]; counts?: Record<string, number | undefined> }) {
  const queryClient = useQueryClient();
  const pin = async (d: Destination) => {
    try {
      await workspaceApi.addItem(d.key);
      toast.success(`“${d.title}” is now a shortcut in Your Library.`);
      void queryClient.invalidateQueries({ queryKey: LIBRARY_KEY });
      void queryClient.invalidateQueries({ queryKey: DESTINATIONS_KEY });
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t add the shortcut."));
    }
  };
  return (
    <ul className="grid gap-2 sm:grid-cols-2" data-testid="destination-list">
      {items.map((d) => {
        const count = counts?.[d.id];
        return (
          <li key={d.id} className="flex min-w-0 items-stretch rounded-2xl border bg-card transition-colors hover:bg-accent/40">
            <Link href={d.href} className="grid min-w-0 flex-1 gap-0.5 rounded-2xl p-4 outline-none focus-visible:ring-2 focus-visible:ring-ring">
              <span className="flex items-center gap-2 font-medium">
                {d.title}
                {count !== undefined && count > 0 && (
                  <span className="rounded-full bg-brand/15 px-2 py-px text-xs text-brand-text">
                    {count.toLocaleString("en-US")} {COUNT_LABELS[d.id] ?? ""}
                  </span>
                )}
              </span>
              {d.description && <span className="text-sm text-muted-foreground text-pretty">{d.description}</span>}
            </Link>
            <div className="flex items-center gap-1 pr-2">
              {d.added ? (
                <span className="px-2 text-xs text-muted-foreground" title="In Your Library">
                  <Pin className="size-4 rotate-45 fill-current" aria-label="Already a shortcut" />
                </span>
              ) : (
                <Button size="icon-sm" variant="ghost" aria-label={`Add ${d.title} to Your Library`} onClick={() => void pin(d)}>
                  <Pin aria-hidden />
                </Button>
              )}
              <ChevronRight className="size-4 text-muted-foreground" aria-hidden />
            </div>
          </li>
        );
      })}
    </ul>
  );
}

/** A page of this app that isn't a server destination (yet), drawn like the destination cards. */
function ExtraPage({ href, title, description, icon: Icon, testId }: { href: string; title: string; description: string; icon: LucideIcon; testId: string }) {
  return (
    <Link href={href} className="flex min-w-0 items-center gap-3 rounded-2xl border bg-card p-4 outline-none transition-colors hover:bg-accent/40 focus-visible:ring-2 focus-visible:ring-ring" data-testid={testId}>
      <Icon className="size-5 shrink-0 text-muted-foreground" aria-hidden />
      <span className="grid min-w-0 flex-1 gap-0.5">
        <span className="font-medium">{title}</span>
        <span className="text-sm text-muted-foreground text-pretty">{description}</span>
      </span>
      <ChevronRight className="size-4 text-muted-foreground" aria-hidden />
    </Link>
  );
}

function DestinationsPage({ group, title, description, testId, counts, children }: { group: string; title: string; description: string; testId: string; counts?: Record<string, number | undefined>; children?: React.ReactNode }) {
  const destinations = useQuery({ queryKey: DESTINATIONS_KEY, queryFn: workspaceApi.destinations });
  const items = routableDestinations(destinations.data?.items ?? [], group);
  return (
    <div className="grid min-w-0 gap-5 pt-4" data-testid={testId}>
      <PageHeader title={title} description={description} className="pb-0" />
      {destinations.isPending ? (
        <Skeleton className="h-48" />
      ) : destinations.isError ? (
        <ErrorState error={destinations.error} title="Couldn’t load the pages" onRetry={() => void destinations.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState title="Nothing here for your account" description="Your role doesn’t include any of these pages." />
      ) : (
        <DestinationList items={items} counts={counts} />
      )}
      {children}
    </div>
  );
}

export function ManagementCenter() {
  const counts = useManagementCounts();
  const user = useCurrentUser();
  // Phase 29: Flow is listed here unless the server already offers it as a destination (then it comes with the others).
  const destinations = useQuery({ queryKey: DESTINATIONS_KEY, queryFn: workspaceApi.destinations });
  const flowDestination = Boolean(destinations.data?.items.some((d) => d.id === "flow"));
  return (
    <DestinationsPage
      group="management"
      title="Music management"
      description="Imports, downloads, watched folders, quarantine, recognition, duplicates and reviews. Pin any of them to Your Library."
      testId="management-center"
      counts={counts}
    >
      <div className="grid gap-2 sm:grid-cols-2">
        <ExtraPage href="/templates" title="Templates" description="Ready-made layouts, smart playlists, widgets, folder templates and Inbox rules from the Sonara registry." icon={LayoutTemplate} testId="templates-entry" />
        {canSeeFlow(user) && !flowDestination && (
          <ExtraPage href="/flow" title="Flow" description="Workflows that act when something happens, on a schedule or when you start them, with their run history and approvals." icon={Workflow} testId="flow-entry" />
        )}
      </div>
      <ModuleDashboardCards />
    </DestinationsPage>
  );
}

// Themes are a server destination (admin-themes) since Phase 26, listed with the others.
export function AdministrationPage() {
  return (
    <DestinationsPage group="administration" title="Administration" description="Users, storage, workers, library configuration, scheduling, logs, backups, security, modules and themes." testId="administration-center" />
  );
}

export { useManagementCounts };
