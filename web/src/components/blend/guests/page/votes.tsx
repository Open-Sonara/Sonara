"use client";

/** Sonara Blend (Phase 42), guests (BQ): what the Blend votes on now, and how it ended. Never who voted how, or how many. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { Artwork } from "@/components/player/artwork";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { ToneBadge, type Tone } from "@/components/ui/tone-badge";
import { guestApi, guestKeys, retryGuest, type GuestVote, type GuestVoteValue } from "@/lib/blend/guest-client";
import type { GuestSession } from "@/lib/blend/guest-session";
import { artistNames, Section } from "./parts";
import { useGuestFailure } from "./shared";

interface Votes {
  can_vote: boolean;
  items: GuestVote[];
}

const OUTCOMES: Record<Exclude<GuestVote["outcome"], "open">, { label: string; tone: Tone }> = {
  in: { label: "In the playlist", tone: "good" },
  out: { label: "Left out", tone: "neutral" },
  undecided: { label: "Not decided", tone: "neutral" },
};
const YOURS: Record<GuestVoteValue, string> = { approve: "You were for it.", reject: "You were against it." };

function Item({ item, children }: { item: GuestVote; children: ReactNode }) {
  return (
    <li className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b py-2 last:border-b-0 sm:flex-nowrap">
      <Artwork src={item.cover} size={128} className="size-11" />
      <div className="grid min-w-0 flex-1 gap-0.5">
        <p className="text-sm font-medium break-words">{item.title}</p>
        <p className="text-xs text-muted-foreground break-words">{artistNames(item.artists)}</p>
        {item.version && <p className="text-xs text-muted-foreground">Another version, instead of the one in the playlist</p>}
      </div>
      {children}
    </li>
  );
}

export function GuestVotesTab({ session }: { session: GuestSession }) {
  const queryClient = useQueryClient();
  const failed = useGuestFailure(session);
  const key = guestKeys.votes(session.ref);
  const votes = useQuery({
    queryKey: key,
    queryFn: ({ signal }) => guestApi.votes(session.token, signal),
    refetchInterval: 20_000, // only while this tab is open
    retry: retryGuest,
  });
  const vote = useMutation({
    mutationFn: ({ item, value }: { item: GuestVote; value: GuestVoteValue | null }) => guestApi.vote(session.token, item.ref, value),
    scope: { id: `blend-guest-${session.ref}` },
    onMutate: async ({ item, value }) => {
      await queryClient.cancelQueries({ queryKey: key });
      queryClient.setQueryData<Votes>(key, (old) => old && { ...old, items: old.items.map((i) => (i.ref === item.ref ? { ...i, vote: value } : i)) });
    },
    onError: (error) => failed(error, "Couldn’t keep your vote."),
    // The vote may have settled it.
    onSettled: () => void queryClient.invalidateQueries({ queryKey: key }),
  });

  if (votes.isPending)
    return (
      <LoadingRegion label="Loading the votes">
        <ListSkeleton rows={3} />
      </LoadingRegion>
    );
  if (!votes.data) return <ErrorState error={votes.error} title="Couldn’t load the votes" onRetry={() => void votes.refetch()} />;
  const open = votes.data.items.filter((i) => i.outcome === "open");
  const over = votes.data.items.filter((i) => i.outcome !== "open");
  return (
    <div className="grid gap-8">
      {open.length === 0 ? (
        <EmptyState title="Nothing to vote on now" description="When people suggest tracks, they show up here." />
      ) : (
        <Section title="Open votes" description="You can change your vote while it’s open.">
          <ul className="grid gap-1" aria-label="Open votes">
            {open.map((item) => (
              <Item key={item.ref} item={item}>
                <div role="group" aria-label={`Vote on ${item.title}`} className="ml-auto flex gap-2">
                  {(["approve", "reject"] as const).map((value) => {
                    const on = item.vote === value;
                    return (
                      <Button key={value} type="button" variant={on ? "default" : "outline"} aria-pressed={on} onClick={() => vote.mutate({ item, value: on ? null : value })}>
                        {value === "approve" ? "For" : "Against"}
                      </Button>
                    );
                  })}
                </div>
              </Item>
            ))}
          </ul>
        </Section>
      )}
      {over.length > 0 && (
        <Section title="How your votes ended">
          <ul className="grid gap-1" aria-label="How your votes ended">
            {over.map((item) => {
              const outcome = OUTCOMES[item.outcome as keyof typeof OUTCOMES];
              return (
                <Item key={item.ref} item={item}>
                  <div className="ml-auto grid justify-items-end gap-1">
                    <ToneBadge tone={outcome.tone}>{outcome.label}</ToneBadge>
                    {item.vote && <p className="text-xs text-muted-foreground">{YOURS[item.vote]}</p>}
                  </div>
                </Item>
              );
            })}
          </ul>
        </Section>
      )}
    </div>
  );
}
