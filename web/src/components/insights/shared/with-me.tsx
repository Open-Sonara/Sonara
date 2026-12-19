"use client";

/**
 * Sonara Insights (Phase 43, 58.41), W5: what other people here share with somebody: the list, one of them opened, and a setup
 * to use with one's own listening. Nobody is notified when something is shared, so this is where it's found.
 */
import { useInfiniteQuery, useMutation, useQuery } from "@tanstack/react-query";
import { ArrowLeft, ChevronRight, LayoutDashboard } from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { isApiError } from "@/lib/api/errors";
import { insightsPageBuilt } from "@/lib/insights/nav";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import { sharesApi } from "@/lib/insights/w5/api";
import { sharingKeys } from "@/lib/insights/w5/keys";
import type { SetupUsed, SharedSetup, SharedWithMeDetail } from "@/lib/insights/w5/types";
import { personLabel, SHARE_KINDS } from "@/lib/insights/w5/words";
import { formatDay } from "@/lib/stats/stats";
import { formatDate } from "@/lib/utils/format";
import { CardPictureView } from "../sharing/card-picture";
import { useFocusReturn } from "@/components/ui/use-focus-return";
import { SharedPageView } from "../sharing/page-view";

export const WITH_ME_HREF = "/insights/shared?view=with-me";

export function SharedWithMeList() {
  const list = useInfiniteQuery({ queryKey: sharingKeys.withMe, queryFn: ({ pageParam }) => sharesApi.withMe(pageParam), initialPageParam: null as string | null, getNextPageParam: (page) => page.next_cursor });
  if (list.isPending)
    return (
      <LoadingRegion label="Loading what is shared with you">
        <ListSkeleton rows={3} />
      </LoadingRegion>
    );
  if (list.isError) return <ErrorState error={list.error} title="Couldn’t load what is shared with you" onRetry={() => void list.refetch()} />;
  const items = list.data.pages.flatMap((p) => p.items);
  if (items.length === 0) return <EmptyState title="Nothing is shared with you" description="When somebody on this server shares a report, a dashboard or a card with you, it’s here. You aren’t notified about it." />;
  return (
    <div className="grid gap-3">
      <ul className="grid gap-2" data-testid="shared-with-me">
        {items.map((s) => (
          <li key={s.id}>
            <Link href={`/insights/shared?share=${s.id}`} className="flex min-w-0 items-center gap-3 rounded-xl border p-3 outline-none hover:bg-accent/50 focus-visible:ring-2 focus-visible:ring-ring">
              <span className="grid min-w-0 flex-1 gap-0.5">
                <span className="w-fit max-w-full text-sm font-medium break-words" dir="auto">
                  {s.title}
                </span>
                <span className="text-xs text-muted-foreground">
                  {SHARE_KINDS[s.kind]} from <bdi>{personLabel(s.owner)}</bdi> · {formatDate(s.created_at)}
                  {s.expires_at && ` · until ${formatDate(s.expires_at)}`}
                </span>
              </span>
              <ChevronRight className="size-4 shrink-0 text-muted-foreground" aria-hidden />
            </Link>
          </li>
        ))}
      </ul>
      {list.hasNextPage && (
        <Button variant="outline" className="justify-self-start" onClick={() => void list.fetchNextPage()} disabled={list.isFetchingNextPage}>
          {list.isFetchingNextPage ? "Loading…" : "Show more"}
        </Button>
      )}
    </div>
  );
}

const WHY = { missing: "isn’t in this library", several: "is here more than once", private: "belongs to whoever made it" } as const;

