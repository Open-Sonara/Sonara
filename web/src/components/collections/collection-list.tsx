"use client";

import { keepPreviousData, useInfiniteQuery } from "@tanstack/react-query";
import { LibraryBig, Plus, Search } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Input } from "@/components/ui/input";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ToneBadge } from "@/components/ui/tone-badge";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { collectionKeys, collectionsApi } from "@/lib/collections/api";
import { canManageCollections, completionText, countsText, kindLabel, SCOPE_LABELS, STATE_LABELS } from "@/lib/collections/labels";
import type { Collection, CollectionListScope, CollectionStateFilter } from "@/lib/collections/types";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { CollectionFormDialog } from "./collection-form-dialog";

export const LIST_TABS = ["mine", "shared", "system"] as const;
export type ListTab = (typeof LIST_TABS)[number];
const TAB_LABELS: Record<ListTab, string> = { mine: "Mine", shared: "Shared with me", system: "For everyone" };
const STATE_OPTIONS: { value: CollectionStateFilter; label: string }[] = [
  { value: "current", label: "Active and paused" },
  { value: "archived", label: "Archived" },
];

export function parseTab(value: string | null): ListTab {
  return (LIST_TABS as readonly string[]).includes(value ?? "") ? (value as ListTab) : "mine";
}

function CollectionRow({ collection, showOwner }: { collection: Collection; showOwner: boolean }) {
  return (
    <li className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 px-4 py-3" data-testid="collection-row">
      <div className="grid min-w-0 gap-0.5">
        <Link href={`/collections/${collection.id}`} className="truncate font-medium underline-offset-4 hover:underline focus-visible:underline">
          {collection.name}
        </Link>
        <p className="text-xs text-muted-foreground">
          {kindLabel(collection.kind)}
          {showOwner && collection.owner_name ? ` · ${collection.owner_name}` : ""}
          {" · "}
          {countsText(collection.stats)}
        </p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {collection.scope !== "personal" && <ToneBadge tone="neutral">{SCOPE_LABELS[collection.scope]}</ToneBadge>}
        {collection.state !== "active" && <ToneBadge tone={collection.state === "paused" ? "warning" : "neutral"}>{STATE_LABELS[collection.state]}</ToneBadge>}
        <span className="text-sm tabular-nums text-muted-foreground" data-testid="collection-completion">
          {completionText(collection.stats)}
        </span>
      </div>
    </li>
  );
}

function NoCollections({ tab, query, archived, action }: { tab: ListTab; query: string; archived: boolean; action?: React.ReactNode }) {
  if (query) return <EmptyState icon={Search} title={`No collections match “${query}”`} description="Try another word from the name or description." />;
  if (archived) return <EmptyState icon={LibraryBig} title="No archived collections" description="Archived collections stop monitoring and wait here until you restore them." />;
  if (tab === "shared") return <EmptyState icon={LibraryBig} title="Nothing shared with you yet" description="Collections other people share with you show here." />;
  if (tab === "system") return <EmptyState icon={LibraryBig} title="No collections for everyone yet" description="People who manage collections can make collections everyone on this server sees." action={action} />;
  return (
    <EmptyState
      icon={LibraryBig}
      title="Start a collection"
      description="A collection lists recordings you want to have: an album you’re completing, a set of covers, a list you keep. Sonara shows what you own and what’s missing. It never moves, copies or deletes music."
      action={action}
    />
  );
}

/** `/collections/mine`: your collections, the ones shared with you, and the ones for everyone. */
export function CollectionList() {
  const user = useCurrentUser();
  const params = useSearchParams();
  const router = useRouter();
  const tab = parseTab(params.get("tab"));
  const [query, setQuery] = useState("");
  const [state, setState] = useState<CollectionStateFilter>("current");
  const [creating, setCreating] = useState(false);
  const q = useDebouncedValue(query.trim(), 300);
  const scope: CollectionListScope = tab === "mine" ? "mine" : tab;
  const listParams = { scope, state, q, sort: "name" as const, limit: 50 };
  const list = useInfiniteQuery({
    queryKey: collectionKeys.list(listParams),
    queryFn: ({ pageParam }) => collectionsApi.list({ ...listParams, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    placeholderData: keepPreviousData,
  });
  // "Shared with me" lists other people's collections (your own shared ones stay under Mine).
  const items = (list.data?.pages.flatMap((p) => p.items) ?? []).filter((c) => tab !== "shared" || c.owner_id !== user.id);
  const canCreate = tab === "mine" || (tab === "system" && canManageCollections(user));
  const createButton = canCreate ? (
    <Button onClick={() => setCreating(true)} data-testid="collection-new">
      <Plus aria-hidden /> {tab === "system" ? "New collection for everyone" : "New collection"}
    </Button>
  ) : undefined;

  return (
    <Tabs value={tab} onValueChange={(v) => router.replace(v === "mine" ? "/collections/mine" : `/collections/mine?tab=${v}`, { scroll: false })} className="grid min-w-0 gap-4" data-testid="collections-page">
      <h2 className="sr-only">My collections</h2>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <TabsList aria-label="Whose collections">
          {LIST_TABS.map((t) => (
            <TabsTrigger key={t} value={t} data-testid={`collections-tab-${t}`}>
              {TAB_LABELS[t]}
            </TabsTrigger>
          ))}
        </TabsList>
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative">
            <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
            <Input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search collections" aria-label="Search collections" className="w-56 pl-8" type="search" />
          </div>
          <Select value={state} onValueChange={(v) => setState(v as CollectionStateFilter)}>
            {/* The name starts with the visible value (WCAG 2.5.3, label in name). */}
            <SelectTrigger className="w-48" aria-label={`${STATE_OPTIONS.find((o) => o.value === state)?.label ?? ""}: which collections to show`} data-testid="collections-state">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {STATE_OPTIONS.map((o) => (
                <SelectItem key={o.value} value={o.value}>
                  {o.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          {createButton}
        </div>
      </div>
      <TabsContent value={tab} className="min-w-0 text-base">
        {list.isPending ? (
          <ListSkeleton rows={4} />
        ) : list.isError ? (
          <ErrorState error={list.error} title="Couldn’t load collections" onRetry={() => void list.refetch()} />
        ) : items.length === 0 ? (
          <NoCollections tab={tab} query={q} archived={state === "archived"} action={createButton} />
        ) : (
          <div className="grid gap-3">
            <ul className="divide-y rounded-2xl border bg-card" aria-label={`${TAB_LABELS[tab]} collections`} data-testid="collection-list">
              {items.map((c) => (
                <CollectionRow key={c.id} collection={c} showOwner={tab !== "mine"} />
              ))}
            </ul>
            {list.hasNextPage && (
              <Button variant="outline" className="justify-self-center" onClick={() => void list.fetchNextPage()} disabled={list.isFetchingNextPage}>
                {list.isFetchingNextPage ? "Loading…" : "Show more"}
              </Button>
            )}
          </div>
        )}
      </TabsContent>
      <CollectionFormDialog open={creating} onOpenChange={setCreating} system={tab === "system"} onSaved={(c) => router.push(`/collections/${c.id}`)} />
    </Tabs>
  );
}
