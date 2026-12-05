"use client";

/**
 * Sonara Watch (Phase 37), WD: `/watch/inbox`, the Discovery Inbox (§53.26): what Watch found for the signed-in person
 * from release changes, labels, searches and feeds, collaborations, music videos, external playlists, the release
 * schedule and Collections' acquisition opportunities and approvals, in one list with filters, bulk actions and a
 * snooze picker. Decisions survive the next scan (the items' keys are stable). A source that can't answer is named;
 * the rest still shows.
 */
import { useInfiniteQuery } from "@tanstack/react-query";
import { Inbox, Search } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useDeferredValue, useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { SelectField } from "@/components/ui/fields";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { commonActions, discoveryKeys, INBOX_ACTION_LABELS, INBOX_KIND_LABELS, INBOX_STATE_LABELS, inboxApi, isDecision, joinLabels, sourceLabel, type InboxParams, type InboxSort, type InboxStateFilter } from "@/lib/watch/discovery";
import { INBOX_KINDS, type InboxKind } from "@/lib/watch/types";
import { InboxItemCard } from "./inbox-item";
import { useInboxActions } from "./use-inbox-actions";

const STATES: InboxStateFilter[] = ["open", "snoozed", "dismissed", "ignored", "done", "all"];
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const PAGE = 50;

