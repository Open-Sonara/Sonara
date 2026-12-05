"use client";

import { useQuery } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, ListMusic, ListStart, Play, X } from "lucide-react";
import { contextKit } from "@/components/library/menu-kit";
import { TrackMenuItems } from "@/components/library/track-menu";
import { Button } from "@/components/ui/button";
import { ContextMenu, ContextMenuContent, ContextMenuItem, ContextMenuLabel, ContextMenuSeparator, ContextMenuTrigger } from "@/components/ui/context-menu";
import { EmptyState } from "@/components/ui/states";
import { tracksApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import { artistNames, type QueueEntry } from "@/lib/player/types";
import { formatDuration } from "@/lib/utils/format";
import { cn } from "@/lib/utils";
import { usePlayerStore } from "@/stores/player-store";
import { Artwork } from "./artwork";
import { ModuleSlot } from "@/components/modules/slots";

/** The track's own actions (radio, artist, album, playlists, like, rating…), read from the library when the menu opens. */
function QueuedTrackItems({ id }: { id: string }) {
  const track = useQuery({ queryKey: queryKeys.track(id), queryFn: () => tracksApi.get(id), staleTime: 60_000 });
  if (track.isPending) return <ContextMenuLabel className="font-normal text-muted-foreground">Loading…</ContextMenuLabel>;
  if (track.isError) return <ContextMenuLabel className="font-normal text-muted-foreground">This track isn’t in the library any more.</ContextMenuLabel>;
  return <TrackMenuItems kit={contextKit} track={track.data} inQueue />;
}

function QueueRow({
  entry,
  position,
  current,
  canMoveUp,
  canMoveDown,
}: {
  entry: QueueEntry;
  position: number;
  current?: boolean;
  canMoveUp: boolean;
  canMoveDown: boolean;
}) {
  const { jumpTo, removeFromQueue, moveInQueue } = usePlayerStore.getState();
  const row = (
    <li
      className={cn(
        "group flex min-w-0 items-center gap-3 rounded-lg px-2 py-1.5 transition-colors duration-150 hover:bg-accent/60",
        current && "bg-accent/60",
      )}
      aria-current={current ? "true" : undefined}
    >
      <button
        type="button"
        onClick={() => jumpTo(position)}
        className="flex min-w-0 flex-1 items-center gap-3 rounded-md text-left outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        <span className="sr-only">Play </span>
        <Artwork src={entry.track.artwork_url} size={64} className="size-10" sizes="40px" />
        <span className="min-w-0 flex-1">
          <span className={cn("block truncate text-sm font-medium", current && "text-brand-text")}>{entry.track.title}</span>
          <span className="block truncate text-xs text-muted-foreground">
            <span className="sr-only">by </span>
            {artistNames(entry.track)}
          </span>
        </span>
        <span className="font-mono text-xs tabular-nums text-muted-foreground" aria-hidden>
          {formatDuration(entry.track.duration_ms / 1000)}
        </span>
      </button>
      {!current && (
        <div className="flex items-center opacity-100 transition-opacity duration-150 md:opacity-0 md:group-focus-visible:opacity-100 md:group-has-[:focus-visible]:opacity-100 md:group-hover:opacity-100 md:pointer-coarse:opacity-100">
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label={`Move ${entry.track.title} up`}
            disabled={!canMoveUp}
            onClick={() => moveInQueue(position, position - 1)}
          >
            <ArrowUp aria-hidden />
          </Button>
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label={`Move ${entry.track.title} down`}
            disabled={!canMoveDown}
            onClick={() => moveInQueue(position, position + 1)}
          >
            <ArrowDown aria-hidden />
          </Button>
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label={`Remove ${entry.track.title} from the queue`}
            onClick={() => removeFromQueue(entry.uid)}
          >
            <X aria-hidden />
          </Button>
        </div>
      )}
    </li>
  );
  // Right-click (or the menu key, or a long press) for the queue's own actions and the track's.
  return (
    <ContextMenu>
      <ContextMenuTrigger asChild>{row}</ContextMenuTrigger>
      <ContextMenuContent className="w-56" data-testid="queue-menu">
        {!current && (
          <>
            <ContextMenuItem onSelect={() => jumpTo(position)}>
              <Play aria-hidden /> Play now
            </ContextMenuItem>
            <ContextMenuItem onSelect={() => moveInQueue(position, usePlayerStore.getState().index + 1)}>
              <ListStart aria-hidden /> Play next
            </ContextMenuItem>
            <ContextMenuItem onSelect={() => removeFromQueue(entry.uid)}>
              <X aria-hidden /> Remove from queue
            </ContextMenuItem>
            <ContextMenuSeparator />
          </>
        )}
        <QueuedTrackItems id={entry.track.id} />
      </ContextMenuContent>
    </ContextMenu>
  );
}

/** Grid items are as wide as their longest title unless told otherwise (`min-w-0`): long titles truncate instead of
 *  pushing the row's buttons out of a narrow panel or a phone's screen. */
export function QueueList({ className }: { className?: string }) {
  const queue = usePlayerStore((s) => s.queue);
  const index = usePlayerStore((s) => s.index);
  const clearUpcoming = usePlayerStore((s) => s.clearUpcoming);

  if (queue.length === 0) {
    return (
      <div className={cn("grid gap-5", className)}>
        <ModuleSlot slot="queue.top" />
        <EmptyState icon={ListMusic} title="Your queue is empty" description="Tracks you play or add to the queue appear here." />
      </div>
    );
  }

  const current = queue[index];
  const upNext = queue.slice(index + 1);

  return (
    <div className={cn("grid gap-5", className)}>
      <ModuleSlot slot="queue.top" />
      {current && (
        <section aria-labelledby="queue-now" className="grid min-w-0 gap-1">
          <h3 id="queue-now" className="px-2 text-xs font-semibold uppercase tracking-[0.08em] text-muted-foreground">
            Now playing
          </h3>
          <ul className="min-w-0">
            <QueueRow entry={current} position={index} current canMoveUp={false} canMoveDown={false} />
          </ul>
        </section>
      )}
      <section aria-labelledby="queue-next" className="grid min-w-0 gap-1">
        <div className="flex items-center justify-between px-2">
          <h3 id="queue-next" className="text-xs font-semibold uppercase tracking-[0.08em] text-muted-foreground">
            Up next
          </h3>
          {/* Clears what's coming up; the song playing goes on. */}
          {upNext.length > 0 && (
            <Button variant="ghost" size="xs" onClick={clearUpcoming}>
              Clear queue
            </Button>
          )}
        </div>
        {upNext.length === 0 ? (
          <p className="px-2 py-3 text-sm text-muted-foreground">Nothing queued after this track.</p>
        ) : (
          <ol className="grid min-w-0 gap-0.5">
            {upNext.map((entry, i) => {
              const position = index + 1 + i;
              return (
                <QueueRow
                  key={entry.uid}
                  entry={entry}
                  position={position}
                  canMoveUp={position > index + 1}
                  canMoveDown={position < queue.length - 1}
                />
              );
            })}
          </ol>
        )}
      </section>
    </div>
  );
}
