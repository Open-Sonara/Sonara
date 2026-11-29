"use client";

import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { Import, Plus, Rss } from "lucide-react";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { ImportStateBadge, MatchBar } from "@/components/imports/import-badges";
import { LinkImport } from "@/components/imports/link-import";
import { ModuleImportProviders } from "@/components/modules/extension-surfaces";
import { NewImportDialog } from "@/components/imports/new-import-dialog";
import { PageHeader } from "@/components/layout/page-header";
import { RequirePermission } from "@/components/settings/settings-nav";
import { SubscriptionsPanel } from "@/components/subscriptions/subscriptions-panel";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { importsApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import type { PlaylistImport } from "@/lib/api/types";
import { isImportActive, sourceLabel } from "@/lib/imports/match-explain";
import { formatRelativeTime } from "@/lib/utils/format";

function ImportRow({ item }: { item: PlaylistImport }) {
  return (
    <li className="relative grid min-w-0 gap-2 p-4" data-testid="import-row">
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <Link
          href={`/imports/${item.id}`}
          className="min-w-0 truncate rounded-sm font-medium outline-none after:absolute after:inset-0 after:content-[''] hover:underline focus-visible:ring-2 focus-visible:ring-ring"
        >
          {item.name}
        </Link>
        <ImportStateBadge state={item.state} />
      </div>
      <p className="truncate text-xs text-muted-foreground">
        {sourceLabel(item.source_type)}
        {item.source_ref ? ` · ${item.source_ref}` : ""} · {formatRelativeTime(item.created_at)}
      </p>
      <MatchBar item={item} />
      <p className="text-xs tabular-nums text-muted-foreground">
        {item.matched.toLocaleString()} of {item.total.toLocaleString()} in your library
        {item.review > 0 && ` · ${item.review.toLocaleString()} to review`}
        {item.unmatched > 0 && ` · ${item.unmatched.toLocaleString()} not found`}
      </p>
    </li>
  );
}

function ImportsList() {
  const [creating, setCreating] = useState(false);
  const imports = useQuery({
    queryKey: queryKeys.imports,
    queryFn: importsApi.list,
    refetchInterval: (q) => (q.state.data?.items.some((i) => isImportActive(i.state)) ? 2000 : false),
  });
  const items = imports.data ? [...imports.data.items].sort((a, b) => b.created_at.localeCompare(a.created_at)) : [];
  return (
    <div className="grid min-w-0 gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="max-w-2xl text-sm text-muted-foreground">
          Start from a Spotify export, a CSV or M3U file, a pasted list, or a YouTube or Spotify playlist. You choose whether Sonara looks for or downloads
          the tracks you don’t have.
        </p>
        <Button onClick={() => setCreating(true)}>
          <Plus aria-hidden /> New import
        </Button>
      </div>
      {imports.isPending ? (
        <ListSkeleton rows={3} />
      ) : imports.isError ? (
        <ErrorState error={imports.error} title="Couldn’t load imports" onRetry={() => void imports.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState
          icon={Import}
          title="No imports yet"
          description="An import shows which of a playlist’s tracks you already have. You check the uncertain matches, then save it as a Sonara playlist."
          action={
            <Button onClick={() => setCreating(true)}>
              <Plus aria-hidden /> New import
            </Button>
          }
        />
      ) : (
        <ul className="divide-y rounded-2xl border bg-card" aria-label="Imports">
          {items.map((item) => (
            <ImportRow key={item.id} item={item} />
          ))}
        </ul>
      )}
      <NewImportDialog open={creating} onOpenChange={setCreating} />
    </div>
  );
}

const TABS = ["imports", "subscriptions"] as const;
type Tab = (typeof TABS)[number];

function ImportsArea() {
  const params = useSearchParams();
  const router = useRouter();
  const requested = params.get("tab");
  const tab: Tab = TABS.includes(requested as Tab) ? (requested as Tab) : "imports";
  return (
    <div className="grid min-w-0 gap-4 pt-4">
      <PageHeader title="Imports" description="Bring playlists from other services and files into Sonara, once or on a schedule." className="pb-2" />
      <LinkImport />
      <ModuleImportProviders />
      <Tabs value={tab} onValueChange={(v) => router.replace(v === "imports" ? "/imports" : `/imports?tab=${v}`, { scroll: false })} className="min-w-0 gap-5">
        <TabsList className="grid h-auto w-full gap-1.5 p-1.5 group-data-horizontal/tabs:h-auto sm:grid-cols-2" aria-label="Kind of import">
          <TabsTrigger value="imports" className="h-auto items-start justify-start gap-3 rounded-lg px-3 py-2.5 text-left whitespace-normal" data-testid="tab-imports">
            <Import aria-hidden className="mt-0.5" />
            <span className="grid gap-0.5">
              <span>Import once</span>
              <span className="text-xs font-normal text-muted-foreground">
                Copies a playlist as it is today. Later changes to the original aren’t followed.
              </span>
            </span>
          </TabsTrigger>
          <TabsTrigger value="subscriptions" className="h-auto items-start justify-start gap-3 rounded-lg px-3 py-2.5 text-left whitespace-normal" data-testid="tab-subscriptions">
            <Rss aria-hidden className="mt-0.5" />
            <span className="grid gap-0.5">
              <span>Subscriptions</span>
              <span className="text-xs font-normal text-muted-foreground">
                Keeps following a playlist, channel or feed, and adds what’s new on a schedule.
              </span>
            </span>
          </TabsTrigger>
        </TabsList>
        <TabsContent value="imports" className="min-w-0">
          <ImportsList />
        </TabsContent>
        <TabsContent value="subscriptions" className="min-w-0">
          <SubscriptionsPanel />
        </TabsContent>
      </Tabs>
    </div>
  );
}

export default function ImportsPage() {
  return (
    <RequirePermission permission="imports.create">
      <Suspense fallback={null}>
        <ImportsArea />
      </Suspense>
    </RequirePermission>
  );
}
