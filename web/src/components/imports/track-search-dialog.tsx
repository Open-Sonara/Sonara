"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Search } from "lucide-react";
import { useState } from "react";
import { Artwork } from "@/components/player/artwork";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { searchApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import type { ApiTrack } from "@/lib/api/types";
import { formatLabel } from "@/lib/library/track-mapping";
import { formatDuration } from "@/lib/utils/format";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";

/** Search the whole library and pick one track (import matching). */
export function TrackSearchDialog({
  open,
  onOpenChange,
  title,
  initialQuery,
  onSelect,
  busy,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  initialQuery: string;
  onSelect: (track: ApiTrack) => void;
  busy?: boolean;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90dvh] overflow-hidden sm:max-w-lg">
        {open && <SearchBody title={title} initialQuery={initialQuery} onSelect={onSelect} busy={busy} />}
      </DialogContent>
    </Dialog>
  );
}

function SearchBody({ title, initialQuery, onSelect, busy }: { title: string; initialQuery: string; onSelect: (track: ApiTrack) => void; busy?: boolean }) {
  const [text, setText] = useState(initialQuery);
  const q = useDebouncedValue(text.trim(), 250);
  const results = useQuery({
    queryKey: queryKeys.search(q),
    queryFn: ({ signal }) => searchApi.search(q, 20, signal),
    enabled: q.length > 0,
    placeholderData: keepPreviousData,
  });
  const tracks = results.data?.tracks ?? [];
  return (
    <div className="grid min-h-0 gap-3">
      <DialogHeader>
        <DialogTitle>Choose a track</DialogTitle>
        <DialogDescription>
          For “{title}”. Search your whole library and pick the right recording.
        </DialogDescription>
      </DialogHeader>
      <div className="relative">
        <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
        <Input type="search" aria-label="Search your library" value={text} onChange={(e) => setText(e.target.value)} className="pl-8" autoFocus />
      </div>
      <div className="scrollbar-thin -mx-1 max-h-[55dvh] min-h-24 overflow-y-auto px-1" aria-live="polite">
        {!q ? (
          <p className="py-6 text-center text-sm text-muted-foreground">Type a title or artist.</p>
        ) : results.isPending ? (
          <div className="grid gap-2" aria-hidden>
            {Array.from({ length: 4 }, (_, i) => (
              <Skeleton key={i} className="h-12" />
            ))}
          </div>
        ) : results.isError ? (
          <ErrorState error={results.error} title="Search failed" onRetry={() => void results.refetch()} />
        ) : tracks.length === 0 ? (
          <p className="py-6 text-center text-sm text-muted-foreground">No tracks match “{q}”.</p>
        ) : (
          <ul className="grid gap-1" aria-label="Search results">
            {tracks.map((track) => {
              const artists = track.artists.map((a) => a.name).join(", ");
              return (
                <li key={track.id} className="flex min-w-0 items-center gap-3 rounded-lg px-2 py-1.5 hover:bg-accent/60">
                  <Artwork src={track.artwork_url} size={64} className="size-10" sizes="40px" />
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-sm font-medium">{track.title}</p>
                    <p className="truncate text-xs text-muted-foreground">
                      {artists}
                      {track.album ? ` · ${track.album.title}` : ""} · {formatDuration(track.duration_ms / 1000)} · {formatLabel(track.format)}
                    </p>
                  </div>
                  <Button size="sm" variant="outline" disabled={busy} onClick={() => onSelect(track)} aria-label={`Select ${track.title} by ${artists}`}>
                    Select
                  </Button>
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </div>
  );
}
