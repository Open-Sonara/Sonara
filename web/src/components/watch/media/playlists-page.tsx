"use client";

/**
 * Sonara Watch (Phase 37), WM: `/watch/playlists` (§53.21). Your playlist subscriptions as Watch follows them: what
 * changed in each sync, and what happens with new songs (notifications, the wishlist, downloads through the shared
 * limit, syncing into one of your own playlists, a separate playlist of new finds). Removals never delete music.
 * Owned by WM.
 */
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, ExternalLink, ListMusic } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { ToneBadge } from "@/components/ui/tone-badge";
import { playlistsApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import { watchKeys } from "@/lib/watch/api";
import {
  PLAYLIST_ACQUISITION_INFO,
  changeSummary,
  describeChange,
  externalPlaylistsApi,
  mediaKeys,
  providerLabel,
  type PlaylistAcquisitionMode,
  type PlaylistChange,
  type WatchedPlaylist,
  type WatchedPlaylistPatch,
} from "@/lib/watch/media";

const OWN_COPY = "own-copy";

function ChangeRun({ change }: { change: PlaylistChange }) {
  const summary = changeSummary(change.counts);
  let headline: string;
  if (change.state === "failed") headline = change.availability === "unavailable" ? "The source no longer lists this playlist (private or deleted)" : `The sync failed${change.error ? `: ${change.error}` : ""}`;
  else if (change.availability === "available_again") headline = summary ? `Available again; ${summary}` : "Available again";
  else headline = summary || "No changes";
  return (
    <li className="grid gap-1 py-3" data-testid="playlist-change">
      <p className="text-sm">
        <span className="font-medium">{headline.charAt(0).toUpperCase() + headline.slice(1)}</span>
        <span className="text-muted-foreground"> · {formatDateTime(change.at)}</span>
      </p>
      {change.items.length > 0 && (
        <ul className="grid gap-0.5 text-xs text-muted-foreground">
          {change.items.map((item, i) => (
            <li key={`${item.kind}-${item.entry_id ?? item.field ?? i}-${i}`}>{describeChange(item)}</li>
          ))}
        </ul>
      )}
    </li>
  );
}

export function ChangeHistory({ subscriptionId }: { subscriptionId: string }) {
  const history = useInfiniteQuery({
    queryKey: mediaKeys.changes(subscriptionId),
    queryFn: ({ pageParam }) => externalPlaylistsApi.changes(subscriptionId, pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  });
  if (history.isPending) {
    return (
      <LoadingRegion label="Loading the change history">
        <ListSkeleton rows={2} />
      </LoadingRegion>
    );
  }
  if (history.isError) return <ErrorState error={history.error} title="Couldn’t load the change history" onRetry={() => void history.refetch()} />;
  const runs = history.data.pages.flatMap((p) => p.items);
  if (runs.length === 0) return <p className="text-sm text-muted-foreground">No syncs yet.</p>;
  return (
    <div className="grid gap-2">
      <ul className="divide-y" aria-label="Change history">
        {runs.map((run) => (
          <ChangeRun key={run.run_id} change={run} />
        ))}
      </ul>
      {history.hasNextPage && (
        <div>
          <Button size="sm" variant="outline" disabled={history.isFetchingNextPage} onClick={() => void history.fetchNextPage()}>
            Show older syncs
          </Button>
        </div>
      )}
    </div>
  );
}

export function PlaylistCard({ playlist }: { playlist: WatchedPlaylist }) {
  const user = useCurrentUser();
  const canAcquire = hasPermission(user, "acquisition.request");
  const queryClient = useQueryClient();
  const [showHistory, setShowHistory] = useState(false);
  const own = useQuery({ queryKey: queryKeys.playlists, queryFn: playlistsApi.list });
  const save = useMutation({
    mutationFn: (changes: WatchedPlaylistPatch) => externalPlaylistsApi.update(playlist.subscription_id, changes),
    onSuccess: () => toast.success(`Saved “${playlist.name}”`),
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change this playlist.")),
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: watchKeys.playlists });
      void queryClient.invalidateQueries({ queryKey: queryKeys.playlists });
      void queryClient.invalidateQueries({ queryKey: queryKeys.subscriptions });
    },
  });
  const metadataOnly = playlist.mode === "metadata_only";
  const modes = (Object.keys(PLAYLIST_ACQUISITION_INFO) as PlaylistAcquisitionMode[]).filter(
    (m) => m === playlist.acquisition_mode || (!metadataOnly && (canAcquire || !PLAYLIST_ACQUISITION_INFO[m].downloads)) || m === "none",
  );
  const choices = [
    { value: OWN_COPY, label: "Its own synchronized playlist" },
    ...(own.data?.playlists ?? []).filter((p) => p.is_owner && (p.kind === "custom" || p.kind === "imported" || p.id === playlist.playlist_id)).map((p) => ({ value: p.id, label: p.name })),
  ];
  const into = playlist.syncs_into_own_playlist && playlist.playlist_id ? playlist.playlist_id : OWN_COPY;
  const summary = changeSummary(playlist.last_changes);
  return (
    <li className="grid min-w-0 gap-4 rounded-xl border p-4" data-testid="watched-playlist">
      <div className="grid min-w-0 gap-1">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <h3 className="min-w-0 truncate font-medium">{playlist.name}</h3>
          <ToneBadge tone="neutral">{providerLabel(playlist.provider)}</ToneBadge>
          {!playlist.available && <ToneBadge tone="bad">Not available at the source</ToneBadge>}
          {!playlist.enabled && <ToneBadge tone="neutral">Paused</ToneBadge>}
        </div>
        <p className="flex min-w-0 flex-wrap items-center gap-x-1.5 text-xs text-muted-foreground">
          {playlist.source_url && (
            <a href={playlist.source_url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 rounded-sm underline outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring">
              Open the source <ExternalLink className="size-3" aria-hidden />
            </a>
          )}
          <span>· {playlist.entries.toLocaleString()} songs</span>
          <span>· {playlist.last_synced_at ? `synced ${formatRelativeTime(playlist.last_synced_at)}` : "not synced yet"}</span>
          <span>· {summary ? `last sync: ${summary}` : "no changes in the last sync"}</span>
        </p>
        {playlist.limits && <p className="text-xs text-muted-foreground">{playlist.limits}</p>}
        {playlist.last_error && (
          <p className="flex min-w-0 items-start gap-1.5 text-xs text-destructive">
            <AlertTriangle className="mt-0.5 size-3.5 shrink-0" aria-hidden />
            <span className="break-words">Last sync failed: {playlist.last_error}</span>
          </p>
        )}
      </div>
      <div className="grid gap-1 divide-y">
        <SwitchRow
          title="Tell me what changes"
          description="A notification after each sync that changed something, and new songs in your Discovery Inbox."
          control={(c) => <Switch {...c} checked={playlist.notify_changes} disabled={save.isPending} onCheckedChange={(v) => save.mutate({ notify_changes: v })} />}
        />
        <SwitchRow
          title="Keep a playlist of new finds"
          description={
            playlist.discovery_playlist_id ? (
              <>
                New songs that aren’t in your library go to{" "}
                <Link href={`/playlists/${playlist.discovery_playlist_id}`} className="underline">
                  {playlist.discovery_playlist_name ?? "the new finds playlist"}
                </Link>
                ; they fill in once they’re in your library.
              </>
            ) : (
              "A separate playlist of the songs that aren’t in your library yet, kept up to date after each sync."
            )
          }
          control={(c) => <Switch {...c} checked={playlist.discovery_playlist_id !== null} disabled={save.isPending} onCheckedChange={(v) => save.mutate({ discovery_playlist: v })} />}
        />
      </div>
      <div className="grid gap-4 sm:grid-cols-2">
        <FormField
          label="Songs you don’t have"
          hint={metadataOnly ? "This subscription only reads metadata; change its mode in the subscription’s settings to download." : PLAYLIST_ACQUISITION_INFO[playlist.acquisition_mode]?.description}
        >
          {(control) => (
            <SelectField
              {...control}
              value={playlist.acquisition_mode}
              disabled={save.isPending || metadataOnly}
              onValueChange={(mode) => save.mutate({ acquisition_mode: mode })}
              options={modes.map((m) => ({ value: m, label: PLAYLIST_ACQUISITION_INFO[m].label }))}
            />
          )}
        </FormField>
        <FormField
          label="Sync into"
          hint={
            playlist.syncs_into_own_playlist
              ? "Songs in your library are added once; songs you take out stay out. Nothing you added is removed."
              : "A playlist that mirrors the source. Choose one of your own playlists to add songs to it instead."
          }
        >
          {(control) => (
            <SelectField
              {...control}
              value={into}
              disabled={save.isPending || own.isPending}
              onValueChange={(value) => save.mutate({ playlist_id: value === OWN_COPY ? null : value })}
              options={choices}
            />
          )}
        </FormField>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" variant="outline" aria-expanded={showHistory} onClick={() => setShowHistory((v) => !v)}>
          {showHistory ? "Hide the change history" : "Show the change history"}
        </Button>
        <Button size="sm" variant="ghost" asChild>
          <Link href={`/subscriptions/${playlist.subscription_id}`}>Subscription settings</Link>
        </Button>
      </div>
      {showHistory && <ChangeHistory subscriptionId={playlist.subscription_id} />}
    </li>
  );
}

