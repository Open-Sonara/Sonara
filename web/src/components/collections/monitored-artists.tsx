"use client";

import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Radar, RefreshCw } from "lucide-react";
import Link from "next/link";
import { type ReactNode, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { collectionKeys } from "@/lib/collections/api";
import { completionText } from "@/lib/collections/labels";
import { ACQUISITION_LABELS, CATALOG_STATE_LABELS, MODE_LABELS, type MonitoredArtist, monitoringApi, monitoringKeys, usageText } from "@/lib/collections/monitoring";
import { formatRelativeTime } from "@/lib/utils/format";
import { STOP_PROMISE } from "./monitor-artist";

/** A short intro and the person's usage under the page's `<h2>`. */
export function SectionIntro({ title, description, extra, testId }: { title: string; description: string; extra?: ReactNode; testId?: string }) {
  return (
    <div className="flex flex-wrap items-end justify-between gap-3" data-testid={testId}>
      <div className="grid max-w-2xl gap-1">
        <h2 className="text-lg font-semibold tracking-tight">{title}</h2>
        <p className="text-sm text-muted-foreground text-pretty">{description}</p>
      </div>
      {extra}
    </div>
  );
}

function refreshText(a: MonitoredArtist): string {
  if (a.catalog_state === "none" || a.catalog_state === "pending") return CATALOG_STATE_LABELS[a.catalog_state];
  const parts = [a.refreshed_at ? `Checked ${formatRelativeTime(a.refreshed_at)}` : "Not checked yet"];
  if (a.mode === "manual") parts.push("checked only when you ask");
  else if (a.next_refresh_at && !a.paused) parts.push(`next check ${formatRelativeTime(a.next_refresh_at)}`);
  return parts.join(" · ");
}

function ArtistRow({ artist, onStop }: { artist: MonitoredArtist; onStop: (a: MonitoredArtist) => void }) {
  const queryClient = useQueryClient();
  const refresh = useMutation({
    mutationFn: () => monitoringApi.refreshArtist(artist.artist_id as string),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: monitoringKeys.artists });
      toast.success(`Refreshing ${artist.name}’s discography within the catalog request budget.`);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t refresh the discography.")),
  });
  const meta = [MODE_LABELS[artist.mode] ?? artist.mode, artist.profile ? `Profile ${artist.profile.name}` : null, `Acquisition: ${ACQUISITION_LABELS[artist.acquisition_mode] ?? artist.acquisition_mode}`].filter(Boolean).join(" · ");
  return (
    <li className="grid gap-2 px-4 py-3 sm:flex sm:flex-wrap sm:items-center sm:justify-between" data-testid="monitored-artist">
      <div className="grid min-w-0 gap-0.5">
        {artist.artist_id ? (
          <Link href={`/artists/${artist.artist_id}`} className="truncate font-medium underline-offset-4 hover:underline focus-visible:underline">
            {artist.name}
          </Link>
        ) : (
          <span className="truncate font-medium">{artist.name}</span>
        )}
        <p className="text-xs text-muted-foreground">{meta}</p>
        <p className="text-xs text-muted-foreground">{refreshText(artist)}</p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {artist.paused && <ToneBadge tone="warning">Paused</ToneBadge>}
        {artist.catalog_state === "error" && <ToneBadge tone="bad">{CATALOG_STATE_LABELS.error}</ToneBadge>}
        {artist.catalog_state === "none" && <ToneBadge tone="neutral">{CATALOG_STATE_LABELS.none}</ToneBadge>}
        {artist.collection_id ? (
          <Link href={`/collections/${artist.collection_id}`} className="text-sm tabular-nums underline underline-offset-4" data-testid="monitored-artist-completion">
            {completionText({ completion: artist.completion, provisional: false })}
          </Link>
        ) : (
          <span className="text-sm text-muted-foreground" data-testid="monitored-artist-completion">
            Releases one by one
          </span>
        )}
        {artist.artist_id && artist.catalog_state !== "none" && (
          <Button variant="outline" size="sm" className="h-8" aria-label={`Refresh ${artist.name}`} onClick={() => refresh.mutate()} disabled={refresh.isPending}>
            <RefreshCw aria-hidden /> Refresh
          </Button>
        )}
        {artist.artist_id && (
          <Button variant="outline" size="sm" className="h-8" aria-label={`Stop monitoring ${artist.name}`} onClick={() => onStop(artist)}>
            Stop monitoring
          </Button>
        )}
      </div>
    </li>
  );
}

