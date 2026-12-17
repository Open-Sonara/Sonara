"use client";

/** Sonara Blend (Phase 42): `/blends`, the Blends you're in. The foundation's first version; W1 adds starting one. */
import { useInfiniteQuery } from "@tanstack/react-query";
import { Archive, Blend as BlendIcon, Loader2 } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { type BlendListStatus, blendsApi, blendsOff, retryBlends } from "@/lib/blend/api";
import { blendKeys } from "@/lib/blend/keys";
import { blendHref } from "@/lib/blend/nav";
import type { Blend } from "@/lib/blend/types";
import { labelOf, peopleText, useBlendOptions } from "@/lib/blend/use-blends";
import { formatRelativeTime } from "@/lib/utils/format";
import { BlendCover, BlendsOff, BlendStatusBadge } from "./blend-parts";

function BlendRow({ blend }: { blend: Blend }) {
  const type = labelOf(useBlendOptions().data?.types, blend.type);
  const facts = [type, peopleText(blend), blend.last_generated_at && `playlist from ${formatRelativeTime(blend.last_generated_at)}`].filter(Boolean);
  return (
    <li className="flex items-center gap-3 px-3 py-2.5 sm:px-4" data-testid="blend-row">
      <BlendCover blend={blend} className="size-12" />
      <div className="grid min-w-0 flex-1 gap-0.5">
        <Link href={blendHref(blend.id)} className="truncate rounded-sm font-medium underline-offset-4 outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">
          {blend.name}
        </Link>
        <p className="text-xs text-muted-foreground text-pretty">{facts.join(" · ")}</p>
      </div>
      {blend.generating && (
        <span className="inline-flex items-center gap-1.5 text-xs text-muted-foreground">
          <Loader2 className="size-3.5 motion-safe:animate-spin" aria-hidden /> <span className="sr-only sm:not-sr-only">Making a playlist</span>
        </span>
      )}
      {blend.status !== "active" && <BlendStatusBadge status={blend.status} />}
    </li>
  );
}

function NoBlends({ status }: { status: BlendListStatus }) {
  return status === "archived" ? (
    <EmptyState icon={Archive} title="No archived Blends" description="Blends that were archived, or whose end date has passed, stay here until someone restores or deletes them." />
  ) : (
    <EmptyState icon={BlendIcon} title="You’re not in a Blend yet" description="A Blend is a playlist made from the taste of several people on this server. Nothing about you is used before you agree to it." />
  );
}

function BlendRows({ status }: { status: BlendListStatus }) {
  const list = useInfiniteQuery({
    queryKey: [...blendKeys.list, status],
    queryFn: ({ pageParam }) => blendsApi.list({ status, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    retry: retryBlends,
  });
  if (list.isPending) return <ListSkeleton rows={4} />;
  if (blendsOff(list.error)) return <BlendsOff />;
  if (list.isError) return <ErrorState error={list.error} title="Couldn’t load your Blends" onRetry={() => void list.refetch()} />;
  const items = list.data.pages.flatMap((p) => p.items);
  if (items.length === 0) return <NoBlends status={status} />;
  return (
    <div className="grid gap-3">
      <ul className="divide-y rounded-xl border" data-testid="blend-list">
        {items.map((b) => (
          <BlendRow key={b.id} blend={b} />
        ))}
      </ul>
      {list.hasNextPage && (
        <Button variant="outline" className="justify-self-center" onClick={() => void list.fetchNextPage()} disabled={list.isFetchingNextPage}>
          {list.isFetchingNextPage ? "Loading…" : "Show more"}
        </Button>
      )}
    </div>
  );
}

const LISTS: { value: BlendListStatus; label: string }[] = [
  { value: "open", label: "Your Blends" },
  { value: "archived", label: "Archived and ended" },
];

export function BlendList() {
  const [status, setStatus] = useState<BlendListStatus>("open");
  return (
    <Tabs value={status} onValueChange={(v) => setStatus(v as BlendListStatus)} className="grid min-w-0 gap-4" data-testid="blends-page">
      <TabsList aria-label="Which Blends">
        {LISTS.map((l) => (
          <TabsTrigger key={l.value} value={l.value}>
            {l.label}
          </TabsTrigger>
        ))}
      </TabsList>
      {LISTS.map((l) => (
        <TabsContent key={l.value} value={l.value} className="mt-0">
          <BlendRows status={l.value} />
        </TabsContent>
      ))}
    </Tabs>
  );
}
