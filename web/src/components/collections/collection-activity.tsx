"use client";

import { useInfiniteQuery } from "@tanstack/react-query";
import { BadgeCheck, History } from "lucide-react";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { experienceApi, experienceKeys, type HistoryItem } from "@/lib/collections/experience";
import type { UUID } from "@/lib/api/types";

/** A history row's extra words: how many times, and the counts its details carry. */
export function historyDetail(item: Pick<HistoryItem, "action" | "count" | "details">): string {
  const parts: string[] = [];
  const d = item.details;
  if (Array.isArray(d.changed) && d.changed.length) parts.push(`changed ${(d.changed as string[]).map((c) => c.replace(/_/g, " ")).join(", ")}`);
  for (const key of ["requirements", "moved", "added", "people", "roles"] as const) {
    const value = d[key];
    if (typeof value === "number" && value > 0) parts.push(`${value.toLocaleString("en-US")} ${key === "moved" ? "recordings moved to the backup folder" : key}`);
  }
  if (item.count > 1) parts.push(`${item.count.toLocaleString("en-US")} times`);
  return parts.join(" · ");
}

/** A collection's recent activity (§51.26, §51.37), newest first, loaded page by page. */
export function CollectionActivity({ id }: { id: UUID }) {
  const history = useInfiniteQuery({
    queryKey: experienceKeys.history(id),
    queryFn: ({ pageParam }) => experienceApi.history(id, { limit: 20, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  });
  if (history.isPending) return <ListSkeleton rows={3} />;
  if (history.isError) return <ErrorState error={history.error} title="Couldn’t load the activity" onRetry={() => void history.refetch()} />;
  const items = history.data.pages.flatMap((p) => p.items);
  if (items.length === 0) return <EmptyState icon={History} title="No activity yet" description="Changes, discoveries and completions show here." />;
  return (
    <div className="grid gap-2" data-testid="collection-activity">
      <ol className="grid divide-y rounded-2xl border bg-card">
        {items.map((item) => {
          const detail = historyDetail(item);
          return (
            <li key={item.id} className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-0.5 px-4 py-2.5 text-sm" data-testid="collection-activity-row">
              <span className="grid min-w-0 gap-0.5">
                <span className="flex items-center gap-1.5 font-medium">
                  {item.label}
                  {item.verified && (
                    <span className="inline-flex items-center gap-0.5 text-xs font-normal text-muted-foreground">
                      <BadgeCheck className="size-3.5" aria-hidden /> verified
                    </span>
                  )}
                </span>
                {detail && <span className="text-xs text-muted-foreground">{detail}</span>}
              </span>
              <span className="text-xs text-muted-foreground">
                {item.actor?.name ?? "Sonara"} · <time dateTime={item.updated_at}>{new Date(item.updated_at).toLocaleString("en-US", { dateStyle: "medium", timeStyle: "short" })}</time>
              </span>
            </li>
          );
        })}
      </ol>
      {history.hasNextPage && (
        <Button variant="outline" className="justify-self-start" onClick={() => void history.fetchNextPage()} disabled={history.isFetchingNextPage}>
          {history.isFetchingNextPage ? "Loading…" : "Show older activity"}
        </Button>
      )}
    </div>
  );
}
