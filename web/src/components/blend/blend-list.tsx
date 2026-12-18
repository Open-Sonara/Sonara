"use client";

/**
 * Sonara Blend (Phase 42): `/blends`, the Blends you're in, with invitations waiting at the top, "New Blend", and the
 * archived and ended ones in a list of their own, which their owner can restore from there.
 */
import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Archive, ArchiveRestore, Blend as BlendIcon, Loader2 } from "lucide-react";
import Link from "next/link";
import { useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { type BlendListStatus, blendsApi, blendsOff, retryBlends } from "@/lib/blend/api";
import { blendKeys } from "@/lib/blend/keys";
import { blendHref, blendPageBuilt } from "@/lib/blend/nav";
import { peopleApi, peopleKeys } from "@/lib/blend/people";
import type { Blend } from "@/lib/blend/types";
import { labelOf, peopleText, useBlendOptions } from "@/lib/blend/use-blends";
import { formatRelativeTime } from "@/lib/utils/format";
import { BlendCover, BlendsOff, BlendStatusBadge } from "./blend-parts";
import { NewBlendLink } from "./new-blend-link";
import { InvitationRow } from "./people/invitations-page";
import { focusInstead } from "./people/parts";
import { RestoreDialog } from "./settings/restore-dialog";

function BlendRow({ blend }: { blend: Blend }) {
  const [restoring, setRestoring] = useState(false);
  const restoreButton = useRef<HTMLButtonElement>(null);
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
      {(blend.status === "archived" || blend.status === "expired") && blend.access.delete && (
        <>
          <Button ref={restoreButton} variant="outline" size="sm" onClick={() => setRestoring(true)} aria-label={`Restore ${blend.name}`}>
            <ArchiveRestore aria-hidden /> <span className="hidden sm:inline">Restore</span>
          </Button>
          {restoring && <RestoreDialog blend={blend} open={restoring} onOpenChange={setRestoring} onCloseAutoFocus={(event) => focusInstead(event, restoreButton.current)} />}
        </>
      )}
    </li>
  );
}

function NoBlends({ status }: { status: BlendListStatus }) {
  return status === "archived" ? (
    <EmptyState icon={Archive} title="No archived Blends" description="Blends that were archived, or whose end date has passed, stay here until someone restores or deletes them." />
  ) : (
    <EmptyState icon={BlendIcon} title="You’re not in a Blend yet" description="A Blend is a playlist made from the taste of several people on this server. Nothing about you is used before you agree to it." action={<NewBlendLink variant="outline" />} />
  );
}

/** Invitations to you, at the top while there are any. */
function InvitationsWaiting() {
  const list = useQuery({ queryKey: peopleKeys.mine, queryFn: peopleApi.mine, retry: retryBlends });
  const items = list.data?.items ?? [];
  if (items.length === 0) return null;
  const all = blendPageBuilt("invitations");
  return (
    <section aria-labelledby="blend-waiting-title" className="grid gap-2" data-testid="blend-invitations-waiting">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 id="blend-waiting-title" className="text-base font-semibold tracking-tight">
          {items.length === 1 ? "An invitation is waiting" : `${items.length} invitations are waiting`}
        </h2>
        {all && items.length > 3 && (
          <Link href="/blends/invitations" className="rounded-sm text-sm font-medium underline-offset-4 outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">
            All invitations
          </Link>
        )}
      </div>
      <ul className="divide-y rounded-xl border">
        {items.slice(0, 3).map(({ invitation, blend }) => (
          <InvitationRow key={blend.id} invitation={invitation} blend={blend} href={`/blends/invitations?blend=${blend.id}`} />
        ))}
      </ul>
    </section>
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
    <div className="grid min-w-0 gap-5">
      <InvitationsWaiting />
      <Tabs value={status} onValueChange={(v) => setStatus(v as BlendListStatus)} className="grid min-w-0 gap-4" data-testid="blends-page">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <TabsList aria-label="Which Blends">
            {LISTS.map((l) => (
              <TabsTrigger key={l.value} value={l.value}>
                {l.label}
              </TabsTrigger>
            ))}
          </TabsList>
          <NewBlendLink />
        </div>
        {LISTS.map((l) => (
          <TabsContent key={l.value} value={l.value} className="mt-0">
            <BlendRows status={l.value} />
          </TabsContent>
        ))}
      </Tabs>
    </div>
  );
}