export function DiscoveryInboxPage() {
  const router = useRouter();
  const pathname = usePathname();
  const search = useSearchParams();
  const artistParam = search.get("artist_id");
  const artistId = artistParam && UUID_RE.test(artistParam) ? artistParam : undefined;
  const [state, setState] = useState<InboxStateFilter>("open");
  const [kind, setKind] = useState<InboxKind | "all">("all");
  const [sort, setSort] = useState<InboxSort | "default">("default");
  const [text, setText] = useState("");
  const q = useDeferredValue(text.trim());
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set());
  const params: InboxParams = { state, kind: kind === "all" ? undefined : [kind], sort: sort === "default" ? undefined : sort, q: q || undefined, artist_id: artistId, limit: PAGE };
  const list = useInfiniteQuery({
    queryKey: discoveryKeys.inbox(params),
    queryFn: ({ pageParam }) => inboxApi.list({ ...params, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  });
  const { handlers, busy, playlists, bulk, snoozeDialog } = useInboxActions({ onBulkDone: () => setSelected(new Set()) });
  const items = useMemo(() => list.data?.pages.flatMap((p) => p.items) ?? [], [list.data]);
  const first = list.data?.pages[0];
  const counts = first?.counts ?? {};
  const unavailable = first?.unavailable ?? [];
  const chosen = items.filter((i) => selected.has(i.item_key));
  const bulkActions = commonActions(chosen);
  const allChosen = items.length > 0 && chosen.length === items.length;
  const kindOptions = [
    { value: "all" as const, label: "Every kind" },
    ...INBOX_KINDS.filter((k) => (counts[k] ?? 0) > 0 || k === kind).map((k) => ({ value: k, label: `${INBOX_KIND_LABELS[k]}${counts[k] ? ` (${counts[k]})` : ""}` })),
  ];
  const resetSelection = () => setSelected(new Set());
  return (
    <section className="grid min-w-0 gap-4" aria-labelledby="inbox-heading" data-testid="discovery-inbox">
      <div className="grid gap-1">
        <h2 id="inbox-heading" className="text-lg font-semibold">
          Discovery Inbox
        </h2>
        <p className="max-w-3xl text-sm text-pretty text-muted-foreground">
          New releases, announcements, collaborations, music videos and things to approve, found for what you follow and monitor. Dismissed, snoozed and ignored items stay that way when Watch looks again. Why an item is here is shown only to you.
        </p>
      </div>
      {artistId && (
        <p className="flex flex-wrap items-center gap-2 text-sm" data-testid="inbox-artist-filter">
          Showing items about one artist.
          <Button variant="link" size="sm" className="h-auto p-0" onClick={() => router.replace(pathname)}>
            Show everything
          </Button>
        </p>
      )}
      {unavailable.length > 0 && (
        <p className="rounded-lg border border-dashed p-3 text-sm text-muted-foreground" role="note" data-testid="inbox-unavailable">
          Not included right now: {joinLabels(unavailable.map(sourceLabel))}. These parts of Watch aren’t available on this server yet, or couldn’t answer; everything else is shown.
        </p>
      )}
      <Tabs
        value={state}
        onValueChange={(v) => {
          setState(v as InboxStateFilter);
          resetSelection();
        }}
      >
        <div className="-mx-1 overflow-x-auto px-1">
          <TabsList aria-label="Which items">
            {STATES.map((s) => (
              <TabsTrigger key={s} value={s} data-testid={`inbox-state-${s}`}>
                {INBOX_STATE_LABELS[s]}
                {s === "open" && counts.total !== undefined && <span className="ml-1 tabular-nums text-muted-foreground">{counts.total}</span>}
              </TabsTrigger>
            ))}
          </TabsList>
        </div>
        <TabsContent value={state} className="grid min-w-0 gap-4">
          <div className="grid gap-3 sm:grid-cols-[minmax(0,1fr)_12rem_12rem]">
            <div className="grid gap-1.5">
              <Label htmlFor="inbox-search">Search</Label>
              <div className="relative">
                <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
                <Input
                  id="inbox-search"
                  type="search"
                  value={text}
                  onChange={(e) => {
                    setText(e.target.value);
                    resetSelection();
                  }}
                  placeholder="Title or artist"
                  className="pl-8"
                  maxLength={200}
                />
              </div>
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="inbox-kind">Kind</Label>
              <SelectField
                id="inbox-kind"
                value={kind}
                onValueChange={(v) => {
                  setKind(v);
                  resetSelection();
                }}
                options={kindOptions}
              />
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="inbox-sort">Order</Label>
              <SelectField
                id="inbox-sort"
                value={sort}
                onValueChange={setSort}
                options={[
                  { value: "default", label: "Your default" },
                  { value: "chronological", label: "Newest first" },
                  { value: "relevance", label: "Most relevant first" },
                ]}
              />
            </div>
          </div>
          {list.isPending ? (
            <LoadingRegion label="Loading the Discovery Inbox">
              <ListSkeleton rows={4} />
            </LoadingRegion>
          ) : list.isError ? (
            <ErrorState error={list.error} title="Couldn’t load the Discovery Inbox" onRetry={() => void list.refetch()} />
          ) : items.length === 0 ? (
            <EmptyState
              icon={Inbox}
              title={state === "open" ? "Nothing new" : `Nothing ${INBOX_STATE_LABELS[state].toLowerCase()}`}
              description={
                state === "open" ? (
                  <>
                    New releases and other finds about the artists you follow and the things you monitor arrive here. Follow artists from their pages, or see{" "}
                    <Link href="/watch/settings" className="underline underline-offset-4">
                      Watch settings
                    </Link>
                    .
                  </>
                ) : (
                  "Items you set aside show here."
                )
              }
            />
          ) : (
            <>
              <div className="flex flex-wrap items-center gap-2 rounded-lg border bg-muted/30 p-2" data-testid="inbox-bulk">
                <div className="flex items-center gap-2 pr-2">
                  <Checkbox
                    id="inbox-select-all"
                    checked={allChosen ? true : chosen.length > 0 ? "indeterminate" : false}
                    onCheckedChange={(v) => setSelected(v === true ? new Set(items.map((i) => i.item_key)) : new Set())}
                  />
                  <Label htmlFor="inbox-select-all" className="font-normal">
                    {chosen.length ? `${chosen.length} selected` : "Select all shown"}
                  </Label>
                </div>
                {chosen.length > 0 &&
                  (bulkActions.length ? (
                    bulkActions.map((action) => (
                      <Button key={action} size="sm" variant={isDecision(action) ? "ghost" : "outline"} disabled={busy} onClick={() => bulk(chosen.map((c) => c.item_key), action)}>
                        {INBOX_ACTION_LABELS[action]}
                        {action === "snooze" ? "…" : ""}
                      </Button>
                    ))
                  ) : (
                    <span className="text-sm text-muted-foreground">The selected items have no action in common.</span>
                  ))}
              </div>
              <ul className="grid gap-3" aria-label="Discoveries">
                {items.map((item) => (
                  <InboxItemCard
                    key={item.item_key}
                    item={item}
                    selected={selected.has(item.item_key)}
                    onSelect={(on) =>
                      setSelected((prev) => {
                        const next = new Set(prev);
                        if (on) next.add(item.item_key);
                        else next.delete(item.item_key);
                        return next;
                      })
                    }
                    busy={busy}
                    playlists={playlists}
                    handlers={handlers}
                  />
                ))}
              </ul>
              {list.hasNextPage && (
                <Button variant="outline" className="justify-self-center" onClick={() => void list.fetchNextPage()} disabled={list.isFetchingNextPage}>
                  {list.isFetchingNextPage ? "Loading…" : "Show more"}
                </Button>
              )}
            </>
          )}
        </TabsContent>
      </Tabs>
      {snoozeDialog}
    </section>
  );
}