/** `/collections/artists`: the artists you monitor, how far along their collections are and when they were checked. */
export function MonitoredArtists() {
  const queryClient = useQueryClient();
  const [stopping, setStopping] = useState<MonitoredArtist | null>(null);
  const prefs = useQuery({ queryKey: monitoringKeys.preferences, queryFn: monitoringApi.preferences, retry: false });
  const list = useInfiniteQuery({
    queryKey: monitoringKeys.artists,
    queryFn: ({ pageParam }) => monitoringApi.monitoredArtists({ limit: 50, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  });
  const stop = useMutation({
    mutationFn: (a: MonitoredArtist) => monitoringApi.unmonitorArtist(a.artist_id as string),
    onSuccess: (_, a) => {
      void queryClient.invalidateQueries({ queryKey: collectionKeys.all });
      toast.success(`Stopped monitoring ${a.name}. Your music stays.`);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t stop monitoring.")),
  });
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  const server = prefs.data?.server;
  const usage = prefs.data ? usageText(prefs.data.usage.monitored_artists, prefs.data.server.max_monitored_artists_per_user, "monitored artists") : null;

  return (
    <div className="grid min-w-0 gap-4" data-testid="monitored-artists-page">
      <SectionIntro
        title="Monitored artists"
        description="Artists whose releases Sonara checks in the catalog. Each one has a collection that lists what you own and what’s missing."
        extra={usage && <p className="text-sm tabular-nums text-muted-foreground">{usage}</p>}
      />
      {server && !server.monitoring_enabled && (
        <p role="status" className="rounded-lg border border-warning/40 bg-warning/10 px-3 py-2 text-sm">
          Monitoring is turned off on this server, so no catalog is checked. An administrator can turn it on in{" "}
          <Link href="/collections/settings" className="underline underline-offset-4">
            Collections settings
          </Link>
          .
        </p>
      )}
      {list.isPending ? (
        <ListSkeleton rows={4} />
      ) : list.isError ? (
        <ErrorState error={list.error} title="Couldn’t load your monitored artists" onRetry={() => void list.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState
          icon={Radar}
          title="No monitored artists yet"
          description="Open an artist’s page and choose Monitor. Sonara then checks the catalog for their releases and lists what’s missing. Nothing is downloaded unless you ask for it."
        />
      ) : (
        <div className="grid gap-3">
          <ul className="divide-y rounded-2xl border bg-card" aria-label="Monitored artists">
            {items.map((a) => (
              <ArtistRow key={a.followed_artist_id} artist={a} onStop={setStopping} />
            ))}
          </ul>
          {list.hasNextPage && (
            <Button variant="outline" className="justify-self-center" onClick={() => void list.fetchNextPage()} disabled={list.isFetchingNextPage}>
              {list.isFetchingNextPage ? "Loading…" : "Show more"}
            </Button>
          )}
        </div>
      )}
      <ConfirmDialog
        open={stopping !== null}
        onOpenChange={(open) => !open && setStopping(null)}
        title={`Stop monitoring ${stopping?.name ?? "this artist"}?`}
        description={STOP_PROMISE}
        confirmLabel="Stop monitoring"
        onConfirm={() => (stopping ? stop.mutateAsync(stopping) : undefined)}
      />
    </div>
  );
}
