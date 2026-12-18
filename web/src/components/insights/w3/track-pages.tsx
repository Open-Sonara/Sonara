"use client";

/**
 * Sonara Insights (Phase 43): the tracks behind a number: a page at a time, with Play, Shuffle, "Save as playlist" and what
 * the library's lists can do with a selection. What isn't in the library any more stays as a line without a player.
 */
import { useMutation } from "@tanstack/react-query";
import { ListPlus, Play, Shuffle } from "lucide-react";
import { type ReactNode, useMemo, useState } from "react";
import { toast } from "sonner";
import { TrackRow } from "@/components/library/track-list";
import { SelectCheckbox, SelectionToolbar, useTrackSelection } from "@/components/library/track-selection";
import { useCanEditMetadata } from "@/components/metadata/use-metadata-actions";
import { SaveDialog } from "@/components/timemachine/shared/item-actions";
import { Button } from "@/components/ui/button";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { playlistsApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import type { ApiTrack } from "@/lib/api/types";
import { GATHER_MOST, gatherRows, type ListedTrack, type TrackSource, useTrackPages } from "@/lib/insights/w3/hooks";
import { plural } from "@/lib/insights/w3/words";
import { playTracks } from "@/lib/library/play";
import { isPlayable } from "@/lib/library/track-mapping";
import { useCanCreatePlaylists } from "@/lib/library/use-playlists";
import { formatCount } from "@/lib/stats/stats";
import { formatBytes, formatDate } from "@/lib/utils/format";
import { Quiet } from "./parts";

function rowNote(row: ListedTrack): ReactNode {
  const said = [row.notes.join(" "), row.size !== null ? formatBytes(row.size) : "", row.plays !== null ? (row.plays === 0 ? "Never played by you" : `${plural(row.plays, "play")} by you`) : "", row.lastPlayed ? `last on ${formatDate(row.lastPlayed)}` : ""];
  return said.filter(Boolean).join(" · ") || null;
}

/** Plays a list from its start: the first tracks of it, when it's longer than a queue should be. */
function PlayButtons({ load, label, contextId, total, loaded }: { load: TrackSource<unknown>["load"]; label: string; contextId: string; total: number | null; loaded: ListedTrack[] }) {
  const canCreate = useCanCreatePlaylists();
  const [saving, setSaving] = useState(false);
  const whole = total !== null && loaded.length >= total;
  const play = useMutation({
    mutationFn: async (shuffle: boolean) => ({ shuffle, rows: whole ? loaded : await gatherRows(load, false) }),
    onSuccess: ({ shuffle, rows }) => {
      const tracks = rows.flatMap((r) => r.track ?? []);
      if (tracks.length === 0) toast.error("None of these tracks can be played now.");
      else playTracks(tracks, 0, { context: { type: "insights", id: contextId }, shuffle });
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t load the tracks.")),
  });
  const long = total === null || total > GATHER_MOST;
  const count = total === null ? loaded.length : Math.min(total, GATHER_MOST);
  const nothing = !loaded.some((r) => r.track && isPlayable(r.track));
  return (
    <div className="grid gap-2">
      <div className="flex flex-wrap gap-2">
        <Button onClick={() => play.mutate(false)} disabled={play.isPending || nothing} aria-label={`Play ${label}`}>
          <Play fill="currentColor" aria-hidden /> {play.isPending ? "Loading…" : "Play"}
        </Button>
        <Button variant="outline" onClick={() => play.mutate(true)} disabled={play.isPending || nothing} aria-label={`Shuffle ${label}`}>
          <Shuffle aria-hidden /> Shuffle
        </Button>
        {canCreate && (
          <Button variant="outline" onClick={() => setSaving(true)} disabled={nothing} data-testid="insights-save-playlist">
            <ListPlus aria-hidden /> Save as playlist
          </Button>
        )}
      </div>
      {long && <p className="text-xs text-muted-foreground">Play, Shuffle and the playlist take the first {formatCount(GATHER_MOST)} in this order.</p>}
      {saving && (
        <SaveDialog
          open
          onOpenChange={setSaving}
          initialName={label}
          tracks={count}
          leftOut={0}
          note={long ? `The first ${formatCount(GATHER_MOST)} tracks, in this order.` : undefined}
          testIdPrefix="insights"
          save={async (name) => {
            const rows = await gatherRows(load, true);
            const ids = [...new Set(rows.flatMap((r) => r.trackId ?? []))];
            if (ids.length === 0) throw new Error("None of these tracks are in your library now.");
            const made = await playlistsApi.create({ name, track_ids: ids });
            return { playlist_id: made.id, name: made.name, added: ids.length, left_out: rows.length - ids.length };
          }}
        />
      )}
    </div>
  );
}

export interface TrackPagesProps<T> {
  source: TrackSource<T>;
  /** What the list is, for the buttons and a new playlist: "Never played". */
  label: string;
  contextId: string;
  empty: string;
  /** Beside the number of tracks: the order. */
  order?: ReactNode;
  /** Between the buttons and the list; `total` is how many there are. */
  children?: (known: { total: number | null; more: T }) => ReactNode;
  /** Under a row. */
  below?: (track: ApiTrack) => ReactNode;
}

export function TrackPages<T>({ source, label, contextId, empty, order, children, below }: TrackPagesProps<T>) {
  const list = useTrackPages(source);
  const canEdit = useCanEditMetadata();
  const rows = useMemo(() => list.data?.pages.flatMap((p) => p.rows) ?? [], [list.data]);
  const tracks = useMemo(() => rows.flatMap((r) => r.track ?? []), [rows]);
  const ids = useMemo(() => tracks.map((t) => t.id), [tracks]);
  const selection = useTrackSelection(ids);
  if (list.isPending)
    return (
      <LoadingRegion label="Loading the tracks">
        <ListSkeleton rows={8} />
      </LoadingRegion>
    );
  if (list.data === undefined) return <ErrorState error={list.error} title="Couldn’t load the tracks" onRetry={() => void list.refetch()} />;
  const first = list.data.pages[0];
  const total = first.total;
  return (
    <div className="grid min-w-0 grid-cols-1 gap-4" data-testid="insights-tracks">
      {rows.length > 0 && <PlayButtons load={source.load} label={label} contextId={contextId} total={total} loaded={rows} />}
      {children?.({ total, more: first.more })}
      {rows.length === 0 ? (
        <Quiet>{empty}</Quiet>
      ) : (
        <div className="grid min-w-0 gap-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-sm text-muted-foreground" role="status">
              {total === null || total <= rows.length ? plural(rows.length, "track") : `${formatCount(rows.length)} of ${plural(total, "track")}`}
            </p>
            {order}
          </div>
          {canEdit && <SelectionToolbar selection={selection} tracks={tracks} total={tracks.length} />}
          <div role="list" aria-label={label} className="grid min-w-0 gap-0.5">
            {rows.map((row, index) => {
              const { track } = row;
              if (!track)
                return (
                  <div key={`${row.key}-${index}`} role="listitem" className="grid min-w-0 gap-0.5 px-2 py-2 text-sm text-muted-foreground">
                    <span className="min-w-0 break-words">
                      {row.title}
                      {row.artist && ` · ${row.artist}`}
                    </span>
                    <span className="text-xs">Not in your library any more</span>
                  </div>
                );
              return (
                <TrackRow
                  key={`${row.key}-${index}`}
                  track={track}
                  number={index + 1}
                  onPlay={() => playTracks(tracks, tracks.indexOf(track), { context: { type: "insights", id: contextId } })}
                  showAlbum
                  showArtwork
                  selected={canEdit && selection.isSelected(track.id)}
                  leading={canEdit ? <SelectCheckbox selection={selection} id={track.id} label={track.title} /> : undefined}
                  note={rowNote(row)}
                  below={below?.(track)}
                />
              );
            })}
          </div>
          {list.isFetchNextPageError && <ErrorState error={list.error} title="Couldn’t load more" />}
          {list.hasNextPage && (
            <Button variant="outline" className="justify-self-start" onClick={() => void list.fetchNextPage()} disabled={list.isFetchingNextPage} data-testid="insights-more-tracks">
              {list.isFetchingNextPage ? "Loading…" : "Show more"}
            </Button>
          )}
        </div>
      )}
    </div>
  );
}
