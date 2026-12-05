"use client";

/**
 * Sonara Quality (Phase 36), QU: Temporary fallbacks (`/quality/fallbacks`): recordings whose current file is below
 * the quality their profile wants, kept for now. They stay on the watchlist until a better file arrives, someone
 * accepts the fallback, or monitoring is turned off.
 */
import { useInfiniteQuery, useMutation } from "@tanstack/react-query";
import { Eye, Hourglass, Search } from "lucide-react";
import Link from "next/link";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { MONITORING_LABELS, upgradeKeys, upgradesApi, WATCH_STATUS_LABELS, type FallbackEntry } from "@/lib/quality/upgrades";
import { formatDateTime } from "@/lib/utils/format";
import { useRefreshCandidates } from "./candidate-actions";
import { useSearchNow } from "./watchlist";

function Row({ item, onWatch, onSearch, busy }: { item: FallbackEntry; onWatch: () => void; onSearch: () => void; busy: boolean }) {
  return (
    <li className="grid min-w-0 gap-2 rounded-xl border bg-card p-3" data-testid="fallback-entry">
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <ToneBadge tone="warning">{item.tier_key ? `${item.tier_key.replace(/_/g, " ")} (${item.tier_kind ?? "temporary"})` : "Temporary"}</ToneBadge>
        {item.watch_status ? <ToneBadge tone="good">{WATCH_STATUS_LABELS[item.watch_status]}</ToneBadge> : <ToneBadge tone="neutral">Not watched</ToneBadge>}
        {item.upgrade_available && <ToneBadge tone="good">Upgrade available</ToneBadge>}
      </div>
      <p className="min-w-0 font-medium break-words">
        <Link href={`/tracks/${item.track_id}`} className="underline-offset-4 hover:underline">
          {item.title}
        </Link>
      </p>
      <p className="text-sm text-muted-foreground">
        {MONITORING_LABELS[item.monitoring]}
        {item.assessed_at ? ` · assessed ${formatDateTime(item.assessed_at)}` : " · not assessed yet"}
      </p>
      <div className="flex flex-wrap gap-1.5">
        {!item.watch_status && (
          <Button size="sm" variant="outline" disabled={busy} onClick={onWatch}>
            <Eye aria-hidden /> Watch for upgrades
          </Button>
        )}
        <Button size="sm" variant="ghost" disabled={busy} onClick={onSearch}>
          <Search aria-hidden /> Search now
        </Button>
        {item.upgrade_available && (
          <Button size="sm" variant="ghost" asChild>
            <Link href={`/tracks/${item.track_id}`}>See the upgrade</Link>
          </Button>
        )}
      </div>
    </li>
  );
}

export function TemporaryFallbacks() {
  const refresh = useRefreshCandidates();
  const search = useSearchNow();
  const list = useInfiniteQuery({
    queryKey: upgradeKeys.fallbacks,
    queryFn: ({ pageParam }) => upgradesApi.fallbacks({ cursor: pageParam, limit: 50 }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  });
  const watch = useMutation({
    mutationFn: (trackId: string) => upgradesApi.request(trackId),
    onSuccess: (entry, trackId) => {
      toast.success(entry.request_only ? "Requested: someone who may download decides" : "On the watchlist");
      refresh(trackId);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t add it to the watchlist.")),
  });
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <section className="grid min-w-0 gap-4" aria-labelledby="fallbacks-heading" data-testid="quality-fallbacks">
      <div className="grid gap-1">
        <h2 id="fallbacks-heading" className="text-lg font-semibold">
          Temporary fallbacks
        </h2>
        <p className="max-w-3xl text-sm text-pretty text-muted-foreground">
          Recordings kept at a lower quality than their profile wants until a better file turns up. Sonara keeps looking until one arrives, someone accepts the fallback, or monitoring is turned off.
        </p>
      </div>
      {list.isPending ? (
        <ListSkeleton rows={3} />
      ) : list.isError ? (
        <ErrorState error={list.error} title="Couldn’t load the temporary fallbacks" onRetry={() => void list.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState icon={Hourglass} title="No temporary fallbacks" description="When a recording is kept below its preferred quality for now, it’s listed here and watched for a better file." />
      ) : (
        <>
          <ul className="grid gap-3" aria-label="Temporary fallbacks">
            {items.map((item) => (
              <Row key={item.track_id} item={item} busy={watch.isPending || search.isPending} onWatch={() => watch.mutate(item.track_id)} onSearch={() => search.mutate(item.track_id)} />
            ))}
          </ul>
          {list.hasNextPage && (
            <Button variant="outline" className="justify-self-center" onClick={() => void list.fetchNextPage()} disabled={list.isFetchingNextPage}>
              {list.isFetchingNextPage ? "Loading…" : "Show more"}
            </Button>
          )}
        </>
      )}
    </section>
  );
}
