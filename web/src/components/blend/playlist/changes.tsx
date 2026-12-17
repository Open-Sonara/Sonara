"use client";

/**
 * Sonara Blend (Phase 42), W2: what changed with the current playlist: how many tracks came and left (the new ones are
 * marked "New" in the list), and the ones that left, read when asked (`GET /blends/{id}/snapshots/{s}/changes`).
 */
import { useQuery } from "@tanstack/react-query";
import { ChevronDown } from "lucide-react";
import { useState } from "react";
import { BlendTrackList } from "@/components/blend/shared/blend-track-list";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { ListSkeleton } from "@/components/ui/states";
import type { BlendPlaylistHead } from "@/lib/blend/items";
import { changesText, playlistApi, playlistKeys } from "@/lib/blend/playlist";
import { formatDate } from "@/lib/utils/format";
import { cn } from "@/lib/utils";
import { QueryProblem } from "../music/page-parts";

export function PlaylistChanges({ blendId, head, className }: { blendId: string; head: BlendPlaylistHead; className?: string }) {
  const [open, setOpen] = useState(false);
  const words = changesText(head);
  if (!words) return null;
  return (
    <Collapsible open={open} onOpenChange={setOpen} className={cn("grid min-w-0 gap-2", className)} data-testid="blend-changes">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <p className="text-sm text-muted-foreground">{words}</p>
        {(head.left ?? 0) > 0 && (
          <CollapsibleTrigger asChild>
            <Button variant="ghost" size="xs" className="gap-1">
              <ChevronDown aria-hidden className={cn("motion-safe:transition-transform", open && "rotate-180")} />
              {open ? "Hide the tracks that left" : "Show the tracks that left"}
            </Button>
          </CollapsibleTrigger>
        )}
      </div>
      <CollapsibleContent>{open && <LeftTracks blendId={blendId} head={head} />}</CollapsibleContent>
    </Collapsible>
  );
}

function LeftTracks({ blendId, head }: { blendId: string; head: BlendPlaylistHead }) {
  const changes = useQuery({ queryKey: playlistKeys.changes(blendId, head.id), queryFn: () => playlistApi.changes(blendId, head.id) });
  if (changes.isPending) return <ListSkeleton rows={3} />;
  if (changes.isError) return <QueryProblem error={changes.error} title="Couldn’t load what changed" onRetry={() => void changes.refetch()} />;
  const left = changes.data.left;
  return (
    <div className="grid gap-2">
      {changes.data.previous && <p className="text-xs text-muted-foreground">Compared with the playlist of {formatDate(changes.data.previous.created_at)}.</p>}
      <BlendTrackList
        items={left.items}
        label="Tracks that left with this playlist"
        blendId={blendId}
        hidden={left.hidden}
        skipped={left.skipped}
        markNew={false}
        selectable={false}
        empty={<p className="text-sm text-muted-foreground">None of the tracks that left are ones you can see.</p>}
        testId="blend-left-tracks"
      />
    </div>
  );
}
