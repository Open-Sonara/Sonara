"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ExternalLink, FileDown, ListMusic, RefreshCw, Rss } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import { NewSubscriptionDialog } from "@/components/subscriptions/new-subscription-dialog";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { importsApi, spotifyApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import type { SpotifyPlaylist } from "@/lib/api/types";
import { MONITOR_RESTRICTION, playlistOwnerLabel, spotifyErrorMessage } from "@/lib/integrations/spotify";
import { cn } from "@/lib/utils";

const RESTRICTION_ID = "spotify-playlist-restriction";

function PlaylistRow({
  playlist,
  importing,
  busy,
  onImport,
  onMonitor,
}: {
  playlist: SpotifyPlaylist;
  importing: boolean;
  busy: boolean;
  onImport: () => void;
  onMonitor: () => void;
}) {
  const blocked = !playlist.can_monitor;
  const meta = [
    playlistOwnerLabel(playlist),
    playlist.track_count === null ? null : `${playlist.track_count.toLocaleString()} track${playlist.track_count === 1 ? "" : "s"}`,
  ]
    .filter(Boolean)
    .join(" · ");
  return (
    <li
      className={cn("flex flex-wrap items-center gap-x-3 gap-y-2 rounded-xl border bg-background/40 px-3 py-2.5", blocked && "bg-muted/30")}
      data-testid="spotify-playlist"
      data-restricted={blocked || undefined}
    >
      {/* Cover art is not shown: the gateway's CSP only allows images from Sonara itself. */}
      <span className={cn("grid size-10 shrink-0 place-items-center rounded-lg bg-muted text-muted-foreground", blocked && "opacity-60")} aria-hidden>
        <ListMusic className="size-5" />
      </span>
      <div className={cn("grid min-w-0 flex-1 basis-40 gap-0.5", blocked && "opacity-60")}>
        <span className="flex min-w-0 items-center gap-1.5">
          <span className="truncate text-sm font-medium" title={playlist.name}>
            {playlist.name}
          </span>
          <a
            href={playlist.url}
            target="_blank"
            rel="noopener noreferrer"
            className="shrink-0 rounded-sm text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
            aria-label={`Open “${playlist.name}” on Spotify`}
          >
            <ExternalLink className="size-3.5" aria-hidden />
          </a>
        </span>
        <span className="truncate text-xs text-muted-foreground">
          {meta}
          {blocked && " · followed, can’t be read"}
        </span>
      </div>
      <div className="flex shrink-0 gap-2">
        <Button
          type="button"
          size="sm"
          variant="outline"
          disabled={blocked || busy}
          aria-describedby={blocked ? RESTRICTION_ID : undefined}
          onClick={onImport}
        >
          <FileDown aria-hidden /> {importing ? "Importing…" : "Import"}
        </Button>
        <Button type="button" size="sm" variant="outline" disabled={blocked} aria-describedby={blocked ? RESTRICTION_ID : undefined} onClick={onMonitor}>
          <Rss aria-hidden /> Monitor
        </Button>
      </div>
    </li>
  );
}

/** The signed-in user's Spotify playlists, with one-time import and monitoring. */
export function SpotifyPlaylists() {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [monitor, setMonitor] = useState<SpotifyPlaylist | null>(null);
  const playlists = useQuery({
    queryKey: queryKeys.spotifyPlaylists,
    queryFn: async () => {
      try {
        return await spotifyApi.playlists();
      } catch (error) {
        // A revoked or expired connection flips the account to "error"; refresh the status card.
        void queryClient.invalidateQueries({ queryKey: queryKeys.spotifyStatus });
        throw error;
      }
    },
    retry: false,
  });
  const importPlaylist = useMutation({
    mutationFn: (playlist: SpotifyPlaylist) => importsApi.spotify({ url: playlist.url }),
    onSuccess: (created) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.imports });
      toast.success(`Importing “${created.name}”`);
      router.push(`/imports/${created.id}`);
    },
    onError: (error) => toast.error(spotifyErrorMessage(error, "Couldn’t import that playlist.")),
  });

  if (playlists.isPending) return <ListSkeleton rows={4} />;
  if (playlists.isError) {
    return (
      <ErrorState
        error={new Error(spotifyErrorMessage(playlists.error, "Spotify didn’t return your playlists."))}
        title="Couldn’t load your Spotify playlists"
        onRetry={() => void playlists.refetch()}
      />
    );
  }

  const items = [...playlists.data.items].sort((a, b) => Number(b.can_monitor) - Number(a.can_monitor));
  const readable = items.filter((p) => p.can_monitor).length;
  const blocked = items.length - readable;

  if (items.length === 0) {
    return <EmptyState icon={ListMusic} title="No playlists on this Spotify account" description="Playlists you create or follow on Spotify appear here." />;
  }

  return (
    <div className="grid min-w-0 gap-3" data-testid="spotify-playlists">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm text-muted-foreground">
          {items.length.toLocaleString()} playlist{items.length === 1 ? "" : "s"} · {readable.toLocaleString()} can be imported or monitored
        </p>
        <Button type="button" size="sm" variant="ghost" onClick={() => void playlists.refetch()} disabled={playlists.isFetching}>
          <RefreshCw className={cn(playlists.isFetching && "animate-spin")} aria-hidden /> Refresh
        </Button>
      </div>
      {blocked > 0 && (
        <p id={RESTRICTION_ID} className="rounded-lg border bg-background/40 px-3 py-2 text-xs text-muted-foreground">
          {MONITOR_RESTRICTION}
        </p>
      )}
      <ul className="grid gap-2">
        {items.map((playlist) => (
          <PlaylistRow
            key={playlist.id}
            playlist={playlist}
            importing={importPlaylist.isPending && importPlaylist.variables?.id === playlist.id}
            busy={importPlaylist.isPending}
            onImport={() => importPlaylist.mutate(playlist)}
            onMonitor={() => setMonitor(playlist)}
          />
        ))}
      </ul>
      <NewSubscriptionDialog
        open={monitor !== null}
        onOpenChange={(open) => !open && setMonitor(null)}
        initialUrl={monitor?.url}
        initialName={monitor?.name}
      />
    </div>
  );
}
