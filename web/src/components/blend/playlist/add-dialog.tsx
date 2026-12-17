"use client";

/**
 * Sonara Blend (Phase 42), W2: find tracks in the library and add them to a Blend's playlist (people with `curate`: they
 * come in at once, in "Added by people") or suggest them (people with `suggest`: the Blend decides).
 */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Search } from "lucide-react";
import { useId, useState } from "react";
import { toast } from "sonner";
import { Artwork } from "@/components/player/artwork";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { searchApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import type { ApiTrack } from "@/lib/api/types";
import { blendKeys } from "@/lib/blend/keys";
import { playlistApi, playlistKeys } from "@/lib/blend/playlist";
import { votesApi } from "@/lib/blend/votes";
import { formatDuration } from "@/lib/utils/format";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { problemText } from "./track-dialogs";

/** The recording key of a library track. */
export const trackKey = (track: Pick<ApiTrack, "id">) => `t:${track.id}`;

export function AddTracksDialog({ open, onOpenChange, blendId, curate, inPlaylist }: { open: boolean; onOpenChange: (open: boolean) => void; blendId: string; curate: boolean; inPlaylist: ReadonlySet<string> }) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90dvh] overflow-hidden sm:max-w-lg">{open && <AddBody blendId={blendId} curate={curate} inPlaylist={inPlaylist} />}</DialogContent>
    </Dialog>
  );
}

function AddBody({ blendId, curate, inPlaylist }: { blendId: string; curate: boolean; inPlaylist: ReadonlySet<string> }) {
  const ids = useId();
  const queryClient = useQueryClient();
  const [text, setText] = useState("");
  const [hideName, setHideName] = useState(false);
  const [done, setDone] = useState<Map<string, string>>(new Map());
  const q = useDebouncedValue(text.trim(), 250);
  const results = useQuery({
    queryKey: queryKeys.search(q),
    queryFn: ({ signal }) => searchApi.search(q, 20, signal),
    enabled: q.length > 0,
    placeholderData: keepPreviousData,
  });
  const tracks = results.data?.tracks ?? [];
  const mark = (key: string, words: string) => setDone((m) => new Map(m).set(key, words));
  const add = useMutation({
    mutationFn: async (track: ApiTrack) => {
      const key = trackKey(track);
      if (curate) {
        const { skipped, ...curated } = await playlistApi.add(blendId, { recording_keys: [key], hide_name: hideName });
        queryClient.setQueryData(playlistKeys.curated(blendId), curated);
        return { key, skipped: skipped.find((s) => s.key === key)?.reason ?? null, approved: true };
      }
      const row = await votesApi.suggest(blendId, { recording_key: key, hide_name: hideName });
      return { key, skipped: null, approved: row.status === "approved" };
    },
    onSuccess: ({ key, skipped, approved }, track) => {
      if (skipped) {
        toast.error(`“${track.title}” can’t come in: ${skipped}`);
        mark(key, "Can’t come in");
        return;
      }
      mark(key, curate ? "Added" : approved ? "Approved" : "Suggested");
      toast.success(curate ? `“${track.title}” is in the playlist.` : approved ? `“${track.title}” is in the playlist.` : `“${track.title}” is suggested.`);
      void queryClient.invalidateQueries({ queryKey: blendKeys.tracks(blendId) });
      void queryClient.invalidateQueries({ queryKey: blendKeys.votes(blendId) });
    },
    onError: (error) => toast.error(problemText(error, curate ? "Couldn’t add it." : "Couldn’t suggest it.")),
  });
  const verb = curate ? "Add" : "Suggest";
  return (
    <div className="grid min-h-0 gap-3">
      <DialogHeader>
        <DialogTitle>{curate ? "Add tracks" : "Suggest tracks"}</DialogTitle>
        <DialogDescription>
          {curate
            ? "Tracks you add come in at once, under “Added by people”, and stay until someone removes them."
            : "The Blend decides about what you suggest, in Votes and suggestions."}{" "}
          Everyone in the Blend sees them, as far as their library allows.
        </DialogDescription>
      </DialogHeader>
      <div className="relative">
        <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
        <Input type="search" aria-label="Search the library" value={text} onChange={(e) => setText(e.target.value)} className="pl-8" autoFocus />
      </div>
      <div className="flex items-center gap-2">
        <Checkbox id={`${ids}-hide`} checked={hideName} onCheckedChange={(v) => setHideName(v === true)} />
        <Label htmlFor={`${ids}-hide`} className="font-normal">
          Without my name
        </Label>
      </div>
      <div className="scrollbar-thin -mx-1 max-h-[50dvh] min-h-24 overflow-y-auto px-1" aria-live="polite">
        {!q ? (
          <p className="py-6 text-center text-sm text-muted-foreground">Type a title or an artist.</p>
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
              const key = trackKey(track);
              const artists = track.artists.map((a) => a.name).join(", ");
              const state = done.get(key) ?? (inPlaylist.has(key) ? "In the playlist" : null);
              return (
                <li key={track.id} className="flex min-w-0 items-center gap-3 rounded-lg px-2 py-1.5 hover:bg-accent/60">
                  <Artwork src={track.artwork_url} size={64} className="size-10" sizes="40px" />
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-sm font-medium">{track.title}</p>
                    <p className="truncate text-xs text-muted-foreground">
                      {artists}
                      {track.album ? ` · ${track.album.title}` : ""} · {formatDuration(track.duration_ms / 1000)}
                    </p>
                  </div>
                  {state ? (
                    <span className="shrink-0 text-xs text-muted-foreground">{state}</span>
                  ) : (
                    <Button size="sm" variant="outline" disabled={add.isPending} onClick={() => add.mutate(track)} aria-label={`${verb} ${track.title} by ${artists}`}>
                      {verb}
                    </Button>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </div>
  );
}
