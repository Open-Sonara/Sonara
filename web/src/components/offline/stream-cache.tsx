"use client";

import { useQueries, useQuery } from "@tanstack/react-query";
import { Pin, PinOff } from "lucide-react";
import { useEffect, useMemo, useRef } from "react";
import { toast } from "sonner";
import type { MenuKit } from "@/components/library/menu-kit";
import { favoritesApi, playlistsApi } from "@/lib/api/endpoints";
import type { ApiTrack } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import {
  STREAM_CACHE_CHANGED,
  likedTrackIds,
  protectedTrackIds,
  streamCacheSupport,
  streamCacheUsage,
  streamIdOf,
  tellStreamWorker,
  type StreamCacheMessage,
} from "@/lib/offline/stream-cache";
import { useLikesStore } from "@/stores/likes-store";
import { usePlayerStore } from "@/stores/player-store";
import { selectStreamCacheActive, useStreamCacheStore } from "@/stores/stream-cache-store";

/** The ids a playlist's tracks stream under (every page). */
async function playlistTrackIds(id: string): Promise<string[]> {
  const out: string[] = [];
  let cursor: string | null = null;
  do {
    const page: { items: { track: ApiTrack | null }[]; next_cursor: string | null } = await playlistsApi.entries(id, { limit: 200, cursor: cursor ?? undefined });
    for (const entry of page.items) if (entry.track) out.push(streamIdOf(entry.track));
    cursor = page.next_cursor;
  } while (cursor);
  return out;
}

/** Which of these tracks are liked (the server looks up 500 at a time). */
async function likedAmong(ids: string[]): Promise<string[]> {
  const out: string[] = [];
  for (let i = 0; i < ids.length; i += 500) out.push(...(await favoritesApi.ids("track", ids.slice(i, i + 500))).items);
  return out;
}

/** Re-reads what the streaming cache holds into the store. */
export async function refreshStreamCacheUsage(): Promise<void> {
  const { account } = useStreamCacheStore.getState();
  const usage = await streamCacheUsage(account);
  if (useStreamCacheStore.getState().account === account) useStreamCacheStore.getState().set({ usage });
}

/**
 * Phase 34: runs for signed-in listeners. Loads this device's streaming cache settings for the account and keeps the
 * service worker told who is signed in, the settings and the protected tracks (pinned, liked, from chosen playlists),
 * whenever any of them changes. The worker keeps that in IndexedDB, since the browser stops it when idle.
 */
export function StreamCacheManager() {
  const { user, features } = useAuth();
  const account = user?.id ?? null;
  const allowed = Boolean(features?.offline_downloads) && hasPermission(user, "library.stream");
  const config = useStreamCacheStore((s) => s.config);
  const pinned = useStreamCacheStore((s) => s.pinned);
  const cachedIds = useStreamCacheStore((s) => s.usage.trackIds);
  const supported = useStreamCacheStore((s) => s.supported);
  const active = useStreamCacheStore(selectStreamCacheActive);

  useEffect(() => {
    useStreamCacheStore.getState().set({ supported: streamCacheSupport().supported });
  }, []);
  useEffect(() => {
    useStreamCacheStore.getState().load(account);
    void refreshStreamCacheUsage();
  }, [account]);
  useEffect(() => {
    useStreamCacheStore.getState().set({ allowed });
  }, [allowed]);

  // The worker says when it kept or removed files.
  useEffect(() => {
    const container = typeof navigator === "undefined" ? undefined : navigator.serviceWorker;
    if (!container) return;
    const onMessage = (event: MessageEvent) => {
      if ((event.data as { type?: string } | null)?.type === STREAM_CACHE_CHANGED) void refreshStreamCacheUsage();
    };
    container.addEventListener("message", onMessage);
    container.startMessages?.();
    return () => container.removeEventListener("message", onMessage);
  }, []);

  // Liked songs among the tracks held (the queue and this session's likes cover the rest).
  const sortedCached = useMemo(() => [...cachedIds].sort(), [cachedIds]);
  const liked = useQuery({
    queryKey: ["stream-cache", "liked", account, sortedCached.join(",")],
    queryFn: () => likedAmong(sortedCached),
    enabled: active && config.favorites && sortedCached.length > 0,
    staleTime: 5 * 60_000,
  });
  const playlists = useQueries({
    queries: (active ? config.playlists : []).map((id) => ({
      queryKey: ["stream-cache", "playlist", id],
      queryFn: () => playlistTrackIds(id),
      staleTime: 10 * 60_000,
    })),
  });
  const likes = useLikesStore((s) => s.tracks);
  const queue = usePlayerStore((s) => s.queue);
  const lists = playlists.map((q) => q.data ?? []);
  const protectedKey = protectedTrackIds({
    config,
    pinned,
    liked: config.favorites && active ? likedTrackIds({ lookup: liked.data ?? [], queue: queue.map((e) => e.track), overrides: likes }) : [],
    playlists: lists,
  }).join(",");

  const latest = useRef<StreamCacheMessage | null>(null);
  useEffect(() => {
    // Only for someone signed in: a session that ran out keeps the cache until the next sign-in decides.
    if (!account || !supported) return;
    const message: StreamCacheMessage = {
      type: "STREAM_CACHE_CONFIG",
      account,
      // The server's switch for keeping music on devices covers the streaming cache too.
      config: { ...config, enabled: config.enabled && allowed },
      protectedIds: protectedKey ? protectedKey.split(",") : [],
    };
    latest.current = message;
    const timer = window.setTimeout(() => tellStreamWorker(message), 300);
    return () => window.clearTimeout(timer);
  }, [account, supported, allowed, config, protectedKey]);

  // A new worker took over this page (an update): it reads the settings from IndexedDB, but tell it again anyway.
  useEffect(() => {
    const container = typeof navigator === "undefined" ? undefined : navigator.serviceWorker;
    if (!container) return;
    const onChange = () => {
      if (latest.current) tellStreamWorker(latest.current);
      void refreshStreamCacheUsage();
    };
    container.addEventListener("controllerchange", onChange);
    return () => container.removeEventListener("controllerchange", onChange);
  }, []);
  return null;
}

/** "Keep in streaming cache" in a track's menu: a pinned track is protected. Only while the streaming cache is on. */
export function StreamCacheMenuItem({ kit, track }: { kit: MenuKit; track: Pick<ApiTrack, "id" | "title" | "segment"> }) {
  const active = useStreamCacheStore(selectStreamCacheActive);
  const id = streamIdOf(track);
  const pinned = useStreamCacheStore((s) => s.pinned.includes(id));
  const held = useStreamCacheStore((s) => s.usage.trackIds.includes(id));
  if (!active) return null;
  const toggle = () => {
    useStreamCacheStore.getState().setPinned(id, !pinned);
    if (pinned) toast.success(`“${track.title}” is no longer kept by hand in the streaming cache.`);
    else if (held) toast.success(`“${track.title}” stays in the streaming cache.`);
    else toast.success(`“${track.title}” stays in the streaming cache once it has played on this device.`);
  };
  return (
    <kit.Item onSelect={toggle}>
      {pinned ? <PinOff aria-hidden /> : <Pin aria-hidden />} {pinned ? "Stop keeping in streaming cache" : "Keep in streaming cache"}
    </kit.Item>
  );
}
