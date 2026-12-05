"use client";

/**
 * Sonara Quality (Phase 36), QU: a paged list of candidates (Available upgrades, the review queue, Mastering
 * comparison) with its loading, error and empty states and "Show more".
 */
import { type QueryKey, useInfiniteQuery } from "@tanstack/react-query";
import type { LucideIcon } from "lucide-react";
import type { ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import type { CandidatePage, UpgradeCandidate } from "@/lib/quality/upgrades";

export function CandidateList({ queryKey, fetchPage, label, empty, errorTitle, render }: {
  queryKey: QueryKey;
  fetchPage: (cursor: string | null) => Promise<CandidatePage>;
  label: string;
  empty: { icon: LucideIcon; title: string; description: string };
  errorTitle: string;
  render: (candidate: UpgradeCandidate) => ReactNode;
}) {
  const list = useInfiniteQuery({
    queryKey,
    queryFn: ({ pageParam }) => fetchPage(pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  });
  if (list.isPending) return <ListSkeleton rows={3} />;
  if (list.isError) return <ErrorState error={list.error} title={errorTitle} onRetry={() => void list.refetch()} />;
  const items = list.data.pages.flatMap((p) => p.items);
  if (items.length === 0) return <EmptyState icon={empty.icon} title={empty.title} description={empty.description} />;
  return (
    <>
      <ul className="grid gap-3" aria-label={label}>
        {items.map((c) => render(c))}
      </ul>
      {list.hasNextPage && (
        <Button variant="outline" className="justify-self-center" onClick={() => void list.fetchNextPage()} disabled={list.isFetchingNextPage}>
          {list.isFetchingNextPage ? "Loading…" : "Show more"}
        </Button>
      )}
    </>
  );
}
