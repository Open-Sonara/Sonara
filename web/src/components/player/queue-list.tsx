"use client";

import { ArrowDown, ArrowUp, ListMusic, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/states";
import { artistNames, type QueueEntry } from "@/lib/player/types";
import { formatDuration } from "@/lib/utils/format";
import { cn } from "@/lib/utils";
import { usePlayerStore } from "@/stores/player-store";
import { Artwork } from "./artwork";
import { ModuleSlot } from "@/components/modules/slots";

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
  return (
    <li
      className={cn(
        "group flex items-center gap-3 rounded-lg px-2 py-1.5 transition-colors duration-150 hover:bg-accent/60",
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
        <div className="flex items-center opacity-100 transition-opacity duration-150 md:opacity-0 md:group-focus-visible:opacity-100 md:group-has-[:focus-visible]:opacity-100 md:group-hover:opacity-100">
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
}

export function QueueList({ className }: { className?: string }) {
  const queue = usePlayerStore((s) => s.queue);
  const index = usePlayerStore((s) => s.index);
  const clearQueue = usePlayerStore((s) => s.clearQueue);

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
        <section aria-labelledby="queue-now" className="grid gap-1">
          <h3 id="queue-now" className="px-2 text-xs font-semibold uppercase tracking-[0.08em] text-muted-foreground">
            Now playing
          </h3>
          <ul>
            <QueueRow entry={current} position={index} current canMoveUp={false} canMoveDown={false} />
          </ul>
        </section>
      )}
      <section aria-labelledby="queue-next" className="grid gap-1">
        <div className="flex items-center justify-between px-2">
          <h3 id="queue-next" className="text-xs font-semibold uppercase tracking-[0.08em] text-muted-foreground">
            Up next
          </h3>
          <Button variant="ghost" size="xs" onClick={clearQueue}>
            Clear queue
          </Button>
        </div>
        {upNext.length === 0 ? (
          <p className="px-2 py-3 text-sm text-muted-foreground">Nothing queued after this track.</p>
        ) : (
          <ol className="grid gap-0.5">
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
