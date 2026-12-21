"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { queryKeys } from "@/lib/api/query-keys";
import type { NowPlaying } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { collectionEventHandler } from "@/lib/collections/realtime";
import { blendEventHandler } from "@/lib/blend/realtime";
import { insightsEventHandler } from "@/lib/insights/realtime";
import { canUseMigration } from "@/lib/migration/nav";
import { migrationEventHandler } from "@/lib/migration/realtime";
import { canUseQuality } from "@/lib/quality/nav";
import { qualityEventHandler } from "@/lib/quality/realtime";
import { RealtimeClient, type RealtimeEvent } from "@/lib/realtime/client";
import { timeMachineEventHandler } from "@/lib/timemachine/realtime";
import { vaultEventHandler } from "@/lib/vault/realtime";
import { visualizerEventHandler } from "@/lib/viz-app/realtime";
import { watchEventHandler } from "@/lib/watch/realtime";

export const NOW_PLAYING_KEY = ["me", "now-playing"] as const;

/**
 * Keeps cached data fresh from the event stream: Now Playing, download progress and playlists edited elsewhere.
 * Purely an improvement; every page still loads and refreshes on its own without it.
 */
export function RealtimeBridge() {
  const { user } = useAuth();
  const queryClient = useQueryClient();
  const userId = user?.id;
  const canStream = hasPermission(user, "library.stream");
  const canView = hasPermission(user, "library.view");
  const canDownload = hasPermission(user, "acquisition.request");
  const canCollect = hasPermission(user, "collections.use") || hasPermission(user, "collections.manage");
  const canQuality = canUseQuality(user);
  const canMigrate = canUseMigration(user);
  const canVault = hasPermission(user, "vault.use");

  useEffect(() => {
    if (!userId) return;
    const channels = ["workspace", canStream && "playback", canView && "library", canView && "playlist", canDownload && "download", canCollect && "collection", canQuality && "quality", canStream && "watch", canMigrate && "migration", canVault && "vault", canStream && "timemachine", canStream && "blend", canStream && "insights", canStream && "visualizer"].filter(
      (c): c is string => Boolean(c),
    );
    // Phase 35: collection snapshots refresh the affected queries in batches; a reconnect refetches them all.
    const collections = collectionEventHandler(queryClient);
    // Phase 36: the same for Sonara Quality's snapshots (jobs, status changes, candidates, reviews, backups).
    const quality = qualityEventHandler(queryClient);
    // Phase 37: Sonara Watch (monitoring, release changes, the Discovery Inbox, reminders, Release Radar).
    const watch = watchEventHandler(queryClient);
    // Phase 38: Sonara Migration (job progress, stages, the review queue, uploads and sources); session-only channel.
    const migration = migrationEventHandler(queryClient);
    // Phase 40: Sonara Vault (jobs, recovery points, alerts, restores, the recycle bin); session-only channel.
    const vault = vaultEventHandler(queryClient);
    // Phase 41: Sonara Time Machine (jobs, coverage, soundtracks, eras, memories); owner only, session-only channel.
    const timeMachine = timeMachineEventHandler(queryClient);
    // Phase 42: Sonara Blend (the Blends you're in: playlists, votes, people, jobs); participants only, session-only channel.
    const blends = blendEventHandler(queryClient);
    // Phase 43: Sonara Insights (newer numbers, achievements, reports, exports, jobs); owner only, session-only channel.
    const insights = insightsEventHandler(queryClient);
    // Phase 44: Sonara Visualizer (settings, presets, what is connected); owner only. Nothing per beat comes this way.
    const visualizer = visualizerEventHandler(queryClient);
    if (channels.length === 0) return;
    const refreshAll = () => {
      void queryClient.invalidateQueries({ queryKey: NOW_PLAYING_KEY });
      void queryClient.invalidateQueries({ queryKey: queryKeys.downloads });
      void queryClient.invalidateQueries({ queryKey: queryKeys.playlists });
      if (canCollect) collections.resync();
      if (canQuality) quality.resync();
      if (canStream) watch.resync();
      if (canMigrate) migration.resync();
      if (canVault) vault.resync();
      if (canStream) timeMachine.resync();
      if (canStream) blends.resync();
      if (canStream) insights.resync();
      if (canStream) visualizer.resync();
    };
    const client = new RealtimeClient(channels, {
      onSnapshot: (message) => {
        if (message.now_playing) queryClient.setQueryData<NowPlaying>(NOW_PLAYING_KEY, message.now_playing as NowPlaying);
      },
      onResync: refreshAll,
      onEvent: (event: RealtimeEvent) => {
        const type = event.type;
        if (type === "workspace.updated") {
          // Another session changed the library order, the layout or panel preferences.
          const what = event.payload?.what;
          void queryClient.invalidateQueries({ queryKey: what === "library" ? ["me", "library"] : ["workspace"] });
        } else if (type.startsWith("playback.")) void queryClient.invalidateQueries({ queryKey: NOW_PLAYING_KEY });
        else if (type.startsWith("download.")) void queryClient.invalidateQueries({ queryKey: queryKeys.downloads });
        else if (type === "playlist.updated") {
          const id = event.payload?.playlist_id;
          if (typeof id === "string") void queryClient.invalidateQueries({ queryKey: queryKeys.playlist(id) });
          void queryClient.invalidateQueries({ queryKey: queryKeys.playlists, exact: true });
        } else if (type.startsWith("library.")) void queryClient.invalidateQueries({ queryKey: queryKeys.libraryStats });
        else if (type.startsWith("collection.")) collections.handle(event);
        else if (type.startsWith("quality.")) quality.handle(event);
        else if (type.startsWith("watch.")) watch.handle(event);
        else if (type.startsWith("migration.")) migration.handle(event);
        else if (type.startsWith("vault.")) vault.handle(event);
        else if (type.startsWith("timemachine.")) timeMachine.handle(event);
        else if (type.startsWith("blend.")) blends.handle(event);
        else if (type.startsWith("insights.")) insights.handle(event);
        else if (type.startsWith("visualizer.")) visualizer.handle(event);
      },
    });
    client.start();
    return () => {
      client.stop();
      collections.stop();
      quality.stop();
      watch.stop();
      migration.stop();
      vault.stop();
      timeMachine.stop();
      blends.stop();
      insights.stop();
      visualizer.stop();
    };
  }, [userId, canStream, canView, canDownload, canCollect, canQuality, canMigrate, canVault, queryClient]);

  return null;
}
