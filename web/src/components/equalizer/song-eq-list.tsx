"use client";

import { useInfiniteQuery, useQueryClient } from "@tanstack/react-query";
import { SlidersHorizontal } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { eqApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import { removeTrackEq, useTrackEqStore } from "@/lib/player/track-eq";
import { useEqDialogStore } from "@/stores/eq-dialog-store";

const PAGE = 25;

/** Settings → Playback: the songs that have their own EQ, to open or remove. */
export function SongEqList() {
  const queryClient = useQueryClient();
  const show = useEqDialogStore((s) => s.show);
  const live = useTrackEqStore((s) => s.byTrack);
  const list = useInfiniteQuery({
    queryKey: queryKeys.trackEqList,
    queryFn: ({ pageParam }) => eqApi.trackEqs({ limit: PAGE, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  });

  if (list.isPending) return <ListSkeleton rows={2} />;
  if (list.isError) return <ErrorState error={list.error} title="Couldn’t load the songs with their own EQ" onRetry={() => void list.refetch()} />;
  // What the player knows now wins (a song changed or set back to the default in the editor a moment ago).
  const items = list.data.pages.flatMap((p) => p.items).filter((item) => live[item.track.id] !== null);
  const total = list.data.pages[0]?.total ?? 0;
  if (items.length === 0) {
    return (
      <EmptyState
        icon={SlidersHorizontal}
        title="No songs have their own EQ"
        description="Give a song its own EQ from the player’s sound menu while it plays, or from the song’s menu (Equalizer for this song)."
      />
    );
  }
  const remove = async (trackId: string, title: string) => {
    try {
      await removeTrackEq(trackId);
      void queryClient.invalidateQueries({ queryKey: queryKeys.trackEqList });
      toast.success(`“${title}” uses the default EQ again.`);
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t remove this song’s EQ."));
    }
  };
  return (
    <div className="grid min-w-0 gap-2">
      <p className="text-xs text-muted-foreground">{total === 1 ? "1 song" : `${total} songs`}</p>
      <ul className="grid min-w-0 divide-y rounded-xl border" data-testid="song-eq-list">
        {items.map(({ track, eq }) => {
          const mode = (live[track.id] ?? eq).mode;
          return (
            <li key={track.id} className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-2 p-3">
              <div className="grid min-w-0 flex-1 basis-48 gap-0.5">
                <p className="truncate text-sm font-medium">{track.title}</p>
                <p className="truncate text-xs text-muted-foreground">
                  {[track.artists.map((a) => a.name).join(", "), mode === "replace" ? "Instead of the default EQ" : "On top of the default EQ"].filter(Boolean).join(" · ")}
                </p>
              </div>
              <div className="flex shrink-0 gap-2">
                <Button type="button" variant="outline" size="sm" onClick={() => show({ trackId: track.id, title: track.title })} aria-label={`Edit the EQ of “${track.title}”`}>
                  Edit
                </Button>
                <Button type="button" variant="ghost" size="sm" onClick={() => void remove(track.id, track.title)} aria-label={`Remove the EQ of “${track.title}”`}>
                  Remove
                </Button>
              </div>
            </li>
          );
        })}
      </ul>
      {list.hasNextPage && (
        <div>
          <Button type="button" variant="outline" size="sm" onClick={() => void list.fetchNextPage()} disabled={list.isFetchingNextPage}>
            {list.isFetchingNextPage ? "Loading…" : "Show more"}
          </Button>
        </div>
      )}
    </div>
  );
}
