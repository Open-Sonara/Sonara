"use client";

/**
 * Sonara Insights (Phase 43, 58.40), W5: cards that are kept, as they were when they were made; also those Sonara Flow made
 * (its notification leads to `/insights/shared?card=<id>`).
 */
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Trash2 } from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import { cardsApi } from "@/lib/insights/w5/api";
import { askAgain } from "@/lib/insights/w5/cards";
import { sharingKeys } from "@/lib/insights/w5/keys";
import type { KeptCard } from "@/lib/insights/w5/types";
import { FORMATS } from "@/lib/insights/w5/words";
import { formatDate } from "@/lib/utils/format";
import { ShareButton } from "../share-dialog";
import { CardPictureView } from "../sharing/card-picture";
import { useFocusReturn } from "@/components/ui/use-focus-return";
import { DownloadMenu, Notes, useCardOptions } from "./card-maker";

export const CARDS_HREF = "/insights/shared";
const cardHref = (id: string) => `${CARDS_HREF}?card=${id}`;

const madeText = (card: Pick<KeptCard, "created_at" | "origin">) => `${card.origin === "flow" ? "Made by a workflow" : "Kept"} on ${formatDate(card.created_at)}`;

export function KeptCards() {
  const cards = useInfiniteQuery({ queryKey: sharingKeys.cards, queryFn: ({ pageParam }) => cardsApi.list(pageParam), initialPageParam: null as string | null, getNextPageParam: (page) => page.next_cursor });
  if (cards.isPending)
    return (
      <LoadingRegion label="Loading your cards">
        <ListSkeleton rows={2} />
      </LoadingRegion>
    );
  if (cards.isError) return <ErrorState error={cards.error} title="Couldn’t load your cards" onRetry={() => void cards.refetch()} />;
  const items = cards.data.pages.flatMap((p) => p.items);
  if (items.length === 0) return null;
  return (
    <section className="grid gap-3" aria-labelledby="kept-cards">
      <h3 id="kept-cards" className="text-base font-semibold">
        Cards you kept
      </h3>
      <ul className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,11rem),1fr))] gap-4">
        {items.map((card) => (
          <li key={card.id} className="min-w-0">
            <Link href={cardHref(card.id)} className="group grid gap-2 rounded-xl outline-none focus-visible:ring-2 focus-visible:ring-ring" data-testid="kept-card">
              <span className="grid aspect-square place-items-center overflow-hidden rounded-xl border bg-muted p-2">
                {/* eslint-disable-next-line @next/next/no-img-element -- drawn by the server, behind the session's cookie */}
                <img src={cardsApi.file(card.id, "png")} alt="" loading="lazy" width={FORMATS[card.design.format].width} height={FORMATS[card.design.format].height} className="max-h-full w-auto max-w-full rounded-md object-contain" />
              </span>
              <span className="grid min-w-0">
                <span className="line-clamp-2 text-sm font-medium break-words group-hover:underline" dir="auto">
                  {card.title}
                </span>
                <span className="text-xs text-muted-foreground">{madeText(card)}</span>
              </span>
            </Link>
          </li>
        ))}
      </ul>
      {cards.hasNextPage && (
        <Button variant="outline" className="justify-self-start" onClick={() => void cards.fetchNextPage()} disabled={cards.isFetchingNextPage}>
          {cards.isFetchingNextPage ? "Loading…" : "Show more"}
        </Button>
      )}
    </section>
  );
}

function save(address: string) {
  // A plain link: the file comes with its own name from the server's side of the same site.
  const link = document.createElement("a");
  link.href = address;
  link.download = "";
  document.body.appendChild(link);
  link.click();
  link.remove();
}

/** One kept card. `onGone`: it was deleted here. */
export function KeptCardView({ id, onGone }: { id: string; onGone: () => void }) {
  const queryClient = useQueryClient();
  const card = useQuery({ queryKey: sharingKeys.card(id), queryFn: () => cardsApi.get(id), retry: false });
  const kinds = useCardOptions().data?.kinds;
  const canMake = useInsightsStatus().data?.can_create === true;
  const [removing, setRemoving] = useState(false);
  const focus = useFocusReturn();
  const heading = useRef<HTMLHeadingElement>(null);
  const shown = card.data?.id;
  useEffect(() => {
    if (shown) heading.current?.focus();
  }, [shown]);
  const remove = useMutation({
    mutationFn: () => cardsApi.remove(id),
    onSuccess: () => {
      queryClient.removeQueries({ queryKey: sharingKeys.card(id) });
      void queryClient.invalidateQueries({ queryKey: sharingKeys.cards, exact: true });
      toast.success("Card deleted");
      onGone();
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t delete the card.")),
  });
  const back = (
    <Button asChild variant="ghost" size="sm" className="-ml-2 justify-self-start">
      <Link href={CARDS_HREF}>
        <ArrowLeft aria-hidden /> All cards
      </Link>
    </Button>
  );
  if (card.isPending)
    return (
      <LoadingRegion label="Loading the card">
        <ListSkeleton rows={3} />
      </LoadingRegion>
    );
  if (card.isError) {
    const gone = isApiError(card.error) && card.error.status === 404;
    return (
      <div className="grid gap-3">
        {back}
        {gone ? <EmptyState title="This card isn’t there any more" description="You deleted it, or the listening it was made from." /> : <ErrorState error={card.error} title="Couldn’t load the card" onRetry={() => void card.refetch()} />}
      </div>
    );
  }
  const { content, pictures, design, title, notes } = card.data;
  const outside = kinds?.find((k) => k.key === card.data.kind)?.outside === true;
  return (
    <article className="grid min-w-0 gap-5" aria-labelledby="kept-card-title" data-testid="kept-card-view">
      {back}
      <div className="grid gap-0.5">
        <h3 id="kept-card-title" ref={heading} tabIndex={-1} className="text-lg font-semibold break-words outline-none" dir="auto">
          {title}
        </h3>
        <p className="text-sm text-muted-foreground">{madeText(card.data)}. It stays as it was then.</p>
      </div>
      <CardPictureView src={cardsApi.file(id, "png")} content={content} pictures={pictures} design={design} />
      <Notes notes={notes} />
      <div className="flex flex-wrap gap-2">
        <DownloadMenu onPick={(image) => save(cardsApi.file(id, image))} />
        {outside && <ShareButton target={{ kind: "card", name: title, card: askAgain(card.data), design }} />}
        {canMake && (
          <Button variant="outline" onClick={() => setRemoving(true)} disabled={remove.isPending} data-testid="kept-card-delete">
            <Trash2 aria-hidden /> Delete
          </Button>
        )}
      </div>
      {outside && <p className="text-xs text-pretty text-muted-foreground">When you share it, the same days are counted again the way others may see them, so its numbers can be a little different.</p>}
      <ConfirmDialog {...focus} open={removing} onOpenChange={setRemoving} title="Delete this card?" description="What you shared of it stays shared until you stop it." confirmLabel="Delete" destructive onConfirm={() => remove.mutateAsync()} />
    </article>
  );
}
