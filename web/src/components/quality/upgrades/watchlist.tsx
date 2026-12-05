"use client";

/**
 * Sonara Quality (Phase 36), QU: the Quality watchlist (`/quality/watchlist`), the one queue of recordings Sonara
 * looks for a better file of — requested from a recording, temporary fallbacks, collections and workflows — with each
 * entry's searches, backoff and problems, and (for people who manage Quality) today's search budget.
 */
import { useInfiniteQuery, useMutation, useQuery } from "@tanstack/react-query";
import { Eye, Search } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { MONITORING_LABELS, providerName, stoppedLabel, upgradeKeys, upgradesApi, WATCH_REASON_LABELS, WATCH_STATUS_LABELS, type WatchEntry, type WatchStatus } from "@/lib/quality/upgrades";
import { formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import { useRefreshCandidates } from "./candidate-actions";

const TABS: WatchStatus[] = ["active", "satisfied", "stopped", "exhausted"];

/** Start a search now (within the day's budget; it waits for the next day when the budget is spent). */
export function useSearchNow() {
  const refresh = useRefreshCandidates();
  return useMutation({
    mutationFn: (trackId: string) => upgradesApi.search(trackId),
    onSuccess: ({ job }, trackId) => {
      toast.success(job.waiting_for === "budget" ? "Today’s search budget is used up: it searches tomorrow" : "Searching for a better file");
      refresh(trackId);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t start the search.")),
  });
}

function Entry({ entry, onSearch, searching }: { entry: WatchEntry; onSearch: (trackId: string) => void; searching: boolean }) {
  const active = entry.status === "active" || entry.status === "paused";
  return (
    <li className="grid min-w-0 gap-2 rounded-xl border bg-card p-3" data-testid="watch-entry" data-status={entry.status}>
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <ToneBadge tone={entry.status === "active" ? "good" : entry.status === "exhausted" ? "warning" : "neutral"}>{WATCH_STATUS_LABELS[entry.status]}</ToneBadge>
        <ToneBadge tone="neutral">{WATCH_REASON_LABELS[entry.reason]}</ToneBadge>
        {entry.request_only && <ToneBadge tone="neutral">Request only</ToneBadge>}
        {entry.upgrade_available && <ToneBadge tone="good">Upgrade available</ToneBadge>}
      </div>
      <p className="min-w-0 font-medium break-words">
        <Link href={`/tracks/${entry.track_id}`} className="underline-offset-4 hover:underline">
          {entry.track?.title ?? "A recording"}
        </Link>
        {entry.track?.artist && <span className="text-muted-foreground"> · {entry.track.artist}</span>}
      </p>
      <dl className="grid gap-1 text-sm sm:grid-cols-[auto_1fr] sm:gap-x-3">
        <dt className="text-muted-foreground">Monitoring</dt>
        <dd>{MONITORING_LABELS[entry.monitoring]}</dd>
        <dt className="text-muted-foreground">Searches</dt>
        <dd>
          {entry.attempts === 0 ? "Not searched yet" : `${entry.attempts} so far, last ${formatRelativeTime(entry.last_searched_at)}`}
          {entry.empty_searches > 1 && ` · ${entry.empty_searches} found nothing new in a row`}
        </dd>
        {active && entry.next_search_at && (
          <>
            <dt className="text-muted-foreground">Next search</dt>
            <dd>{formatDateTime(entry.next_search_at)}</dd>
          </>
        )}
        {entry.stopped_reason && (
          <>
            <dt className="text-muted-foreground">Ended</dt>
            <dd>{stoppedLabel(entry.stopped_reason)}</dd>
          </>
        )}
      </dl>
      {entry.request_only && active && <p className="text-sm text-muted-foreground">A request: Sonara searches and lists what it finds, and someone who may download decides.</p>}
      {entry.deferred_reason === "budget" && <p className="text-sm text-muted-foreground">An automatic upgrade waits for room in the automatic-download limits.</p>}
      {entry.failure && (
        <p className="text-sm text-[color-mix(in_oklab,var(--warning)_80%,black)] dark:text-warning" role="status">
          The last search couldn’t reach {Object.keys(entry.failure.providers ?? {}).map((p) => providerName(p)).join(", ") || "any source"}; Sonara looks again later.
        </p>
      )}
      {active && (
        <div className="flex flex-wrap gap-1.5">
          <Button size="sm" variant="outline" disabled={searching} onClick={() => onSearch(entry.track_id)}>
            <Search aria-hidden /> Search now
          </Button>
        </div>
      )}
    </li>
  );
}

function Budget() {
  const budget = useQuery({ queryKey: upgradeKeys.budget, queryFn: () => upgradesApi.budget() });
  if (!budget.data) return null;
  const b = budget.data;
  const blocked = Object.entries(b.per_provider).filter(([, p]) => p.blocked_until);
  return (
    <div className="grid gap-1 rounded-xl border bg-card p-3 text-sm" data-testid="search-budget">
      <p>
        <span className="font-medium tabular-nums">{b.searches_left}</span> of <span className="tabular-nums">{b.searches_per_day}</span> searches left today (resets {formatDateTime(b.resets_at)}).{" "}
        {b.monitoring_enabled ? "Scheduled monitoring is on." : "Scheduled monitoring is off: entries are searched only when someone asks."}
        {b.auto_upgrade_enabled ? " Automatic upgrades are on." : ""}
      </p>
      {blocked.map(([name, p]) => (
        <p key={name} className="text-muted-foreground">
          {providerName(name)} asked Sonara to slow down; it’s asked again after {formatDateTime(p.blocked_until)}.
        </p>
      ))}
    </div>
  );
}

export function Watchlist() {
  const user = useCurrentUser();
  const [tab, setTab] = useState<WatchStatus>("active");
  const search = useSearchNow();
  const list = useInfiniteQuery({
    queryKey: upgradeKeys.watchlist({ status: tab }),
    queryFn: ({ pageParam }) => upgradesApi.watchlist({ status: tab, cursor: pageParam, limit: 50 }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  });
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <section className="grid min-w-0 gap-4" aria-labelledby="watchlist-heading" data-testid="quality-watchlist">
      <div className="grid gap-1">
        <h2 id="watchlist-heading" className="text-lg font-semibold">
          Quality watchlist
        </h2>
        <p className="max-w-3xl text-sm text-pretty text-muted-foreground">
          Recordings Sonara keeps looking for a better file of, within a daily search budget. A search that finds nothing new waits longer before the next one.
        </p>
      </div>
      {hasPermission(user, "quality.manage") && <Budget />}
      <Tabs value={tab} onValueChange={(v) => setTab(v as WatchStatus)} className="grid min-w-0 gap-4">
        <TabsList aria-label="Which entries">
          {TABS.map((t) => (
            <TabsTrigger key={t} value={t}>
              {WATCH_STATUS_LABELS[t]}
            </TabsTrigger>
          ))}
        </TabsList>
        <TabsContent value={tab} className="grid min-w-0 gap-3">
          {list.isPending ? (
            <ListSkeleton rows={3} />
          ) : list.isError ? (
            <ErrorState error={list.error} title="Couldn’t load the watchlist" onRetry={() => void list.refetch()} />
          ) : items.length === 0 ? (
            <EmptyState icon={Eye} title={tab === "active" ? "Nothing on the watchlist" : "No entries here"} description="Turn on upgrade monitoring from a recording’s Quality section. Temporary fallbacks join the list by themselves." />
          ) : (
            <>
              <ul className="grid gap-3" aria-label="Watched recordings">
                {items.map((entry) => (
                  <Entry key={entry.id} entry={entry} searching={search.isPending} onSearch={(id) => search.mutate(id)} />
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
    </section>
  );
}