export function ExternalPlaylistsPage() {
  const user = useCurrentUser();
  const allowed = hasPermission(user, "imports.create");
  const list = useInfiniteQuery({
    queryKey: mediaKeys.playlists,
    queryFn: ({ pageParam }) => externalPlaylistsApi.list(pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    enabled: allowed,
  });
  if (!allowed) {
    return <EmptyState icon={ListMusic} title="External playlists need another permission" description="Following external playlists needs the “Import playlists” permission (imports.create). Ask an administrator to add it to your role." />;
  }
  const playlists = list.data?.pages.flatMap((p) => p.items) ?? [];
  const watched = list.data?.pages[0]?.watched;
  return (
    <div className="grid gap-4" data-testid="watch-playlists">
      <p className="max-w-prose text-sm text-muted-foreground">
        The playlists you subscribe to, as Watch follows them: what changed in each sync and what happens with new songs. Removals never delete music from your library. To follow another
        playlist,{" "}
        <Link href="/imports?tab=subscriptions" className="underline">
          subscribe to it under Imports, Subscriptions
        </Link>
        .
      </p>
      {list.isPending ? (
        <LoadingRegion label="Loading your playlists">
          <ListSkeleton rows={3} />
        </LoadingRegion>
      ) : list.isError ? (
        <ErrorState error={list.error} title="Couldn’t load your playlists" onRetry={() => void list.refetch()} />
      ) : playlists.length === 0 ? (
        <EmptyState icon={ListMusic} title="You don’t follow any playlists yet" description="Subscribe to a YouTube, Spotify, Deezer or TIDAL playlist or a feed under Imports, Subscriptions; it appears here." />
      ) : (
        <>
          {watched && (
            <p className={watched.count >= watched.maximum ? "text-sm" : "text-sm text-muted-foreground"} data-testid="watch-playlists-usage">
              Watch acts on {watched.count.toLocaleString("en-US")} of at most {watched.maximum.toLocaleString("en-US")} playlists (with notifications, a playlist of new finds, or the wishlist or downloads chosen in Watch).
              {watched.count >= watched.maximum && " You’re at the limit: to turn these on for another playlist, turn them off on one of these first."}
            </p>
          )}
          <ul className="grid gap-3" aria-label="External playlists">
            {playlists.map((p) => (
              <PlaylistCard key={p.subscription_id} playlist={p} />
            ))}
          </ul>
          {list.hasNextPage && (
            <div>
              <Button variant="outline" disabled={list.isFetchingNextPage} onClick={() => void list.fetchNextPage()}>
                Show more
              </Button>
            </div>
          )}
        </>
      )}
    </div>
  );
}
