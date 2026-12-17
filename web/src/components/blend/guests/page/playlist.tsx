"use client";

/** Sonara Blend (Phase 42), guests (BQ): the playlist's titles, and rating them. Nothing can be played here. */
import { useInfiniteQuery, useMutation, useQueryClient, type InfiniteData } from "@tanstack/react-query";
import { Heart, ThumbsDown, ThumbsUp } from "lucide-react";
import { Artwork } from "@/components/player/artwork";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { guestApi, guestKeys, type GuestMe, type GuestTrack, type GuestTracks } from "@/lib/blend/guest-client";
import type { GuestSession } from "@/lib/blend/guest-session";
import { cn } from "@/lib/utils";
import { formatDateTime, formatDuration } from "@/lib/utils/format";
import { artistNames } from "./parts";
import { guestTracksQuery, useGuestFailure } from "./shared";

const RATINGS = [
  { value: 5, label: "Love", icon: Heart },
  { value: 4, label: "Like", icon: ThumbsUp },
  { value: 1, label: "Not for me", icon: ThumbsDown },
] as const;

export function GuestPlaylistTab({ session, me }: { session: GuestSession; me: GuestMe }) {
  const queryClient = useQueryClient();
  const failed = useGuestFailure(session);
  const query = guestTracksQuery(session, me);
  const tracks = useInfiniteQuery(query);
  const put = (ref: string, rating: number | null) =>
    queryClient.setQueryData<InfiniteData<GuestTracks, number>>(query.queryKey, (old) =>
      old && { ...old, pages: old.pages.map((page) => ({ ...page, items: page.items.map((t) => (t.ref === ref ? { ...t, rating } : t)) })) },
    );
  const rate = useMutation({
    mutationFn: ({ track, rating }: { track: GuestTrack; rating: number | null }) => guestApi.rate(session.token, track.ref, rating),
    // One after another: two quick changes of the same track must arrive in order.
    scope: { id: `blend-guest-${session.ref}` },
    onMutate: ({ track, rating }) => put(track.ref, rating),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: guestKeys.me(session.ref) }),
    onError: (error, { track }) => {
      put(track.ref, track.rating);
      failed(error, "Couldn’t keep your rating.");
    },
  });

  if (tracks.isPending)
    return (
      <LoadingRegion label="Loading the playlist">
        <ListSkeleton rows={5} />
      </LoadingRegion>
    );
  if (!tracks.data) return <ErrorState error={tracks.error} title="Couldn’t load the playlist" onRetry={() => void tracks.refetch()} />;
  const items = tracks.data.pages.flatMap((page) => page.items);
  if (items.length === 0)
    return (
      <EmptyState
        title={me.playlist_at ? "Nothing to show here" : "There is no playlist yet"}
        description={me.playlist_at ? "The playlist has no tracks that are shown to guests." : "Enter your music first. The playlist is made once enough people did, and shows up here."}
      />
    );
  return (
    <div className="grid gap-4">
      <p className="text-sm text-muted-foreground text-pretty">
        {me.playlist_at && `Made ${formatDateTime(me.playlist_at)}. `}Your ratings count from the next playlist on.
      </p>
      <ol className="grid gap-1" aria-label="Playlist">
        {items.map((track) => (
          <li key={track.ref} className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b py-2 last:border-b-0 sm:flex-nowrap">
            <Artwork src={track.cover} size={128} className="size-11" />
            <div className="grid min-w-0 flex-1 gap-0.5">
              <p className="text-sm font-medium break-words">{track.title}</p>
              <p className="text-xs text-muted-foreground break-words">
                {[artistNames(track.artists), track.album].filter(Boolean).join(" · ")}
                {track.duration_ms != null && ` · ${formatDuration(track.duration_ms / 1000)}`}
              </p>
              {track.for_you && <ToneBadge tone="neutral" className="justify-self-start">Fits your taste</ToneBadge>}
            </div>
            <div role="group" aria-label={`Rate ${track.title}`} className="ml-auto flex gap-1">
              {RATINGS.map(({ value, label, icon: Icon }) => {
                const on = track.rating === value;
                return (
                  <Button
                    key={value}
                    type="button"
                    size="icon"
                    variant={on ? "default" : "ghost"}
                    aria-pressed={on}
                    aria-label={label}
                    title={label}
                    onClick={() => rate.mutate({ track, rating: on ? null : value })}
                  >
                    <Icon aria-hidden className={cn(on && value === 5 && "fill-current")} />
                  </Button>
                );
              })}
            </div>
          </li>
        ))}
      </ol>
      {tracks.hasNextPage && (
        <Button variant="outline" className="justify-self-center" disabled={tracks.isFetchingNextPage} onClick={() => void tracks.fetchNextPage()}>
          {tracks.isFetchingNextPage ? "Loading…" : "Show more"}
        </Button>
      )}
    </div>
  );
}
