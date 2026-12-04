"use client";

import { useInfiniteQuery } from "@tanstack/react-query";
import { History } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { type AcquisitionHistoryItem, HISTORY_LABELS, missingApi, missingKeys } from "@/lib/collections/missing";

function tone(item: AcquisitionHistoryItem) {
  if (item.action === "recording_acquired") return "good" as const;
  if (item.action === "acquisition_failed") return "bad" as const;
  return "neutral" as const;
}

function Entry({ item }: { item: AcquisitionHistoryItem }) {
  const what = [item.artist, item.title].filter(Boolean).join(" — ") || "A recording";
  return (
    <li className="grid min-w-0 gap-1 px-4 py-3" data-testid="history-item" data-action={item.action}>
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <ToneBadge tone={tone(item)}>{HISTORY_LABELS[item.action] ?? item.action}</ToneBadge>
        <span className="text-xs text-muted-foreground">{new Date(item.at).toLocaleString("en-US", { dateStyle: "medium", timeStyle: "short" })}</span>
        {item.count > 1 && <span className="text-xs text-muted-foreground">{item.count} times</span>}
      </div>
      <p className="min-w-0 break-words">
        {item.track_id ? (
          <Link href={`/tracks/${item.track_id}`} className="underline underline-offset-4">
            {what}
          </Link>
        ) : (
          what
        )}
      </p>
      <p className="text-sm text-muted-foreground">
        {item.collection_id ? (
          <Link href={`/collections/${item.collection_id}`} className="underline underline-offset-4">
            {item.collection_name ?? "A collection"}
          </Link>
        ) : (
          (item.collection_name ?? "A deleted collection")
        )}
        {item.automatic ? " · requested automatically" : item.actor ? ` · requested by ${item.actor}` : ""}
        {item.reason ? ` · ${item.reason.replace(/_/g, " ")}` : ""}
      </p>
    </li>
  );
}

/** `/collections/history`: what Collections requested, acquired (verified), failed to get, or didn't ask for twice. */
export function AcquisitionHistory() {
  const params = useSearchParams();
  const collectionId = params.get("collection") ?? undefined;
  const list = useInfiniteQuery({
    queryKey: missingKeys.history(collectionId),
    queryFn: ({ pageParam }) => missingApi.history({ collection_id: collectionId, cursor: pageParam, limit: 50 }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  });
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <section className="grid min-w-0 gap-4" aria-labelledby="history-heading" data-testid="acquisition-history">
      <div className="grid gap-1">
        <h2 id="history-heading" className="text-lg font-semibold">
          Acquisition history
        </h2>
        <p className="max-w-3xl text-sm text-pretty text-muted-foreground">
          Recordings requested for your collections and what became of them. “Acquired and verified” means the track that arrived was checked against the recording that was wanted. Every download is also on{" "}
          <Link href="/downloads" className="underline underline-offset-4">
            Downloads
          </Link>
          .
        </p>
      </div>
      {list.isPending ? (
        <ListSkeleton rows={4} />
      ) : list.isError ? (
        <ErrorState error={list.error} title="Couldn’t load the acquisition history" onRetry={() => void list.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState icon={History} title="Nothing acquired yet" description="Requests for missing recordings and what became of them show here." />
      ) : (
        <>
          <ul className="divide-y rounded-2xl border bg-card" aria-label="Acquisitions">
            {items.map((item) => (
              <Entry key={item.id} item={item} />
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