/** What would be different here: things its filters name that aren't here, and parts that can't show anything. */
export function SetupDifferences({ used }: { used: Pick<SetupUsed, "unmatched" | "problems"> }) {
  if (used.unmatched.length === 0 && used.problems.length === 0) return <p className="text-sm text-muted-foreground">Everything in it works here.</p>;
  return (
    <div className="grid gap-3 text-sm" data-testid="setup-differences">
      {used.unmatched.length > 0 && (
        <div className="grid gap-1">
          <p className="font-medium">Filters that match nothing until you choose something</p>
          <ul className="grid list-disc gap-1 pl-5 text-muted-foreground">
            {used.unmatched.map((u, at) => (
              <li key={at}>
                {u.title && (
                  <>
                    <bdi>{u.title}</bdi>:{" "}
                  </>
                )}
                {u.name ? <bdi>“{u.name}”</bdi> : `a ${u.kind ?? "value"}`} {WHY[u.reason]}
              </li>
            ))}
          </ul>
        </div>
      )}
      {used.problems.length > 0 && (
        <div className="grid gap-1">
          <p className="font-medium">Parts that can’t show anything here</p>
          <ul className="grid list-disc gap-1 pl-5 text-muted-foreground">
            {used.problems.map((p, at) => (
              <li key={at}>
                <bdi>{p.title}</bdi>: {p.reason}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

const PAGES = { dashboard: "dashboards", report: "reports" } as const;

function UseSetup({ id, setup, onClose }: { id: string; setup: SharedSetup; onClose: () => void }) {
  const focus = useFocusReturn();
  const [name, setName] = useState(setup.name);
  const review = useQuery({ queryKey: [...sharingKeys.opened(id), "use"], queryFn: () => sharesApi.use(id, { preview: true }) });
  const use = useMutation({ mutationFn: () => sharesApi.use(id, { name: name.trim() || undefined }), onError: () => {} });
  const made = use.data;
  const page = insightsPageBuilt(PAGES[setup.kind]) && made?.id ? `/insights/${PAGES[setup.kind]}/${made.id}` : null;
  return (
    <Dialog open onOpenChange={(open) => !open && !use.isPending && onClose()}>
      <DialogContent className="sm:max-w-md" data-testid="use-setup" {...focus}>
        <DialogHeader>
          <DialogTitle>{made ? "Added" : `Use this ${setup.kind}`}</DialogTitle>
          <DialogDescription>
            {made ? (
              <>
                <bdi>“{made.name}”</bdi> is one of your {setup.kind}s now and shows your listening.
              </>
            ) : (
              `You get a ${setup.kind} of your own that is set up like this one and shows your listening. Whoever shared it isn’t told.`
            )}
          </DialogDescription>
        </DialogHeader>
        {made ? (
          <DialogFooter>
            <Button variant="outline" onClick={onClose}>
              Close
            </Button>
            {page && (
              <Button asChild>
                <Link href={page}>Open it</Link>
              </Button>
            )}
          </DialogFooter>
        ) : (
          <>
            <FormField label="Name">{(c) => <Input {...c} value={name} maxLength={120} onChange={(e) => setName(e.target.value)} autoComplete="off" />}</FormField>
            {review.isPending ? <Skeleton className="h-12" aria-label="Checking what works here" /> : review.isError ? <ErrorState error={review.error} title="Couldn’t check what works here" onRetry={() => void review.refetch()} /> : <SetupDifferences used={review.data} />}
            {use.isError && <ErrorState error={use.error} title="Couldn’t add it" />}
            <DialogFooter>
              <Button variant="outline" onClick={onClose} disabled={use.isPending}>
                Cancel
              </Button>
              <Button onClick={() => use.mutate()} disabled={use.isPending || !review.data} data-testid="use-setup-submit">
                {use.isPending ? "Adding…" : `Add to my ${setup.kind}s`}
              </Button>
            </DialogFooter>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}

function Opened({ share, children }: { share: SharedWithMeDetail; children: ReactNode }) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => heading.current?.focus(), []);
  const { page } = share.content;
  const days = page?.first && page.last ? `${formatDay(page.first)} to ${formatDay(page.last)}` : null;
  return (
    <article className="grid min-w-0 gap-5" aria-labelledby="opened-share" data-testid="opened-share">
      <div className="grid gap-0.5">
        <h3 id="opened-share" ref={heading} tabIndex={-1} className="text-lg font-semibold break-words outline-none" dir="auto">
          {share.title}
        </h3>
        <p className="text-sm text-pretty text-muted-foreground">
          {SHARE_KINDS[share.kind]} from <bdi>{personLabel(share.owner)}</bdi>, shared on {formatDate(share.created_at)}
          {days && `, about ${days}`}.{share.kind !== "setup" && " The numbers are those of that time."}
        </p>
      </div>
      {children}
    </article>
  );
}

/** One of them (`?share=<id>`). */
export function SharedWithMeView({ id }: { id: string }) {
  const share = useQuery({ queryKey: sharingKeys.opened(id), queryFn: () => sharesApi.opened(id), retry: false });
  const status = useInsightsStatus().data;
  const [using, setUsing] = useState(false);
  const back = (
    <Button asChild variant="ghost" size="sm" className="-ml-2 justify-self-start print:hidden">
      <Link href={WITH_ME_HREF}>
        <ArrowLeft aria-hidden /> Shared with me
      </Link>
    </Button>
  );
  if (share.isPending)
    return (
      <LoadingRegion label="Opening it">
        <ListSkeleton rows={4} />
      </LoadingRegion>
    );
  if (share.isError) {
    const gone = isApiError(share.error) && share.error.status === 404;
    return (
      <div className="grid gap-3">
        {back}
        {gone ? <EmptyState title="This isn’t shared with you any more" description="It may have ended, or it was taken back." /> : <ErrorState error={share.error} title="Couldn’t open it" onRetry={() => void share.refetch()} />}
      </div>
    );
  }
  const { page, card, setup } = share.data.content;
  return (
    <div className="grid min-w-0 gap-3">
      {back}
      <Opened share={share.data}>
        {page && <SharedPageView page={page} weekStarts={status?.week_starts} level={3} />}
        {card && (card.content ? <CardPictureView src={sharesApi.cardFile(id, "png")} content={card.content} pictures={card.pictures} design={card.design} /> : <p className="text-sm text-muted-foreground">There’s nothing to show on it for you.</p>)}
        {setup && (
          <div className="grid justify-items-start gap-4 rounded-2xl border bg-card p-5">
            <div className="flex min-w-0 items-start gap-3">
              <LayoutDashboard className="mt-0.5 size-5 shrink-0 text-muted-foreground" aria-hidden />
              <div className="grid min-w-0 gap-1 text-sm">
                <p className="font-medium break-words" dir="auto">
                  {setup.name}
                </p>
                {setup.description && (
                  <p className="text-pretty break-words text-muted-foreground" dir="auto">
                    {setup.description}
                  </p>
                )}
                <p className="text-pretty text-muted-foreground">The way a {setup.kind} is set up, without anybody’s numbers. Add it to yours and it shows your own listening.</p>
              </div>
            </div>
            {status?.can_create ? (
              <Button onClick={() => setUsing(true)} data-testid="use-setup-open">
                Use it with my listening
              </Button>
            ) : (
              status && <p className="text-sm text-muted-foreground">You need the insights.use permission to add it. An administrator can give it to your role.</p>
            )}
          </div>
        )}
      </Opened>
      {using && setup && <UseSetup id={id} setup={setup} onClose={() => setUsing(false)} />}
    </div>
  );
}
