"use client";

/**
 * Sonara Watch (Phase 37), WD: the person's open Discovery Inbox items about this artist, with their reasons and
 * actions, and a link to the rest in the inbox. Owned by WD.
 */
import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { ErrorState, ListSkeleton } from "@/components/ui/states";
import { InboxItemCard } from "@/components/watch/discovery/inbox-item";
import { useInboxActions } from "@/components/watch/discovery/use-inbox-actions";
import { discoveryKeys, inboxApi, type InboxParams } from "@/lib/watch/discovery";
import type { ArtistWatchPart, ArtistWatchPartProps } from "./types";

const SHOWN = 5;

function DiscoveriesPart({ artistId, name }: ArtistWatchPartProps) {
  const params: InboxParams = { artist_id: artistId, state: "open", limit: SHOWN };
  const list = useQuery({ queryKey: discoveryKeys.inbox(params), queryFn: () => inboxApi.list(params) });
  const { handlers, busy, playlists, snoozeDialog } = useInboxActions();
  if (list.isPending) return <ListSkeleton rows={1} />;
  if (list.isError) return <ErrorState error={list.error} title="Couldn’t load discoveries" onRetry={() => void list.refetch()} />;
  const { items, next_cursor: more } = list.data;
  const inbox = `/watch/inbox?artist_id=${encodeURIComponent(artistId)}`;
  return (
    <div className="grid min-w-0 gap-2" data-testid="artist-discoveries">
      {items.length === 0 ? (
        <p className="text-sm text-muted-foreground">Nothing new about {name} in your Discovery Inbox.</p>
      ) : (
        <ul className="grid gap-2" aria-label={`Discoveries about ${name}`}>
          {items.map((item) => (
            <InboxItemCard key={item.item_key} item={item} busy={busy} playlists={playlists} handlers={handlers} compact />
          ))}
        </ul>
      )}
      <p className="text-sm">
        <Link href={more ? inbox : "/watch/inbox"} className="underline underline-offset-4">
          {more ? `See everything about ${name} in the Discovery Inbox` : "Open the Discovery Inbox"}
        </Link>
      </p>
      {snoozeDialog}
    </div>
  );
}

export const Discoveries: ArtistWatchPart = { available: true, heading: "Discoveries", Component: DiscoveriesPart };
