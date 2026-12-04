"use client";

import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, ClipboardCheck, X } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ToneBadge } from "@/components/ui/tone-badge";
import { api } from "@/lib/api/client";
import { errorMessage } from "@/lib/api/errors";
import { collectionKeys } from "@/lib/collections/api";
import { missingApi, missingKeys, REVIEW_KIND_LABELS, type ReviewItem, type ReviewKind } from "@/lib/collections/missing";

const TABS: (ReviewKind | "all")[] = ["all", "candidate", "approval", "match", "import"];
const TAB_LABELS: Record<ReviewKind | "all", string> = {
  all: "Everything",
  candidate: "To check",
  approval: "Approvals",
  match: "Matches",
  import: "Imports",
};

function Item({ item, onDecide, busy }: { item: ReviewItem; onDecide: (item: ReviewItem, action: "approve" | "reject" | "confirm") => void; busy: boolean }) {
  return (
    <li className="grid min-w-0 gap-2 rounded-xl border bg-card p-3" data-testid="review-item" data-kind={item.kind}>
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <ToneBadge tone={item.kind === "approval" || item.kind === "candidate" ? "warning" : "neutral"}>{REVIEW_KIND_LABELS[item.kind]}</ToneBadge>
        <span className="text-xs text-muted-foreground">{new Date(item.created_at).toLocaleString("en-US", { dateStyle: "medium", timeStyle: "short" })}</span>
      </div>
      <p className="min-w-0 font-medium break-words">{item.title}</p>
      <p className="text-sm text-muted-foreground">{item.detail}</p>
      {item.collection_name && item.collection_id && (
        <p className="text-sm">
          For{" "}
          <Link href={`/collections/${item.collection_id}`} className="underline underline-offset-4">
            {item.collection_name}
          </Link>
        </p>
      )}
      {item.source_url && (
        <p className="text-sm">
          <a href={item.source_url} target="_blank" rel="noopener noreferrer" className="underline underline-offset-4">
            The source
            <span className="sr-only"> (opens in a new tab)</span>
          </a>
        </p>
      )}
      <div className="flex flex-wrap gap-1.5">
        {item.actions.includes("approve") && (
          <Button size="sm" variant="outline" disabled={busy} onClick={() => onDecide(item, "approve")}>
            <Check aria-hidden /> Approve
          </Button>
        )}
        {item.actions.includes("confirm") && (
          <Button size="sm" variant="outline" disabled={busy} onClick={() => onDecide(item, "confirm")}>
            <Check aria-hidden /> Confirm match
          </Button>
        )}
        {item.actions.includes("reject") && (
          <Button size="sm" variant="ghost" disabled={busy} onClick={() => onDecide(item, "reject")}>
            <X aria-hidden /> Reject
          </Button>
        )}
        {item.link && (
          <Button size="sm" variant="ghost" asChild>
            <Link href={item.link}>Open</Link>
          </Button>
        )}
        {item.actions.length === 0 && <span className="self-center text-xs text-muted-foreground">{item.kind === "match" ? "People who edit metadata decide matches." : "Someone else decides this one."}</span>}
      </div>
    </li>
  );
}

/** `/collections/review`: what waits for a decision — sources and downloads to check, approvals, matches, imports. */
export function ReviewQueue() {
  const queryClient = useQueryClient();
  const [tab, setTab] = useState<ReviewKind | "all">("all");
  const kind = tab === "all" ? undefined : tab;
  const counts = useQuery({ queryKey: missingKeys.reviewCounts, queryFn: () => missingApi.reviewCounts() });
  const list = useInfiniteQuery({
    queryKey: missingKeys.review(kind),
    queryFn: ({ pageParam }) => missingApi.review({ kind, cursor: pageParam, limit: 50 }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  });
  const decide = useMutation({
    mutationFn: ({ item, action }: { item: ReviewItem; action: "approve" | "reject" | "confirm" }) =>
      item.kind === "match" ? api.post(`/recording-matches/${encodeURIComponent(item.id)}/${action === "confirm" ? "confirm" : "reject"}`) : missingApi.act(item.id, action === "confirm" ? "approve" : action),
    onSuccess: (_, v) => {
      toast.success(v.action === "reject" ? "Rejected" : "Done");
      void queryClient.invalidateQueries({ queryKey: ["collections", "review"] });
      void queryClient.invalidateQueries({ queryKey: missingKeys.all });
      void queryClient.invalidateQueries({ queryKey: collectionKeys.all });
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t do that.")),
  });
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  const c = counts.data;
  return (
    <section className="grid min-w-0 gap-4" aria-labelledby="review-heading" data-testid="review-queue">
      <div className="grid gap-1">
        <h2 id="review-heading" className="text-lg font-semibold">
          Review queue
        </h2>
        <p className="max-w-3xl text-sm text-pretty text-muted-foreground">
          Sources that weren’t close enough to request by themselves, downloads Sonara couldn’t verify, downloads waiting for approval, possible matches and imported collections. Other downloads waiting for approval are on{" "}
          <Link href="/downloads" className="underline underline-offset-4">
            Downloads
          </Link>
          .
        </p>
      </div>
      <Tabs value={tab} onValueChange={(v) => setTab(v as ReviewKind | "all")} className="grid min-w-0 gap-4">
        <div className="-mx-1 overflow-x-auto px-1">
          <TabsList aria-label="What to review">
            {TABS.map((t) => (
              <TabsTrigger key={t} value={t} data-testid={`review-tab-${t}`}>
                {TAB_LABELS[t]}
                {c && <span className="ml-1 tabular-nums text-muted-foreground">{t === "all" ? c.total : c[t]}</span>}
              </TabsTrigger>
            ))}
          </TabsList>
        </div>
        <TabsContent value={tab} className="grid min-w-0 gap-3">
          {list.isPending ? (
            <ListSkeleton rows={3} />
          ) : list.isError ? (
            <ErrorState error={list.error} title="Couldn’t load the review queue" onRetry={() => void list.refetch()} />
          ) : items.length === 0 ? (
            <EmptyState icon={ClipboardCheck} title="Nothing to review" description="When something needs a person’s decision, it waits here." />
          ) : (
            <>
              <ul className="grid gap-3" aria-label="Waiting for a decision">
                {items.map((item) => (
                  <Item key={`${item.kind}:${item.id}`} item={item} busy={decide.isPending} onDecide={(i, action) => decide.mutate({ item: i, action })} />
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
